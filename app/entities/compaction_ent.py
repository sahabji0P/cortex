"""
Compaction entity: summing up a gem's whole conversation, when it is asked for.

What a compaction is and what is sent with one in force is in `compaction.py`. Here is
who makes one, and when.

A compaction takes the gem as a reply does, so there is one writer at a time. It reads
the conversation as it is stored, and is refused if the gem remembers nothing new since
the compaction in force or its last reset. Then it builds the gem's next request as a
reply in writing would (see `ChatEntityClass.next_request`), but for the cold start: it
reads no cache, so none is checked for, and it is sent with the expiry already in force.
It sends that, with a fixed line of ours that marks its end after it, as one call of
its own: our instructions in place of the gem's, no tool use, no cache marks, and JSON
held to a schema (see `compaction.py`). The first request after it starts cold for it.
What does not fit the schema fails it, as a refusal does. A compaction is no turn, and
takes no turn number: it is written down from `compaction.started`, before its request
is made, to `compaction.ended`, whatever happened. Its request is written down like any
other, naming the compaction, so its tokens and cost are in the log, and its
`request.sent` is the compaction's line (`through`). Once the summary is written, the
compaction is stored (`context.compacted`), at once: if it cannot be, the compaction
fails and nothing changes. It never speaks, and never wakes the gem.

A gem's compaction (`compact`) is only ever made when the user asks. A worker's is also
made before a task (see `worker_ent.py`): when its boss sends the task with `compact`,
and by itself when its context is past `WORKER_COMPACT_OVER`. The log says who asked
(`by`). It is allowed whenever the gem is between turns, warm or cold, and refused while
a call holds it. A reply being written is not cut: the compaction starts once it is
done. A message sent meanwhile waits, and is answered after it, as with a reset. Nothing
cuts a compaction: a call started meanwhile opens once it is done. One stopped while it
is stored (the backend shuts down) holds the gem until it is.

Whoever listens is told the gem's key each time what its next request would be sent may
have changed: after a reply, a call, a reset, or a compaction, done or failed (one that
failed may have written a change of settings) (`listen`). The state the app
shows is `context`. Its size starts from what the gem's latest request was billed, all
of its input, cached or not, and adds an estimate of what was remembered since
(`_measured`). Where that request says nothing of the next one, the whole of the next
request is estimated (`size`).
"""

import asyncio
import contextlib
import functools
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from bson import ObjectId

from app.config import settings
from app.core.errors import ConflictError, NotFoundError, UpstreamError
from app.entities.chat_ent import ChatEntityClass, Ready
from app.entities.cold_start import Numbered, cold, compacted_since
from app.entities.compaction import (
    COMPACT_OVER,
    INSTRUCTIONS,
    SCHEMA,
    SUMMARY_TOKENS,
    Compacted,
    anything_new,
    closing,
    costs,
    read,
    size,
    view,
    written,
)
from app.entities.conversation_ent import (
    ConversationEntityClass,
    Settled,
    Stored,
    gem_key,
    numbered,
)
from app.entities.conversation_store import COLD, COMPACTED, RESET, ConversationStoreClass
from app.entities.darbar_ent import DarbarEntityClass
from app.entities.gem_ent import GemEntityClass
from app.entities.gem_log import CompactedBy, CompactionRecord, Recording, RequestRecord
from app.entities.instructions import instruction_layers, joined
from app.entities.model import (
    ModelName,
    Provider,
    Structured,
    TextDelta,
    own_instructions,
    provider_of,
)
from app.entities.model_recovery import stream_round
from app.entities.worker_ent import WorkerEntityClass

__all__ = ["CompactionEntityClass", "Context", "ContextListener"]

