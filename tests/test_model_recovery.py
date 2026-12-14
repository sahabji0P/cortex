"""Provider failures exercise the real chat, call, worker and compaction entry points."""

import asyncio
import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest
from openai import AsyncOpenAI

from app.adapters.openai_adp import OpenAIAdapterClass, OpenAIVia
from app.adapters.subq_adp import SubQAdapterClass
from app.entities.call_ent import CallEntityClass
from app.entities.compaction import INSTRUCTIONS, SCHEMA
from app.entities.darbar_ent import DarbarEntityClass
from app.entities.voice_ent import VoiceEntityClass
from tests.test_chat import _chat, _close, _NoKey, _open, _said
from tests.test_compactions import _compactions, _fields
from tests.test_gem_events import _came_in
from tests.test_model import _connected
from tests.test_one_conversation import _hang_up
from tests.test_one_conversation import _world as _call_world
from tests.test_providers import _providers
from tests.test_voice_conversation import (
    _STT,
    _TTS,
    _completed,
    _delta,
    _read_until,
    _Search,
    _search_call,
    _starts,
)
from tests.test_worker_tasks import _quiet, _Refused, _send_worker, _until, _world

if TYPE_CHECKING:
    from app.entities.model import ModelName


def _of(log: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [entry for entry in log if entry["kind"] == kind]


def _events(*events: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        text="".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n",
    )


def _response(text: str, *, reasoning: str | None = None) -> httpx.Response:
    output = []
    if reasoning:
        output.append(
            {
                "type": "reasoning",
                "id": "rs_fallback",
                "summary": [{"type": "summary_text", "text": reasoning}],
            }
        )
    return _events(
        {"type": "response.output_text.delta", "delta": text},
        {
            "type": "response.completed",
            "response": {"output": output, "usage": {"input_tokens": 12, "output_tokens": 4}},
        },
    )


def _failure(status: int, code: str = "server_error") -> httpx.Response:
    return httpx.Response(
        status,
        headers={"retry-after": "0.001"},
        json={"error": {"message": code, "code": code}},
    )


def _sdk(
    host: str, answer: Callable[[dict[str, Any]], httpx.Response], seen: list[dict[str, Any]]
) -> AsyncOpenAI:
    def send(request: httpx.Request) -> httpx.Response:
        assert request.url.host == host
        assert request.headers["authorization"] == f"Bearer {host}"
        body = json.loads(request.content)
        seen.append(body)
        return answer(body)

    return AsyncOpenAI(
        api_key=host,
        base_url=f"https://{host}/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(send)),
    )


def _subq(
    seen: list[dict[str, Any]], *, text: str | None = None, status: int = 402
) -> SubQAdapterClass:
    def answer(body: dict[str, Any]) -> httpx.Response:
        if text is None:
            return _failure(status, "insufficient_quota")
        return _events(
            {
                "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 6, "completion_tokens": 3},
            }
        )

    adapter = SubQAdapterClass()
    adapter._client = _sdk("subq", answer, seen)
    return adapter


def _openai(
    primary: AsyncOpenAI, proxy: AsyncOpenAI | None = None, *, via: OpenAIVia = "api"
) -> OpenAIAdapterClass:
    adapter = OpenAIAdapterClass()
    adapter._clients["api"] = primary
    if proxy is not None:
        adapter._clients["proxy"] = proxy
    adapter.use(via)
    return adapter


async def test_chat_uses_sdk_retries_then_ordered_fallbacks_with_exact_log() -> None:
    api, subq, proxy = [], [], []
    primary = _sdk("api", lambda body: _failure(503) if len(api) <= 3 else _response("Back."), api)
    fallback = _sdk("proxy", lambda body: _response("Recovered.", reasoning="Checked."), proxy)
    openai = _openai(primary, fallback)
    subq_adapter = _subq(subq)
    setup = (await _chat()).again(openai=openai, subq=subq_adapter)
    socket, linked = await _open(setup.service())
    try:
        socket.send(setup.gem.id, "Hello.")
        await socket.until("chat.done")
        assert socket.chat()[-1] == ("chat.done", "Recovered.")
        assert len(api) == 3 and len(subq) == len(proxy) == 1
        assert api[0] == api[1] == api[2] == proxy[0]
        assert subq[0]["messages"][-1] == {"role": "user", "content": "Hello."}

        log, _ = await setup.conversations.log_page(str(setup.gem.id))
        sent, done = _of(log, "request.sent"), _of(log, "request.done")
        assert len({entry["request"] for entry in sent + done}) == 1
        assert [entry["attempt"] for entry in sent] == [1, 2, 3]
        assert [entry["attempt"] for entry in done] == [1, 2, 3]
        assert [entry["outcome"] for entry in done] == ["failed", "failed", "done"]
        assert [entry["reasoning"] for entry in done] == [None, None, "Checked."]
        assert done[-1]["cost_usd"] > 0
        rebuilt = [
            await setup.conversations.log_sent(str(setup.gem.id), entry["seq"]) for entry in sent
        ]
        assert all(row["exact"] and row["items"] == api[0]["input"] for row in rebuilt)
        assert [(row["model"]["name"], row["model"]["via"]) for row in rebuilt] == [
            ("6 Luna", "api"),
            ("Savant 1.4", "api"),
            ("6 Luna", "proxy"),
        ]
        assert (
            "".join(layer["text"] for layer in rebuilt[-1]["instructions"])
            == proxy[0]["instructions"]
        )

        socket.send(setup.gem.id, "Again?")
        await socket.until("chat.done", 2)
        assert socket.chat()[-1] == ("chat.done", "Back.")
        assert len(api) == 4 and len(proxy) == 1
        assert openai.via == "api"
        assert (await setup.gems.get(str(setup.gem.id))).model == "6 Luna"
    finally:
        await _close(socket, linked)
        await subq_adapter.close()
        await openai.close()


@pytest.mark.parametrize(
    "scenario", ["duplicate", "unavailable", "disabled", "bad-request", "text"]
)
async def test_chat_skips_unusable_fallbacks_or_unsafe_recovery(scenario: str) -> None:
    api, subq, proxy = [], [], []

    def answer(body: dict[str, Any]) -> httpx.Response:
        if scenario == "bad-request":
            return _failure(400, "invalid_request")
        if scenario == "text":
            return _events(
                {"type": "response.output_text.delta", "delta": "Partial"},
                {
                    "type": "response.failed",
                    "response": {"error": {"code": "server_error", "message": "failure"}},
                },
            )
        return _failure(402)

    primary = _sdk("api", answer, api)
    proxy_client = None
    if scenario != "unavailable":
        proxy_client = _sdk(
            "proxy",
            answer if scenario == "duplicate" else lambda body: _response("Unexpected."),
            proxy,
        )
    openai = _openai(primary, proxy_client, via="proxy" if scenario == "duplicate" else "api")
    setup = await _chat()
    providers = _providers(cast("Any", setup.docdb), openai)
    choices: list[ModelName] = ["6 Luna"]
    if scenario in ("bad-request", "text"):
        choices = ["Savant 1.4", "6 Luna"]
    if scenario == "disabled":
        choices = []
    await providers.set_fallbacks(choices)
    subq_adapter = _subq(subq, text="Unexpected.")
    setup = setup.again(openai=openai, subq=subq_adapter, providers=providers)
    socket, linked = await _open(setup.service())
    try:
        socket.send(setup.gem.id, "Hello.")
        await socket.until("chat.error")
        assert len(api) + len(proxy) == 1
        assert not subq
        assert [text for kind, text in socket.chat() if kind == "chat.text"] == (
            ["Partial"] if scenario == "text" else []
        )
    finally:
        await _close(socket, linked)
        await subq_adapter.close()
        await openai.close()


def _overload() -> SimpleNamespace:
    return SimpleNamespace(type="error", code="server_error", message="overloaded")


async def test_call_recovers_a_turn_woken_by_an_event() -> None:
    world = await _call_world([_overload()])
    seen = []
    subq = _subq(seen, text="There are new commits.")
    stt = _STT()
    voice = VoiceEntityClass(
        stt=cast("Any", SimpleNamespace(connect_auto_turns=lambda: _connected(stt))),
        tts=cast("Any", _TTS()),
        openai=cast("Any", world.llm),
        anthropic=cast("Any", _NoKey()),
        subq=subq,
        vercel=cast("Any", _NoKey()),
        search=cast("Any", _Search()),
    )
    calls = CallEntityClass(
        gems=world.conversations._gems,
        darbar=DarbarEntityClass(cast("Any", world.store)._docdb),
        voice=voice,
        conversations=world.conversations,
    )
    call = await calls.open(str(world.gem.id))
    keeping = asyncio.create_task(call.keep())
    try:
        await _came_in(world, "push", "Main changed.")
        outputs = await _read_until(call._open(), "assistant.done")
        assert outputs[-1].text == "There are new commits."
        [asked] = seen
        assert "Main changed." in asked["messages"][-1]["content"]
    finally:
        await _hang_up(call, keeping)
        await subq.close()
    log, _ = await world.conversations.log_page(str(world.gem.id))
    assert [entry["attempt"] for entry in _of(log, "request.sent")] == [1, 2]
    assert len(_of(log, "event.received")) == 1


async def test_worker_recovers_only_the_failed_round_after_a_tool() -> None:
    search = _search_call("train times", "call_9")
    seen = []
    subq = _subq(seen, text="The next train is at noon.")
    world = await _world(
        boss=[_send_worker("Read it."), _said("Asked."), _said("Reported.")],
        worker=[[_starts(search), _completed(search)], [_overload()]],
        subq=subq,
    )
    reader = await world.gems.create_worker(world.boss, "reader", model="6 Luna")
    try:
        world.chat.send(str(world.boss.id), "Read it.", world.client.deliver)
        await _until(lambda: len(world.boss_model.requests) == 3)
        await _quiet(world, world.boss.id, reader.id)
        log = await world.log(reader.id)
        first, failed, recovered = _of(log, "request.sent")
        assert first["request"] != failed["request"] == recovered["request"]
        assert [first["attempt"], failed["attempt"], recovered["attempt"]] == [1, 1, 2]
        assert len(_of(log, "tool.started")) == len(_of(log, "tool.result")) == 1
        assert len(_of(log, "turn.opened")) == 1
        [result] = _of(log, "tool.result")
        [request] = seen
        assert request["messages"][-1] == {
            "role": "tool",
            "tool_call_id": "call_9",
            "content": result["item"]["output"],
        }
        [event] = _of(await world.log(world.boss.id), "event.came")
        assert event["name"] == "worker.done" and "noon" in event["data"]
        assert (await world.worker()).model == "6 Luna"
    finally:
        await subq.close()


@pytest.mark.parametrize("use_proxy", [False, True])
async def test_worker_billing_fallback_is_reported_to_the_boss_and_replayed(
    use_proxy: bool,
) -> None:
    result = "The train leaves at noon."
    seen, proxied = [], []
    subq = _subq(seen, text=None if use_proxy else result)
    proxy = _sdk("proxy", lambda body: _response(result), proxied) if use_proxy else None
    world = await _world(
        boss=[_send_worker("Find the train."), _said("Asked."), _said("Reported.")],
        worker=[],
        anthropic=_Refused("Your credit balance is too low to access the Anthropic API."),
        subq=subq,
        openai_proxy=proxy,
    )
    reader = await world.gems.create_worker(world.boss, "reader", model="Sonnet 5.5")
    try:
        world.chat.send(str(world.boss.id), "Find the train.", world.client.deliver)
        await _until(lambda: len(world.boss_model.requests) == 3)
        await _quiet(world, world.boss.id, reader.id)

        boss_log = await world.log(world.boss.id)
        [event] = _of(boss_log, "event.came")
        assert event["name"] == "worker.done"
        for text in (
            "Anthropic Sonnet 5.5 failed (insufficient credits or quota)",
            "Tried SubQ Savant 1.4",
            result,
            "Tell the user about the fallback and task outcome.",
            "The worker's configured model is unchanged by fallback.",
        ):
            assert text in event["data"]
        if use_proxy:
            assert "SubQ Savant 1.4 failed (insufficient credits or quota)" in event["data"]
            assert "Tried OpenAI 6 Luna via CLIProxy" in event["data"]
        else:
            assert "CLIProxy" not in event["data"]
        assert "worker_model" not in event
        assert (await world.worker()).model == "Sonnet 5.5"

        sent = _of(boss_log, "request.sent")[-1]
        replay = await world.conversations.log_sent(str(world.boss.id), sent["seq"])
        assert replay["exact"]
        assert replay["items"] == world.boss_model.requests[-1]["input"]
        assert event["data"] in replay["items"][-1]["content"]
        assert len(seen) == 1 and len(proxied) == int(use_proxy)
    finally:
        await subq.close()
        if proxy is not None:
            await proxy.close()


async def test_compaction_uses_the_fallback_schema_and_successful_attempt_boundary() -> None:
    seen = []
    subq = _subq(seen, text=json.dumps(_fields("To save.")))
    setup = await _chat(_said("Hello."), [_delta('{"unfinished":'), _overload()], thinking="max")
    setup = setup.again(subq=subq, vercel=cast("Any", _NoKey()))
    socket, linked = await _open(setup.service())
    try:
        socket.send(setup.gem.id, "Please keep my goal.")
        await socket.until("chat.done")
        compacted = await (await _compactions(setup)).compact(str(setup.gem.id))
        assert "To save." in compacted.summary
        [request] = seen
        assert setup.llm.requests[-1]["reasoning"] == {"effort": "max"}
        assert request["reasoning_effort"] == "max"
        assert request["messages"][0] == {"role": "system", "content": INSTRUCTIONS}
        assert request["response_format"]["json_schema"]["schema"] == SCHEMA
        log, _ = await setup.conversations.log_page(str(setup.gem.id))
        initial, chosen = [entry for entry in _of(log, "request.sent") if "compaction" in entry]
        assert initial["request"] == chosen["request"]
        assert [initial["attempt"], chosen["attempt"]] == [1, 2]
        assert compacted.through == chosen["seq"]
        rebuilt = await setup.conversations.log_sent(str(setup.gem.id), chosen["seq"])
        assert rebuilt["exact"]
        assert rebuilt["model"]["provider"] == "SubQ"
        assert rebuilt["thinking"] == "max"
        assert rebuilt["instructions"] == [{"name": "compaction", "text": INSTRUCTIONS}]
    finally:
        await _close(socket, linked)
        await subq.close()


async def test_cutting_an_active_request_does_not_try_a_fallback() -> None:
    seen = []
    subq = _subq(seen, text="Unexpected.")
    setup = (await _chat([asyncio.Event()], _said("Second reply."))).again(subq=subq)
    socket, linked = await _open(setup.service())
    try:
        socket.send(setup.gem.id, "Hello.")
        await _until(lambda: len(setup.llm.requests) == 1)
        socket.send(setup.gem.id, "Interrupt.")
        await socket.until("chat.cut")
        await socket.until("chat.done")
        assert not seen
        log, _ = await setup.conversations.log_page(str(setup.gem.id))
        cut, done = _of(log, "request.done")
        assert (cut["outcome"], cut["attempt"]) == ("cut", 1)
        assert (done["outcome"], done["attempt"]) == ("done", 1)
    finally:
        await _close(socket, linked)
        await subq.close()
