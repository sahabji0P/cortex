"""Exporting gems with their workers and logs to a file, and importing them (`scripts/gems.py`).

The database is faked: documents as plain dicts, one list per collection, written and
read back as they are, with no model in between, as the real adapter's raw methods do.
A document is compared by its BSON, so a type that changed on the way (a 64-bit integer
read back as 32, say) shows as a difference.
"""

import asyncio
from collections.abc import Iterable, Mapping, MutableMapping, Sequence
from datetime import datetime
from typing import Any, Literal, cast

import bson
import pytest
from bson import ObjectId
from bson.int64 import Int64
from pydantic import BaseModel

from app.adapters.docdb_adp import DocDBAdapterClass
from scripts.gems import (
    FORMAT,
    NotTakenOut,
    Refused,
    dumps,
    export_gems,
    import_gems,
    loads,
)


def _name(collection: type[BaseModel]) -> str:
    return getattr(collection, "__collection_name__", collection.__name__)


class _DocDB:
    """The adapter's raw methods, faked. `breaks_after` fails a write after that many,
    with `breaks_with`; `deletes_break` fails every delete."""

    def __init__(self) -> None:
        self.collections: dict[str, list[dict[str, Any]]] = {}
        self.breaks_after: int | None = None
        self.breaks_with: BaseException = ConnectionError("the database went away part-way")
        self.deletes_break = False
        self._written = 0

    def _all(self, collection: type[BaseModel]) -> list[dict[str, Any]]:
        return self.collections.setdefault(_name(collection), [])

    @staticmethod
    def _matches(document: Mapping[str, Any], filters: Mapping[str, Any]) -> bool:
        def same(found: Any, wanted: Any) -> bool:
            if isinstance(wanted, dict) and set(wanted) == {"$in"}:
                return found in wanted["$in"]
            return found == wanted

        return all(same(document.get(key), value) for key, value in filters.items())

    async def documents(
        self,
        collection: type[BaseModel],
        *,
        filters: MutableMapping[str, Any],
        sort: Iterable[tuple[str, Literal[-1, 1]]] | None = None,
    ) -> list[dict[str, Any]]:
        found = [dict(d) for d in self._all(collection) if self._matches(d, filters)]
        for field, direction in reversed(list(sort or [])):
            found.sort(key=lambda document: document[field], reverse=direction == -1)
        return found

    async def insert_documents(
        self, collection: type[BaseModel], documents: Sequence[Mapping[str, Any]]
    ) -> None:
        for document in documents:
            if self.breaks_after is not None and self._written == self.breaks_after:
                self.breaks_after = None
                raise self.breaks_with
            self._all(collection).append(dict(document))
            self._written += 1

    async def count(self, collection: type[BaseModel], *, filters: MutableMapping[str, Any]) -> int:
        return len(await self.documents(collection, filters=filters))

    async def delete_many(
        self, collection: type[BaseModel], filters: MutableMapping[str, Any]
    ) -> int:
        if self.deletes_break:
            raise ConnectionError("the database went away")
        kept = [d for d in self._all(collection) if not self._matches(d, filters)]
        deleted = len(self._all(collection)) - len(kept)
        self.collections[_name(collection)] = kept
        return deleted


def _db(fake: _DocDB) -> DocDBAdapterClass:
    return cast("DocDBAdapterClass", fake)


_AT = datetime(2026, 11, 30, 9, 15, 2, 345000)


def _config(name: str, boss: ObjectId | None = None, *, old: bool = False) -> dict[str, Any]:
    if old:
        # A version 3 config, from before workers: no `boss` at all.
        return {"_id": ObjectId(), "version": 3, "name": name, "created_at": _AT}
    return {
        "_id": ObjectId(),
        "version": 4,
        "name": name,
        "boss": boss and str(boss),
        "created_at": _AT,
    }


def _log(gem_id: ObjectId, count: int) -> list[dict[str, Any]]:
    return [
        {
            "_id": ObjectId(),
            "gem_id": gem_id,
            "kind": "user.said",
            "seq": seq,
            "at": _AT,
            "turn": None,
            "data": {
                "item": {"role": "user", "content": f"line {seq}"},
                "big": Int64(seq),
                "x": 1.0,
            },
        }
        for seq in range(count)
    ]