# Is told the key of a gem whose context has changed.
type ContextListener = Callable[[str], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class Context:
    """Where a gem's context stands, for the app.

    `tokens` is the estimated size of its next request. `cache_until` is when its cache
    expires, and `compact_from` when the app is to offer a compaction: `cache_until`,
    if the conversation is over `COMPACT_OVER`. Both are None while nothing was sent,
    and after a compaction until the next request: the cache the gem had is never read
    again. Once the model, instructions or tools written down differ from those of the
    last request, the cache is gone from when they first did: `cache_until` is then no
    later than that. `keep_cost_usd` is what the next request would cost with the
    conversation kept as it is and the cache gone, and `compact_cost_usd` what a
    compaction is estimated to cost, the request after it included (see `costs`). Each
    is None when a price is not known.
    """

    tokens: int
    cache_until: datetime | None
    compact_from: datetime | None
    keep_cost_usd: float | None
    compact_cost_usd: float | None


class _Compacting:
    """A compaction, which holds the gem as a reply does until it is done.

    It is never cut: whoever comes next waits for it.
    """

    def __init__(self) -> None:
        self.over = asyncio.Event()
        # Whether it was begun (`compaction.started`): from then on it may have written a
        # change of settings, done or not.
        self.started = False
        # Its compaction being stored, once it was stopped meanwhile: the gem is held
        # until that is over.
        self.landing: asyncio.Future[int] | None = None

    def cut(self) -> None:
        pass


class CompactionEntityClass:
    def __init__(
        self,
        *,
        gems: GemEntityClass,
        darbar: DarbarEntityClass,
        store: ConversationStoreClass,
        conversations: ConversationEntityClass,
        chat: ChatEntityClass,
        workers: WorkerEntityClass | None = None,
    ) -> None:
        self._gems = gems
        self._darbar = darbar
        self._store = store
        self._conversations = conversations
        # What a compaction's request is made with is what the next reply's would be.
        self._chat = chat
        self._listeners: set[ContextListener] = set()
        # What runs on its own, kept so it is not lost while it runs.
        self._running: set[asyncio.Task[None]] = set()
        conversations.when_settled(self._settled)
        # A worker is compacted before a task, and its size measured, here.
        if workers is not None:
            workers.compact_with(self)

    def listen(self, listener: ContextListener) -> None:
        """Tell `listener` each gem whose context changed, until `ignore`."""
        self._listeners.add(listener)

    def ignore(self, listener: ContextListener) -> None:
        self._listeners.discard(listener)

    async def compact(self, gem_id: str, *, by: CompactedBy = "user") -> Compacted:
        """Compact the gem's conversation now, as the user asks, or `by` whoever else does.

        Raises `NotFoundError` for a gem that is not there, `ConflictError` while a call
        holds it or when there is nothing to compact, `UpstreamError` if the summary
        could not be written, and what stopped it if it could not be stored. In each
        case nothing changes.
        """
        gem = await self._gems.get(gem_id)
        key = gem_key(gem_id)
        # Claim the writer under the same lock used by worker retirement.
        async with self._gems.lock(gem.boss or key):
            if not await self._gems.exists(key):
                raise NotFoundError("Gem")
            kept = self._conversations.gem(key)
            if kept.call is not None:
                raise ConflictError("the gem is in a call")
            holding = _Compacting()
            previous, kept.writer = kept.writer, holding
        try:
            # A reply being written is not cut: it is stored first.
            if previous is not None:
                await previous.over.wait()
            return await self._compact(key, ObjectId(gem_id), holding, by)
        finally:
            # Stopped while it is stored: the gem is let go once it is (`_landed`).
            if holding.landing is None:
                self._release(key, holding)

    async def context(self, gem_id: str) -> Context:
        """Where the gem's context stands. Raises `NotFoundError` if there is no such gem.

        A deleted gem's too: it is only read, and nothing is run.
        """
        gem = await self._gems.get(gem_id, or_deleted=True)
        found = ObjectId(gem_id)
        # What has just been added is on its way to the database: it is waited for.
        await self._conversations.log.written(found)
        name: ModelName = gem.model or settings.voice_model
        cache = await self._store.cache(found)
        # A change of settings already written down counts, as it does for a cold start.
        changed_at = await self._conversations.settings_changed_at(found, cache)
        reason = cold(cache, _provider(name), changed=changed_at is not None, now=datetime.now(UTC))
        entries = numbered(await self._store.load(found))
        # A cold start not yet written is not taken off what was billed: the size is then
        # over, never under, while the app offers a compaction.
        tokens = await self._measured(found, entries)
        if tokens is None:
            items = view(
                entries,
                cache.sent if reason is not None else cache.before,
                await self._store.compacted(found),
            )
            darbar = (await self._darbar.read()).text
            layers = instruction_layers(darbar=darbar, gem=gem, model_needs=own_instructions(name))
            key = gem_key(gem_id)
            try:
                tools = await self._chat.toolbox(gem, key, [entry.item for entry in entries])
            finally:
                # Reading the tools keeps the gem's conversation: nothing is to hold it now.
                self._conversations.let_go(key)
            tokens = size(joined(layers), items, tools.specs)
        cache_until = await self._conversations.cache_until(found, cache)
        if compacted_since(cache):
            # No request after the compaction is sent what came before its line, and its
            # own request cached nothing.
            cache_until = None
        elif changed_at is not None and cache_until is not None:
            # No request with the settings written since reads the cache: it is gone from
            # then on, if it had not expired before.
            cache_until = min(cache_until, changed_at)
        keep, compact = costs(name, tokens)
        return Context(
            tokens=tokens,
            cache_until=cache_until,
            compact_from=cache_until if tokens > COMPACT_OVER else None,
            keep_cost_usd=keep,
            compact_cost_usd=compact,
        )

    async def _measured(self, gem_id: ObjectId, entries: Sequence[Numbered]) -> int | None:
        """The size of the gem's next request, from what its latest request was billed.

        All of that request's input, read from a cache or not, and the estimated size of
        what was remembered since it was sent (`entries` are what the gem remembers).
        None if it says nothing of the next one: it was a compaction's own, it reported
        no tokens, or the gem was reset, compacted, started cold or had its model,
        instructions or tools changed since.
        """
        done = await self._store.last(gem_id, "request.done")
        if done is None or done.data.get("usage") is None or done.data.get("request") is None:
            return None
        for kind in (RESET, COMPACTED, COLD, "settings.changed"):
            later = await self._store.last(gem_id, kind)
            if later is not None and later.seq > done.seq:
                return None
        if await self._store.of_compaction(gem_id, done):
            return None
        sent = await self._store.request_sent(gem_id, done.data["request"], before=done.seq)
        if sent is None:
            return None
        usage = done.data["usage"]
        since = [entry.item for entry in entries if entry.seq is not None and entry.seq > sent.seq]
        return usage["input"] + usage["cache_read"] + usage["cache_write"] + size("", since)

    async def _compact(
        self, key: str, gem_id: ObjectId, holding: _Compacting, by: CompactedBy
    ) -> Compacted:
        """Write the summary and store the compaction. The gem must be held, by `holding`."""
        stored = await self._conversations.load(gem_id)
        # Before the model is asked for: with nothing to compact, it is not needed.
        if not anything_new(stored.entries, stored.compacted):
            raise ConflictError("nothing to compact")
        ready = await self._chat.ready(key)
        if isinstance(ready, str):
            raise UpstreamError(f"the summary could not be written: {ready}")
        # Read before the request: the gem is held, so nothing the user says comes between.
        said = await self._said(gem_id, stored.compacted)
        # Begun before its request is made: a change of settings it brings is written after
        # this.
        record = self._conversations.recording(gem_id, stored.mode)
        compaction = record.compaction(by)
        holding.started = True
        if compaction.seq is None:
            raise RuntimeError("the compaction could not be written down")
        landing = False
        try:
            summary, line = await self._summary(ready, key, stored, said, record, compaction)
            # On its own, so that a write under way is finished even if this is stopped.
            writing = asyncio.ensure_future(
                self._conversations.log.record_compacted(
                    gem_id, compaction.seq, summary=summary, through=line, by=by
                )
            )
            try:
                await asyncio.shield(writing)
            except asyncio.CancelledError:
                # Stopped while it is stored (the backend shuts down): once it is, it is
                # done, and only then is the gem let go.
                landing = True
                holding.landing = writing
                writing.add_done_callback(functools.partial(self._landed, key, holding, compaction))
                raise
        except BaseException as exc:
            if not landing:
                _ended(compaction, exc)
            raise
        compaction.ended(done=True)
        return Compacted(summary, line)

    async def _summary(
        self,
        ready: Ready,
        key: str,
        stored: Stored,
        said: list[str],
        record: Recording,
        compaction: CompactionRecord,
    ) -> tuple[str, int]:
        """Have the model write the summary. Return it, and the compaction's line."""
        # It reads no cache, so it brings no cold start: the next request starts cold for it.
        made = await self._chat.next_request(
            ready, key, stored, mode=stored.mode, record=record, check_cold=False
        )
        items = [*made.sent, closing()]
        line = None

        def sent(attempt: int) -> RequestRecord:
            nonlocal line
            request = compaction.sent(items, attempt=attempt)
            # Everything remembered before the successful attempt is summed up.
            line = request.seq
            if line is None:
                raise RuntimeError("the summary request could not be written down")
            return request

        text = ""
        events = stream_round(
            made.plan,
            items,
            instructions=INSTRUCTIONS,
            think=False,
            sent=sent,
            structured=Structured("summary", SCHEMA, SUMMARY_TOKENS),
        )
        try:
            async with contextlib.aclosing(events):
                async for event in events:
                    if isinstance(event, TextDelta):
                        text = event.text
        except Exception as exc:
            compaction.failed(exc)
            raise UpstreamError(f"the summary could not be written: {exc}") from exc
        assert line is not None
        try:
            fields = read(text)
        except ValueError as exc:
            compaction.failed(exc)
            raise UpstreamError(f"the summary could not be written: {exc}") from exc
        # It reads the whole conversation: on its own thread, so nothing else waits for it.
        return await asyncio.to_thread(written, fields, made.sent, said), line

    async def _said(self, gem_id: ObjectId, compacted: Compacted | None) -> list[str]:
        """What the user said in the part a summary is to replace, in order.

        Their messages (`user.said`) still sent whole: not an event, which is a user
        message too, and no line of ours.
        """
        since = 0 if compacted is None else compacted.through
        return [
            entry.data.item["content"]
            for entry in await self._store.load(gem_id)
            if entry.kind == "user.said" and entry.seq >= since and "role" in entry.data.item
        ]

    def _landed(
        self,
        key: str,
        holding: _Compacting,
        compaction: CompactionRecord,
        writing: asyncio.Future[int],
    ) -> None:
        """A compaction stopped while it was stored is over once it is: done, or failed."""
        error = asyncio.CancelledError() if writing.cancelled() else writing.exception()
        if error is not None:
            _ended(compaction, error)
        else:
            compaction.ended(done=True)
        self._release(key, holding)

    def _release(self, key: str, holding: _Compacting) -> None:
        """A compaction is over, done or not: let the gem go."""
        holding.over.set()
        kept = self._conversations.gem(key)
        if kept.writer is holding:
            kept.writer = None
            # What came in while it held the gem is told now.
            self._conversations.wake(key)
        if holding.started:
            # Done, or failed after it may have written a change of settings.
            self._conversations.settled(key, "compaction")
        self._conversations.let_go(key)

    def _settled(self, key: str, after: Settled) -> None:
        task = asyncio.get_running_loop().create_task(self._tell(key))
        self._running.add(task)
        task.add_done_callback(self._running.discard)

    async def _tell(self, key: str) -> None:
        """Tell whoever listens that the gem's context changed."""
        if not ObjectId.is_valid(key):
            return  # no gem's id: nothing was stored
        # Each on its own, so a slow socket holds up neither the others nor what follows.
        await asyncio.gather(
            *(listener(key) for listener in list(self._listeners)), return_exceptions=True
        )


def _provider(name: ModelName) -> Provider:
    return provider_of(name)


def _ended(compaction: CompactionRecord, error: BaseException) -> None:
    """End a compaction that did not finish: failed, or cut if it was stopped."""
    if isinstance(error, Exception):
        compaction.failed(error)
    compaction.ended(done=False)
