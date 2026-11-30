from collections.abc import Iterable
from types import MappingProxyType
from typing import Literal

from anthropic import AsyncAnthropic, Omit, omit
from anthropic.lib.streaming import AsyncMessageStreamManager
from anthropic.types import (
    CacheControlEphemeralParam,
    MessageParam,
    OutputConfigParam,
    TextBlockParam,
    ThinkingConfigParam,
    ToolChoiceParam,
    ToolParam,
    ToolReferenceBlockParam,
    ToolResultBlockParam,
    ToolUnionParam,
)

from app.config import settings

# Re-exported so callers can type a conversation without importing the SDK themselves.
__all__ = [
    "AnthropicAdapterClass",
    "MessageParam",
    "Omit",
    "OutputConfigParam",
    "ThinkingConfigParam",
    "ToolResultBlockParam",
    "ToolUnionParam",
    "omit",
]

_MAX_TOKENS_STREAMED = 64_000


class _Types:
    """Group private Anthropic adapter model types."""

    type AvailableModels = Literal["Fable 5.2", "Opus 5.5", "Sonnet 5.5", "Haiku 5.5"]
    model_map = MappingProxyType[AvailableModels, str](
        {
            "Fable 5.2": "claude-fable-5-2",
            "Opus 5.5": "claude-opus-5-5",
            "Sonnet 5.5": "claude-sonnet-5-5",
            "Haiku 5.5": "claude-haiku-5-5",
        }
    )


class AnthropicAdapterClass:
    """The Claude Messages API. Every request is stateless: the caller sends the history.

    Three things differ from the OpenAI adapter and are easy to trip over:

    - `max_tokens` is required by the API, so every method has a default for it.
    - Thinking is on by default on every model here and cannot always be turned off:
      `{"type": "disabled"}` is rejected by Fable 5.2, Opus 5.5 and Sonnet 5.5. Lower
      `output_config={"effort": ...}` instead; on Sonnet 5.5 `{"type": "between_tools"}`
      is the nearest thing to off. Haiku 5.5 accepts `disabled`.
    - Nothing is cached unless the request asks for it with `cache_control`.
    """

    class Tools:
        """Tool builders for the Messages API."""

        @staticmethod
        def function(
            *,
            name: str,
            description: str,
            parameters: dict[str, object],
            eager_input_streaming: bool = False,
            strict: bool = True,
            defer_loading: bool = False,
        ) -> ToolParam:
            """Build a function tool the caller runs itself, strict unless told otherwise.

            The model's call arrives as a `tool_use` content block; send the result back
            as a `tool_result` block with the same `tool_use_id`, in the user message
            that directly follows. A strict tool's `parameters` must set
            `additionalProperties: false` and keep to the subset the API allows. A schema
            written elsewhere, such as a tool server's, may not: sent with `strict` off,
            the input is the model's best effort.

            With `eager_input_streaming` the call's input streams as it is written
            instead of arriving whole. The API then no longer checks it against the
            schema, so the caller has to.

            A tool with `defer_loading` is not shown to the model until a search loads
            it: a `tool_result` holding a `reference` to it. It stays in `tools` on
            every request, and is left out of the start of the prompt, so the prompt
            cache holds. It may not carry `cache_control`.
            """
            tool: ToolParam = {
                "name": name,
                "description": description,
                "input_schema": parameters,
            }
            if strict:
                tool["strict"] = True
            if eager_input_streaming:
                tool["eager_input_streaming"] = True
            if defer_loading:
                tool["defer_loading"] = True
            return tool

        @staticmethod
        def reference(name: str) -> ToolReferenceBlockParam:
            """Loads the tool called `name`, as a block of a search's `tool_result`.

            The tool must be in the request's `tools`, or the request is refused.
            """
            return {"type": "tool_reference", "tool_name": name}

    def __init__(self) -> None:
        """Create an empty Anthropic async client holder."""
        self._client: AsyncAnthropic | None = None

    async def initialize(self) -> None:
        """Initialize the AsyncAnthropic client when an API key is configured."""
        if not settings.anthropic_api_key:
            return

        self._client = AsyncAnthropic(api_key=settings.anthropic_api_key)

    async def close(self) -> None:
        """Close the AsyncAnthropic client if it was initialized."""
        if self._client is not None:
            await self._client.close()

    def stream_message(
        self,
        *,
        model: _Types.AvailableModels,
        messages: Iterable[MessageParam],
        system: str | Iterable[TextBlockParam] | Omit = omit,
        max_tokens: int = _MAX_TOKENS_STREAMED,
        thinking: ThinkingConfigParam | Omit = omit,
        output_config: OutputConfigParam | Omit = omit,
        tools: Iterable[ToolUnionParam] | Omit = omit,
        tool_choice: ToolChoiceParam | Omit = omit,
        cache_control: CacheControlEphemeralParam | None | Omit = omit,
        stop_sequences: list[str] | Omit = omit,
        speed: Literal["standard", "fast"] | None | Omit = omit,
    ) -> AsyncMessageStreamManager[None]:
        """Open a streamed Messages API request. Nothing is sent until it is entered.

        Use it as `async with adapter.stream_message(...) as stream:`. Iterating `stream`
        gives the SDK's events (`text` for reply text, `input_json` for tool input,
        `content_block_stop` for each finished block) and `await stream.get_final_message()`
        gives the whole message afterwards. Leaving the block closes the connection, so
        cancelling the task that is reading it stops the model call.

        Check the final message's `stop_reason` before using its content: `refusal`
        and `max_tokens` both arrive as an ordinary, successful response.

        An empty `tools` is sent as no tools at all, and `tool_choice` is then left out
        with it: the API takes a tool choice only together with tools.
        """
        offered = omit if isinstance(tools, Omit) else list(tools)
        if not offered:
            offered = tool_choice = omit
        return self.client.messages.stream(
            model=_Types.model_map[model],
            messages=messages,
            system=system,
            max_tokens=max_tokens,
            thinking=thinking,
            output_config=output_config,
            tools=offered,
            tool_choice=tool_choice,
            cache_control=cache_control,
            stop_sequences=stop_sequences,
            speed=speed,
        )

    @property
    def configured(self) -> bool:
        """Whether an API key was provided."""
        return self._client is not None

    @property
    def client(self) -> AsyncAnthropic:
        """Return the initialized AsyncAnthropic client."""
        if self._client is None:
            raise RuntimeError("Anthropic client not initialized or API key not configured")
        return self._client