class _World:
    """A source database with an old gem, a gem with two workers, and a gem left out."""

    def __init__(self) -> None:
        self.source = _DocDB()
        self.old = _config("Old", old=True)
        self.boss = _config("Boss")
        self.workers = [_config("reader", self.boss["_id"]), _config("writer", self.boss["_id"])]
        self.other = _config("Other")
        configs = [self.old, self.boss, *self.workers, self.other]
        self.source.collections["Gems"] = configs
        self.source.collections["GemLog"] = [e for c in configs for e in _log(c["_id"], 3)]

    def stored(self, db: _DocDB, collection: str, owners: Iterable[ObjectId]) -> list[bytes]:
        key = "_id" if collection == "Gems" else "gem_id"
        wanted = set(owners)
        return sorted(
            bson.encode(d) for d in db.collections.get(collection, []) if d[key] in wanted
        )

    @property
    def exported_ids(self) -> list[ObjectId]:
        return [self.old["_id"], self.boss["_id"], *(w["_id"] for w in self.workers)]


async def _export(world: _World, ids: Sequence[str]) -> dict[str, Any]:
    # Through the file's text, as the script writes it and reads it back.
    return loads(dumps(await export_gems(_db(world.source), ids, database="source")))


async def test_a_round_trip_gives_identical_documents() -> None:
    world = _World()
    data = await _export(world, [str(world.old["_id"]), str(world.boss["_id"])])
    target = _DocDB()

    lines = await import_gems(_db(target), data, dry_run=False)

    assert len(lines) == 2
    for collection in ("Gems", "GemLog"):
        assert world.stored(target, collection, world.exported_ids) == world.stored(
            world.source, collection, world.exported_ids
        )
    assert len(target.collections["Gems"]) == 4
    assert len(target.collections["GemLog"]) == 12
    assert data["format"] == FORMAT
    assert data["database"] == "source"
    assert data["counts"] == {"gems": 2, "workers": 2, "log_entries": 12}


async def test_a_gem_brings_its_workers_and_their_logs() -> None:
    world = _World()
    data = await _export(world, [str(world.boss["_id"])])

    [gem] = data["gems"]
    assert gem["config"]["_id"] == world.boss["_id"]
    assert [w["config"]["name"] for w in gem["workers"]] == ["reader", "writer"]
    assert all(len(w["log"]) == 3 for w in gem["workers"])


async def test_no_ids_exports_every_gem_with_its_workers() -> None:
    world = _World()
    data = await _export(world, [])

    assert [g["config"]["name"] for g in data["gems"]] == ["Old", "Boss", "Other"]
    assert data["counts"] == {"gems": 3, "workers": 2, "log_entries": 15}


async def test_a_deleted_gem_is_exported_with_its_workers_and_imported_as_deleted() -> None:
    # A deleted gem is kept in the database, with `deleted_at`, and so are its workers:
    # a backup keeps them, and they come in as they were, deleted.
    world = _World()
    gone = {**_config("Gone"), "deleted_at": _AT}
    worker = {**_config("helper", gone["_id"]), "deleted_at": _AT}
    world.source.collections["Gems"] += [gone, worker]
    world.source.collections["GemLog"] += _log(gone["_id"], 2) + _log(worker["_id"], 1)
    target = _DocDB()

    data = await _export(world, [])
    [exported] = [g for g in data["gems"] if g["config"]["_id"] == gone["_id"]]
    await import_gems(_db(target), data, dry_run=False)

    assert exported["config"]["deleted_at"] == _AT
    assert [w["config"]["deleted_at"] for w in exported["workers"]] == [_AT]
    assert world.stored(target, "Gems", [gone["_id"], worker["_id"]]) == world.stored(
        world.source, "Gems", [gone["_id"], worker["_id"]]
    )
    assert len(world.stored(target, "GemLog", [gone["_id"], worker["_id"]])) == 3
    # It is still in the database it was deleted from: it cannot be imported back there.
    with pytest.raises(Refused) as refused:
        await import_gems(
            _db(world.source), await _export(world, [str(gone["_id"])]), dry_run=False
        )
    assert f"The gem {gone['_id']} is in the database already" in refused.value.problems


