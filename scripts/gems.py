"""Export gems with their conversations to a file, and import them into a database.

For backups, and for moving gems to another database or machine. Run from the
repository root; the database is the one in `.env` (`MONGODB_URL`, `MONGODB_DB_NAME`),
unless `--db` names another on the same server:

    uv run python -m scripts.gems export --out gems.json             # every gem
    uv run python -m scripts.gems export GEM_ID ... --out gems.json  # these gems
    uv run python -m scripts.gems import gems.json --dry-run         # what it would write
    uv run python -m scripts.gems import gems.json --db other

A gem comes with its workers and every entry of their logs, exactly as stored and with
their ids. Every gem means the deleted ones too, with their `deleted_at`: a backup keeps
everything, and a deleted gem is imported deleted. What is copied and what is not, what
an import refuses, and what a backend running on the database sees: docs/gems.md,
"Backing up and moving gems".
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bson import ObjectId, json_util
from bson.binary import UuidRepresentation

from app.adapters.docdb_adp import DocDBAdapterClass
from app.config import settings
from app.entities.conversation_store import LogEntry
from app.entities.gem_ent import GemConfig, name_key

FORMAT = "cortex-gems"
VERSION = 1

# Canonical, so every value comes back as the type it was stored as: a 64-bit integer
# stays one. Times come back as the database keeps them, in UTC without a zone.
_JSON = json_util.CANONICAL_JSON_OPTIONS.with_options(
    uuid_representation=UuidRepresentation.STANDARD, tz_aware=False
)
# How many ids one query names.
_BATCH = 1000

type Document = dict[str, Any]


class Refused(Exception):
    """Nothing was written or exported, for these reasons."""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = list(problems)


class NotTakenOut(Exception):
    """An import stopped part-way, and what it had written could not all be taken out.

    `owners` are the ids of the file's gems and workers: of each, the config and the log
    entries may be in the database, and nothing else of them was there before.
    """

    def __init__(self, owners: Sequence[ObjectId]) -> None:
        listed = ", ".join(str(owner) for owner in owners)
        super().__init__(
            "The import stopped part-way, and what it wrote could not all be taken out. "
            f"Delete the configs (Gems, by _id) and the log entries (GemLog, by gem_id) "
            f"of: {listed}"
        )
        self.owners = list(owners)


def dumps(data: Document) -> str:
    """An export as its file holds it: the header in plain JSON, the gems in Extended JSON."""
    gems = json.loads(json_util.dumps(data["gems"], json_options=_JSON))
    return json.dumps({**data, "gems": gems}, indent=1)


def loads(text: str) -> Document:
    return json_util.loads(text, json_options=_JSON)


async def export_gems(docdb: DocDBAdapterClass, ids: Sequence[str], *, database: str) -> Document:
    """The gems named, or every gem if none is, with their workers and all their logs.

    Raises `Refused` if an id names no gem, or names a worker.
    """
    if ids:
        problems = [f"{given} is not a gem's id" for given in ids if not ObjectId.is_valid(given)]
        wanted = list(dict.fromkeys(ObjectId(given) for given in ids if ObjectId.is_valid(given)))
        found = {
            document["_id"]: document
            for document in await docdb.documents(GemConfig, filters={"_id": {"$in": wanted}})
        }
        for gem_id in wanted:
            document = found.get(gem_id)
            if document is None:
                problems.append(f"There is no gem with the id {gem_id}")
            elif document.get("boss") is not None:
                problems.append(
                    f"{gem_id} is a worker of gem {document['boss']}: export its gem, "
                    "which brings its workers"
                )
        if problems:
            raise Refused(problems)
        gems = [found[gem_id] for gem_id in wanted]
    else:
        # A config from before workers has no `boss`: `None` matches it too.
        gems = await docdb.documents(GemConfig, filters={"boss": None}, sort=[("created_at", 1)])
    workers = await docdb.documents(
        GemConfig,
        filters={"boss": {"$in": [str(gem["_id"]) for gem in gems]}},
        sort=[("created_at", 1)],
    )
    owners = [gem["_id"] for gem in gems] + [worker["_id"] for worker in workers]
    logs: dict[ObjectId, list[Document]] = {owner: [] for owner in owners}
    for batch in _batches(owners):
        for entry in await docdb.documents(
            LogEntry, filters={"gem_id": {"$in": batch}}, sort=[("gem_id", 1), ("seq", 1)]
        ):
            logs[entry["gem_id"]].append(entry)

    def with_log(config: Document) -> Document:
        return {"config": config, "log": logs[config["_id"]]}

    return {
        "format": FORMAT,
        "version": VERSION,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "database": database,
        "counts": {
            "gems": len(gems),
            "workers": len(workers),
            "log_entries": sum(len(log) for log in logs.values()),
        },
        "gems": [
            {
                **with_log(gem),
                "workers": [
                    with_log(worker) for worker in workers if worker["boss"] == str(gem["_id"])
                ],
            }
            for gem in gems
        ],
    }


async def import_gems(docdb: DocDBAdapterClass, data: Document, *, dry_run: bool) -> list[str]:
    """Write the file's gems, their workers and their logs, all of them or none.

    Returns a line for each gem. Raises `Refused`, having written nothing, if the file
    is not an export, anything in it is in the database already, or one of its gems
    would take a name another gem has. With `dry_run`, it writes nothing either way.
    """
    gems, workers, entries = _read(data)
    configs = gems + workers
    owners = [config["_id"] for config in configs]
    problems: list[str] = []
    for batch in _batches(owners):
        for found in await docdb.documents(GemConfig, filters={"_id": {"$in": batch}}):
            what = "gem" if found.get("boss") is None else "worker"
            problems.append(f"The {what} {found['_id']} is in the database already")
    for owner in owners:
        if count := await docdb.count(LogEntry, filters={"gem_id": owner}):
            problems.append(f"{owner} has {count} log entries in the database already")
    entry_ids = [entry["_id"] for entry in entries]
    taken = 0
    for batch in _batches(entry_ids):
        taken += await docdb.count(LogEntry, filters={"_id": {"$in": batch}})
    if taken:
        problems.append(f"{taken} of the log entries' ids are in the database already")
    problems += await _names_taken(docdb, gems)
    if problems:
        raise Refused(problems)
    lines = [_line(gem) for gem in data["gems"]]
    if dry_run:
        return lines
    try:
        # The logs first, then the configs: a backend running on this database finds no
        # gem before its whole log is there.
        for batch in _batches(entries):
            await docdb.insert_documents(LogEntry, batch)
        await docdb.insert_documents(GemConfig, workers)
        await docdb.insert_documents(GemConfig, gems)
    except BaseException:
        # Failed, or interrupted (Ctrl-C cancels the task): nothing here was in the
        # database before, so what is there of it now is this import's, and is taken out
        # again. Left there, it would make the same import refuse to run again.
        await _take_out(docdb, owners, entry_ids)
        raise
    return lines


async def _names_taken(docdb: DocDBAdapterClass, gems: Sequence[Document]) -> list[str]:
    """Why the file's gems cannot come in by their names: no two gems have one name, a
    deleted gem aside (see docs/gems.md). A worker's name is its boss's business."""
    coming = [gem for gem in gems if gem.get("deleted_at") is None]
    ids = {gem["_id"] for gem in gems}
    held = {
        name_key(found["name"]): found["name"]
        for found in await docdb.documents(GemConfig, filters={"boss": None, "deleted_at": None})
        if found["_id"] not in ids
    }
    problems = [
        f"There is a gem called {held[name_key(gem['name'])]} in the database already"
        for gem in coming
        if name_key(gem["name"]) in held
    ]
    named = {name_key(gem["name"]): gem["name"] for gem in reversed(coming)}
    problems += [
        f"The file has more than one gem called {named[key]}"
        for key in _twice([name_key(gem["name"]) for gem in coming])
    ]
    return problems


async def _take_out(
    docdb: DocDBAdapterClass, owners: Sequence[ObjectId], entry_ids: Sequence[ObjectId]
) -> None:
    """Take out what an import wrote. Raises `NotTakenOut` if it cannot."""
    try:
        for batch in _batches(entry_ids):
            await docdb.delete_many(LogEntry, {"_id": {"$in": batch}})
        await docdb.delete_many(GemConfig, {"_id": {"$in": owners}})
    except BaseException as err:
        raise NotTakenOut(owners) from err


def _read(data: Document) -> tuple[list[Document], list[Document], list[Document]]:
    """The gems, the workers and the log entries of an export, checked that they belong."""
    if data.get("format") != FORMAT or data.get("version") != VERSION:
        raise Refused([f"This is not an export this script reads ({FORMAT}, version {VERSION})"])
    gems: list[Document] = []
    workers: list[Document] = []
    entries: list[Document] = []
    problems: list[str] = []

    def take(one: Document, boss: str | None) -> None:
        config = one["config"]
        if config.get("boss") != boss:
            problems.append(f"{config['_id']} has the wrong boss for where it is in the file")
        (gems if boss is None else workers).append(config)
        for entry in one["log"]:
            if entry["gem_id"] != config["_id"]:
                problems.append(f"A log entry of {config['_id']} names another gem")
            entries.append(entry)

    for gem in data["gems"]:
        take(gem, None)
        for worker in gem["workers"]:
            take(worker, str(gem["config"]["_id"]))
    ids = [config["_id"] for config in gems + workers]
    problems += [f"{one} is in the file twice" for one in _twice(ids)]
    problems += [
        f"Gem {gem_id}'s log has the entry {seq} twice"
        for gem_id, seq in _twice([(entry["gem_id"], entry["seq"]) for entry in entries])
    ]
    if problems:
        raise Refused(problems)
    return gems, workers, entries


def _twice[T](values: Sequence[T]) -> list[T]:
    """The values found more than once, each once."""
    seen: set[T] = set()
    twice: dict[T, None] = {}
    for value in values:
        if value in seen:
            twice[value] = None
        seen.add(value)
    return list(twice)


def _batches[T](values: Sequence[T]) -> list[Sequence[T]]:
    return [values[start : start + _BATCH] for start in range(0, len(values), _BATCH)]


def _line(gem: Document) -> str:
    """A gem, its workers and its log, in one line."""
    config = gem["config"]
    entries = len(gem["log"]) + sum(len(worker["log"]) for worker in gem["workers"])
    return (
        f"{config['_id']} {config.get('name', '')!r}: {len(gem['workers'])} workers, "
        f"{entries} log entries"
    )


async def _main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.gems",
        description=(
            "Export gems with their workers and logs, or import them. Connections and "
            "watches are not exported. Import writes nothing if any gem in the file is in "
            "the database already. See docs/gems.md."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    exporting = commands.add_parser(
        "export",
        help="write gems to a file",
        description=(
            "Write the gems named, or every gem, with their workers and all their logs. "
            "Every gem includes the deleted ones, with their deleted_at, and their "
            "workers: a backup keeps everything. Ids must be gems': a worker comes with "
            "its gem. Connections and watches are not exported. Export a gem while it is "
            "quiet."
        ),
    )
    exporting.add_argument(
        "ids", nargs="*", metavar="GEM_ID", help="gems only; none = all, deleted ones too"
    )
    exporting.add_argument("--out", required=True, type=Path, help="a file that does not exist")
    importing = commands.add_parser(
        "import",
        help="load gems from a file",
        description=(
            "Write the file's gems, workers and logs, all or nothing: nothing is written if "
            "any of them is in the database already, a deleted gem too. A deleted gem comes "
            "in deleted. A backend running on the database "
            "need not stop, but reads the events waiting for a gem, and tells a gem of a "
            "worker's lost task, only when it starts. See docs/gems.md."
        ),
    )
    importing.add_argument("file", type=Path)
    importing.add_argument("--dry-run", action="store_true", help="only say what it would write")
    for command in (exporting, importing):
        command.add_argument(
            "--db", default=settings.mongodb_db_name, help="default: MONGODB_DB_NAME"
        )
    args = parser.parse_args(argv)

    if args.command == "export" and args.out.exists():
        print(f"{args.out} exists already: name another file", file=sys.stderr)
        return 1
    data = loads(args.file.read_text()) if args.command == "import" else None
    docdb = DocDBAdapterClass()
    await docdb.initialize(args.db)
    try:
        if data is None:
            exported = await export_gems(docdb, args.ids, database=args.db)
            args.out.write_text(dumps(exported))
            counts = exported["counts"]
            print(
                f"Exported {counts['gems']} gems, {counts['workers']} workers and "
                f"{counts['log_entries']} log entries from {args.db} to {args.out}"
            )
        else:
            lines = await import_gems(docdb, data, dry_run=args.dry_run)
            print(("Would write to " if args.dry_run else "Wrote to ") + f"{args.db}:")
            for line in lines:
                print(f"  {line}")
    except Refused as refused:
        print("Refused, nothing done:", file=sys.stderr)
        for problem in refused.problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    except NotTakenOut as left:
        print(f"{left} (in {args.db})", file=sys.stderr)
        return 1
    finally:
        await docdb.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
