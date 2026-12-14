"""
Cold start: what a gem's conversation is sent once its provider's cache is gone.

When it is one, and which results are sent expired from then on, is the contract's
("A cold start" in `docs/chat-contract.md`).

The last request is read from the log's `request.sent` entries, which are written like
everything else that happened: one lost to a failed write makes the next reply see an
older request, and it may start cold while the cache is still warm. That costs one
writing of the cache again; what is sent stays the same from then on.

What is stored is never changed: only what the model is sent. And what is sent is
worked out from what is stored and the line alone, so every request of a sitting starts
with the same bytes as the one before it, and the cache holds again from the cold start.
"""

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Literal, NamedTuple

from app.entities.loop import ResultMark
from app.entities.model import SEARCH_TOOL, CallResult, Item, Provider

__all__ = [
    "CACHE_LIFETIME",
    "EXPIRED",
    "KEEP_UNDER",
    "Cache",
    "Numbered",
    "Reason",
    "as_sent",
    "cold",
    "compacted_since",
]

# How long each provider keeps a prompt cache after it was last used. Anthropic's lasts
# five minutes unless a request asks for longer, and ours do not (see `model.py`).
# SubQ keeps an implicit cache for as long as a session is active, and does not publish
# its lifetime: this is the same as OpenAI's, kept conservative. Vercel is a gateway,
# and what caches behind it is each maker's: the shortest of them is assumed. Guessing
# it wrong only moves the cold start's line early or late, never what is stored.
CACHE_LIFETIME: dict[Provider, timedelta] = {
    "Anthropic": timedelta(minutes=5),
    "OpenAI": timedelta(minutes=30),
    "SubQ": timedelta(minutes=30),
    "Vercel": timedelta(minutes=5),
}

# What an expired result is sent as, in place of its output.
EXPIRED = (
    "[Result expired: no longer kept. If you need it, call the tool again. If it was an "
    "action, it already happened: do not repeat it.]"
)

# A result shorter than this many characters is never expired: it costs little to keep,
# and it is where what an action did is said (an id, "done"). Set it to 0 to expire
# every result.
KEEP_UNDER = 1500

# Why a conversation starts cold.
type Reason = Literal["quiet", "settings", "compaction"]


class Numbered(NamedTuple):
    """One thing a gem remembers, with what decides whether it is sent expired."""

    # Its number in the gem's log, or None for one numbered after every request so far.
    seq: int | None
    item: Item
    # What a call's result stands for beyond its text (see `conversation_store.Kept`).
    mark: ResultMark | None = None
    # For a stub call of ours and its result: the call whose result they carry. For an
    # event: the number of the `event.came` it tells.
    delivers: str | int | None = None


class Cache(NamedTuple):
    """Where a gem's cache stands, since the gem was last reset."""

    # The number of the last request sent. None if there was none.
    sent: int | None = None
    # The number of the last request that could keep a cache alive, and when it was sent:
    # a compaction's own cannot. None if there was none.
    cached: int | None = None
    sent_at: datetime | None = None
    # The line drawn by the latest cold start: results before it are sent expired. None
    # if there was none.
    before: int | None = None
    # The number of the latest compaction's own entry (`context.compacted`). None if
    # there was none.
    compacted: int | None = None


def cold(cache: Cache, provider: Provider, *, changed: bool, now: datetime) -> Reason | None:
    """Why a conversation starts cold now, or None if it does not.

    `provider` is the one the conversation's model belongs to, and `changed` whether the
    model, the instructions, the tools or the thinking level differ from those the last
    request that is not a
    compaction's own was made with (see `gem_log.Recording.describe`). When more than
    one reason holds, `settings` comes first, then `compaction`, then `quiet`.
    """
    if cache.sent is None:
        return None  # nothing was sent, so nothing could be cached
    if cache.before is not None and cache.before >= cache.sent:
        return None  # nothing was sent since the latest cold start: the line cannot move
    if changed:
        return "settings"
    if compacted_since(cache):
        return "compaction"
    if cache.sent_at is not None and now - cache.sent_at > CACHE_LIFETIME[provider]:
        return "quiet"
    return None


def compacted_since(cache: Cache) -> bool:
    """Whether a compaction was stored since the last request that is not a compaction's own.

    Or since the gem was last reset, if there was none. No request after it reads the
    cache the gem had.
    """
    if cache.compacted is None:
        return False
    return cache.cached is None or cache.compacted > cache.cached


def as_sent(entries: Sequence[Numbered], before: int | None) -> list[Item]:
    """The items as the model is sent them, with the results before `before` expired.

    One item for each entry, in the same order. Only the output of a result is ever
    replaced, so every call keeps a result. Never expired: a search's result (it loads
    deferred tools), a result with a mark or one a stub carries (they say what became of
    a call), and one shorter than `KEEP_UNDER`. Everything else is the same item.
    """
    if before is None:
        return [entry.item for entry in entries]
    searches = {
        entry.item["call_id"]
        for entry in entries
        if "type" in entry.item
        and entry.item["type"] == "function_call"
        and entry.item["name"] == SEARCH_TOOL
    }
    sent: list[Item] = []
    for entry in entries:
        item = entry.item
        if (
            entry.seq is not None
            and entry.seq < before
            and "type" in item
            and item["type"] == "function_call_output"
            and item["call_id"] not in searches
            and entry.mark is None
            and entry.delivers is None
            and len(item["output"]) >= KEEP_UNDER
        ):
            # A new item: the stored one is never changed.
            item = CallResult(type="function_call_output", call_id=item["call_id"], output=EXPIRED)
        sent.append(item)
    return sent
