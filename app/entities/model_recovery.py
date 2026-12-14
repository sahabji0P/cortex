"""Recover a model request through the user's ordered fallback list."""

from __future__ import annotations

import contextlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from httpx import NetworkError, RemoteProtocolError, TimeoutException

from app.adapters.anthropic_adp import AnthropicConnectionError
from app.adapters.openai_adp import OpenAIAdapterClass, OpenAIConnectionError
from app.entities.instructions import Layer, instruction_layers, joined
from app.entities.model import (
    LLM,
    Item,
    Model,
    ModelEvent,
    ModelName,
    RoundDone,
    StreamFailure,
    Structured,
    TextDelta,
    Thinking,
    is_openai,
    model_for,
    provider_of,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Iterator, Sequence

    from app.entities.gem_ent import GemConfig
    from app.entities.gem_log import Recording
    from app.entities.loop import RequestRecord
    from app.entities.tools import Toolbox


@dataclass(frozen=True, slots=True)
class ModelTarget:
    name: ModelName
    llm: LLM
    model: Model
    layers: list[Layer]
    # How much the gem asks to think, written down with the rest of its settings.
    thinking: Thinking | None = None

    @classmethod
    def prepare(
        cls, name: ModelName, llm: LLM, tools: Toolbox, gem: GemConfig, darbar: str | None
    ) -> ModelTarget:
        model = model_for(llm, name, tools.specs, cache_key=str(gem.id))
        layers = instruction_layers(darbar=darbar, gem=gem, model_needs=model.own_instructions)
        return cls(name, llm, model, layers, gem.thinking)

    @property
    def route(self) -> tuple[ModelName, str]:
        return self.name, getattr(self.llm, "via", "api")


@dataclass(frozen=True, slots=True)
class ModelFallback:
    failed: tuple[ModelName, str]
    reason: str
    used: tuple[ModelName, str]

    def describe(self) -> str:
        def label(route: tuple[ModelName, str]) -> str:
            name, via = route
            suffix = " via CLIProxy" if via == "proxy" else ""
            return f"{provider_of(name)} {name}{suffix}"

        return f"{label(self.failed)} failed ({self.reason}). Tried {label(self.used)}."


@dataclass(slots=True)
class ModelPlan:
    primary: ModelTarget
    fallbacks: Callable[[], Sequence[ModelTarget]]
    record: Recording
    tools: Toolbox
    recovery: list[ModelFallback] = field(default_factory=list, init=False)
    _described: ModelTarget | None = field(default=None, init=False)

    def describe(self, target: ModelTarget, *, announce: bool = False) -> bool:
        if self._described is target and not announce:
            return False
        self._described = target
        return self.record.describe(
            model=target.name,
            via=lambda: target.route[1],
            layers=target.layers,
            tools=self.tools.tools,
            thinking=target.thinking,
            announce=announce,
        )


def fallback_targets(
    models: Sequence[ModelName],
    adapter: Callable[[ModelName], LLM],
    tools: Toolbox,
    gem: GemConfig,
    darbar: str | None,
) -> list[ModelTarget]:
    targets: list[ModelTarget] = []
    for name in models:
        llm = adapter(name)
        if is_openai(name):
            # An OpenAI fallback can only use the borrowed proxy client.
            proxy = llm.for_route("proxy") if isinstance(llm, OpenAIAdapterClass) else None
            if proxy is None:
                continue
            llm = proxy
        if llm.configured:
            targets.append(ModelTarget.prepare(name, llm, tools, gem, darbar))
    return targets


def _billing(error: Exception) -> bool:
    if isinstance(error, ValueError):
        return False
    status = getattr(error, "status_code", None)
    if status == 402:
        return True
    if status not in (None, 400, 403, 429):
        return False
    message = str(error).lower()
    code = getattr(error, "code", None)
    return code in ("insufficient_quota", "billing_hard_limit_reached") or any(
        reason in message
        for reason in (
            "credit balance is too low",
            "insufficient credits",
            "insufficient_credits",
            "insufficient_quota",
            "billing_hard_limit_reached",
            "out of credits",
        )
    )


def _transient(error: Exception) -> bool:
    status = getattr(error, "status_code", None)
    code = getattr(error, "code", None)
    # Anthropic's SDK raises a status error with the original HTTP 200 for an SSE error.
    body = getattr(error, "body", None)
    if isinstance(body, Mapping) and isinstance(detail := body.get("error"), Mapping):
        code = detail.get("type", code)
    return (
        isinstance(
            error,
            (
                OpenAIConnectionError,
                AnthropicConnectionError,
                NetworkError,
                RemoteProtocolError,
                StreamFailure,
                TimeoutException,
            ),
        )
        or status in (408, 429)
        or (isinstance(status, int) and 500 <= status <= 599)
        or (
            status in (None, 200)
            and code in ("overloaded_error", "api_error", "server_error", "rate_limit_exceeded")
        )
    )


async def stream_round(
    model: Model | ModelPlan,
    items: list[Item],
    *,
    instructions: str,
    think: bool,
    sent: Callable[[int], RequestRecord],
    structured: Structured | None = None,
) -> AsyncGenerator[ModelEvent]:
    """Retry only provider failures. Structured text stays private until an attempt completes."""
    attempt = 1
    plan = model if isinstance(model, ModelPlan) else None
    target = None if plan is None else plan.primary
    active = model.primary.model if isinstance(model, ModelPlan) else model
    route: tuple[ModelName, str] | None = None
    remaining: Iterator[ModelTarget] | None = None
    tried: set[tuple[ModelName, str]] = set()
    while True:
        if plan is not None and target is not None:
            route = target.route
            tried.add(route)
            plan.describe(target)
            active = target.model
            if structured is None:
                instructions = joined(target.layers)
        request = sent(attempt)
        produced: list[str] = []
        done: RoundDone | None = None
        level = None if target is None else target.thinking
        events = (
            active.round(items, instructions=instructions, think=think, level=level)
            if structured is None
            else active.round(
                items, instructions=instructions, think=think, level=level, structured=structured
            )
        )
        try:
            async with contextlib.aclosing(events):
                async for event in events:
                    if isinstance(event, RoundDone):
                        done = event
                        continue
                    request.first()
                    if isinstance(event, TextDelta) and event.text:
                        produced.append(event.text)
                    if structured is None:
                        yield event
        except BaseException as error:
            request.stopped("".join(produced), error)
            if (
                plan is None
                or not isinstance(error, Exception)
                or done is not None
                or (produced and structured is None)
                or route is None
            ):
                raise
            billing = _billing(error)
            if not (billing or _transient(error)):
                raise
            if remaining is None:
                remaining = iter(plan.fallbacks())
            next_target = next(
                (candidate for candidate in remaining if candidate.route not in tried), None
            )
            if next_target is None:
                raise
            reason = "insufficient credits or quota" if billing else str(error)[:300]
            plan.recovery.append(ModelFallback(route, reason, next_target.route))
            target = next_target
            attempt += 1
            continue
        text = "".join(produced)
        reasoning = [] if done is None else done.reasoning
        request.done(
            text,
            [] if done is None else done.calls,
            None if done is None else done.usage,
            "\n\n".join(item["text"] for item in reasoning if item["text"]),
        )
        if structured is not None and text:
            yield TextDelta(text)
        if done is not None:
            yield done
        return