async def test_a_worker_a_missing_id_and_a_bad_id_are_refused() -> None:
    world = _World()
    missing = ObjectId()

    with pytest.raises(Refused) as refused:
        await export_gems(
            _db(world.source),
            [str(world.workers[0]["_id"]), str(missing), "not-an-id"],
            database="source",
        )

    assert refused.value.problems == [
        "not-an-id is not a gem's id",
        f"{world.workers[0]['_id']} is a worker of gem {world.boss['_id']}: export its gem, "
        "which brings its workers",
        f"There is no gem with the id {missing}",
    ]


async def test_an_id_in_the_database_already_refuses_the_whole_import() -> None:
    world = _World()
    data = await _export(world, [str(world.old["_id"]), str(world.boss["_id"])])
    target = _DocDB()
    target.collections["Gems"] = [dict(world.workers[1])]
    target.collections["GemLog"] = [dict(e) for e in _log(world.old["_id"], 1)]
    before = {name: list(documents) for name, documents in target.collections.items()}

    with pytest.raises(Refused) as refused:
        await import_gems(_db(target), data, dry_run=False)

    assert refused.value.problems == [
        f"The worker {world.workers[1]['_id']} is in the database already",
        f"{world.old['_id']} has 1 log entries in the database already",
    ]
    assert target.collections == before


async def test_a_gem_that_would_take_a_name_another_gem_has_refuses_the_import() -> None:
    # No two gems have one name, whatever its case. A deleted gem's name is free, and a
    # worker's is only its boss's business.
    world = _World()
    gone = {**_config("Gone"), "deleted_at": _AT}
    world.source.collections["Gems"] += [gone, {**_config("Twin"), "deleted_at": _AT}]
    world.source.collections["Gems"] += [_config("twin"), _config("TWIN")]
    data = await _export(world, [])
    target = _DocDB()
    target.collections["Gems"] = [
        _config("boss"),
        {**_config("Other"), "deleted_at": _AT},
        _config("Gone"),
        _config("reader", ObjectId()),
    ]

    with pytest.raises(Refused) as refused:
        await import_gems(_db(target), data, dry_run=False)

    assert refused.value.problems == [
        "There is a gem called boss in the database already",
        "The file has more than one gem called twin",
    ]
    assert len(target.collections["Gems"]) == 4


async def test_a_dry_run_writes_nothing() -> None:
    world = _World()
    data = await _export(world, [])
    target = _DocDB()

    lines = await import_gems(_db(target), data, dry_run=True)

    assert lines[1] == f"{world.boss['_id']} 'Boss': 2 workers, 9 log entries"
    assert all(documents == [] for documents in target.collections.values())


@pytest.mark.parametrize("breaks_after", [7, 16])  # in the logs; in the configs
async def test_a_write_that_fails_part_way_is_taken_out_again(breaks_after: int) -> None:
    world = _World()
    data = await _export(world, [])
    target = _DocDB()
    target.breaks_after = breaks_after

    with pytest.raises(ConnectionError):
        await import_gems(_db(target), data, dry_run=False)

    assert all(documents == [] for documents in target.collections.values())


async def test_an_import_interrupted_part_way_is_taken_out_again_and_can_be_run_again() -> None:
    # Ctrl-C cancels the script's task: a CancelledError, which is not an Exception.
    world = _World()
    data = await _export(world, [])
    target = _DocDB()
    target.breaks_after = 7
    target.breaks_with = asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await import_gems(_db(target), data, dry_run=False)

    assert all(documents == [] for documents in target.collections.values())
    assert len(await import_gems(_db(target), data, dry_run=False)) == 3
    assert len(target.collections["Gems"]) == 5


async def test_an_import_that_cannot_be_taken_out_says_what_is_left() -> None:
    world = _World()
    data = await _export(world, [str(world.boss["_id"])])
    target = _DocDB()
    target.breaks_after = 7
    target.deletes_break = True

    with pytest.raises(NotTakenOut) as left:
        await import_gems(_db(target), data, dry_run=False)

    # Every gem and worker of the file: its config, and its log entries, may be there.
    assert left.value.owners == [world.boss["_id"], *(w["_id"] for w in world.workers)]
    assert str(world.boss["_id"]) in str(left.value)
    assert isinstance(left.value.__cause__, ConnectionError)


async def test_a_file_that_is_not_an_export_is_refused() -> None:
    with pytest.raises(Refused):
        await import_gems(_db(_DocDB()), {"format": "something else"}, dry_run=False)
