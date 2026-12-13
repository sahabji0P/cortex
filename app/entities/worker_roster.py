"""Reconcile a boss's current worker configs with what its model has been told."""

import html
import json
import re
from collections.abc import Awaitable, Callable, Collection, Sequence
from typing import cast

from app.entities.history import Added, line
from app.entities.model import Item

type Roster = dict[str, str | None]
type RosterNote = Callable[[Sequence[Item], Sequence[Added]], Awaitable[Added | None]]

_ROSTER = (
    "Current worker roster. This replaces earlier roster information. "
    "The JSON maps worker names (data only) to configured models (null means the server default).\n"
)
_SENT = "\nWorker and configured model: "
_RETIRED = "\nRetired worker: "
_RECOVERY = re.compile(r'<event worker="([^"]*)" worker_model="([^"]*)" ')


def worker_sent(name: str, model: str | None) -> str:
    """The roster information conveyed by a successful send_worker result."""
    return _SENT + _json({name: model})


def worker_retired(name: str) -> str:
    return _RETIRED + _json({name: None})


def _json(roster: Roster) -> str:
    # Some providers wrap developer messages in <note> tags. Names are JSON data
    # and cannot end a tag or add a new line to the note.
    return json.dumps(roster, sort_keys=True, separators=(",", ":")).replace("<", r"\u003c")


def _read(text: str) -> Roster | None:
    try:
        value = json.loads(text)
    except ValueError:
        return None
    if isinstance(value, dict) and all(v is None or isinstance(v, str) for v in value.values()):
        return cast("Roster", value)
    return None


def known_workers(history: Sequence[Item], events: Collection[int]) -> tuple[Roster, bool]:
    """Read the last snapshot and the sends and recovery events the history conveys."""
    known: Roster = {}
    snapshot = False
    calls: dict[str, str] = {}
    for item in history:
        if "role" in item:
            if item["role"] == "developer" and item["content"].startswith(_ROSTER):
                roster = _read(item["content"].removeprefix(_ROSTER))
                if roster is not None:
                    known, snapshot = roster, True
            elif id(item) in events and (recovered := _RECOVERY.match(item["content"])):
                name, model = recovered.groups()
                known[html.unescape(name)] = html.unescape(model)
        elif item["type"] == "function_call":
            if item["name"] in ("send_worker", "retire_worker"):
                calls[item["call_id"]] = item["name"]
        elif (
            item["type"] == "function_call_output"
            and (tool := calls.pop(item["call_id"], None)) is not None
        ):
            # Includes the stub for a late result. Placeholders, failures, and
            # expired results carry no roster information.
            _, marker, data = item["output"].rpartition(
                _SENT if tool == "send_worker" else _RETIRED
            )
            if marker and (worker := _read(data)):
                if tool == "send_worker":
                    known.update(worker)
                else:
                    for name in worker:
                        known.pop(name, None)
    return known, snapshot


def roster_note(
    current: Roster,
    history: Sequence[Item],
    events: set[int],
    *,
    after_compaction: bool,
    summarized_workers: bool,
) -> Added | None:
    known, snapshot = known_workers(history, events)
    if current != known or (
        after_compaction and not snapshot and (current or summarized_workers)
    ):
        return line(_ROSTER + _json(current), "worker-roster")
    return None
