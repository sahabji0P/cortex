"""Stress probes of unique gem names, through the routes, the entity and the import.
Only what the task states is assumed."""

import asyncio
from collections.abc import AsyncGenerator, MutableMapping
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from bson import ObjectId

from app.core.errors import ConflictError
from app.entities.gem_ent import GemEntityClass
from app.main import app
from app.routers.gems.service import GemsServiceV1Class, get_gems_service_v1
from scripts.gems import Refused, import_gems
from tests.test_gems import _DocDBFake, _gems, _put
from tests.test_gems_transfer import _AT, _config, _db, _DocDB, _export, _World


class _SlowDocDB(_DocDBFake):
    """Every read and write lets the other tasks run first, so a check and a save that
    are not held together can be raced."""

    async def get(self, *args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0)
        return await super().get(*args, **kwargs)

    async def get_many(self, *args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0)
        return await super().get_many(*args, **kwargs)

    async def count(self, *args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0)
        return await super().count(*args, **kwargs)

    async def insert(self, data: Any) -> Any:
        await asyncio.sleep(0)
        return await super().insert(data)

    async def update(self, *args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0)
        return await super().update(*args, **kwargs)


@pytest.fixture
async def routes() -> AsyncGenerator[tuple[httpx.AsyncClient, GemEntityClass]]:
    gems, _ = _gems()
    service = GemsServiceV1Class(gems)
    app.dependency_overrides[get_gems_service_v1] = lambda: service
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, gems
    app.dependency_overrides.clear()


def _conflict(name: str) -> dict[str, str]:
    return {"code": "conflict", "message": f"There is a gem called {name} already"}


async def test_post_with_a_name_another_gem_has_is_409_with_that_gems_stored_name(
    routes: tuple[httpx.AsyncClient, GemEntityClass],
) -> None:
    client, _ = routes
    assert (await client.post("/v1/gems", json={"name": "Alpha"})).status_code == 201

    for variant in ("alpha", " ALPHA ", "ALPHA", "aLpHa", "\talpha\n"):
        response = await client.post("/v1/gems", json={"name": variant})
        assert response.status_code == 409, variant
        assert response.json() == _conflict("Alpha")
    assert len((await client.get("/v1/gems")).json()) == 1


async def test_patch_rename_onto_another_gems_name_is_409_and_changes_nothing(
    routes: tuple[httpx.AsyncClient, GemEntityClass],
) -> None:
    client, _ = routes
    alpha = (await client.post("/v1/gems", json={"name": "Alpha"})).json()
    beta = (await client.post("/v1/gems", json={"name": "Beta"})).json()

    response = await client.patch(f"/v1/gems/{beta['id']}", json={"name": "  aLPHA"})
    assert response.status_code == 409
    assert response.json() == _conflict("Alpha")
    assert (await client.get(f"/v1/gems/{beta['id']}")).json()["name"] == "Beta"
    assert (await client.get(f"/v1/gems/{alpha['id']}")).json()["name"] == "Alpha"


async def test_patch_may_keep_or_recase_its_own_name_and_a_case_change_is_stored(
    routes: tuple[httpx.AsyncClient, GemEntityClass],
) -> None:
    client, _ = routes
    alpha = (await client.post("/v1/gems", json={"name": "Alpha"})).json()
    await client.post("/v1/gems", json={"name": "Beta"})

    for name in ("Alpha", "ALPHA", " alpha ", "Alpha"):
        response = await client.patch(f"/v1/gems/{alpha['id']}", json={"name": name})
        assert response.status_code == 200, name
        assert response.json()["name"] == name.strip()
    response = await client.patch(f"/v1/gems/{alpha['id']}", json={"description": "x"})
    assert response.status_code == 200


async def test_a_deleted_gems_name_is_free_through_the_routes_and_in_any_case(
    routes: tuple[httpx.AsyncClient, GemEntityClass],
) -> None:
    client, gems = routes
    gone = (await client.post("/v1/gems", json={"name": "Alpha"})).json()
    other = (await client.post("/v1/gems", json={"name": "Beta"})).json()
    await gems.delete(gone["id"])

    assert (await client.post("/v1/gems", json={"name": "ALPHA"})).status_code == 201
    # ... and now that one holds it.
    assert (await client.post("/v1/gems", json={"name": "alpha"})).status_code == 409
    # A rename onto a deleted gem's name is fine too.
    assert (await client.patch(f"/v1/gems/{other['id']}", json={"name": "Gone"})).status_code == 200
    await gems.delete(other["id"])
    assert (await client.post("/v1/gems", json={"name": "gone"})).status_code == 201


async def test_a_workers_name_is_not_a_gems_name_in_either_direction() -> None:
    gems, _ = _gems()
    boss = await gems.create(name="Boss")
    worker = await gems.create_worker(boss, "Reader")

    # A gem may take a worker's name, and a gem's name may be a worker's.
    reader = await gems.create(name="  READER ")
    assert reader.name == "READER"
    await gems.create_worker(boss, "Boss")
    # Renaming a gem onto a worker's name is fine; the worker keeps its own.
    await gems.create_worker(boss, "Scribe")
    other = await gems.create(name="Other")
    assert (await gems.update(str(other.id), {"name": "SCRIBE"})).name == "SCRIBE"
    assert (await gems.get(str(worker.id))).name == "Reader"
    # Workers stay unique among one gem's workers.
    with pytest.raises(ConflictError, match="worker called"):
        await gems.create_worker(boss, "reader")


async def test_the_conflict_message_is_the_stored_name_not_the_asked_one() -> None:
    gems, docdb = _gems()
    await gems.create(name="  Stored Name ")
    with pytest.raises(ConflictError) as raised:
        await gems.create(name="STORED NAME")
    assert raised.value.status_code == 409
    assert raised.value.message == "There is a gem called Stored Name already"
    assert raised.value.code == "conflict"
    assert len(docdb.documents) == 1


async def test_a_refused_rename_and_a_refused_create_write_nothing() -> None:
    gems, docdb = _gems()
    first = await gems.create(name="One")
    second = await gems.create(name="Two")
    before = {key: dict(value) for key, value in docdb.documents.items()}

    with pytest.raises(ConflictError):
        await gems.update(str(second.id), {"name": "one", "description": "changed"})
    with pytest.raises(ConflictError):
        await gems.create(name="ONE")

    assert docdb.documents == before
    assert (await gems.get(str(first.id))).name == "One"


async def test_two_creates_at_the_same_moment_give_one_gem() -> None:
    docdb = _SlowDocDB()
    gems = GemEntityClass(docdb)  # type: ignore[arg-type]

    results = await asyncio.gather(
        gems.create(name="Alpha"), gems.create(name=" ALPHA"), return_exceptions=True
    )

    assert sorted(type(r).__name__ for r in results) == ["ConflictError", "GemConfig"]
    assert len(docdb.documents) == 1


async def test_many_creates_and_renames_at_the_same_moment_leave_one_holder() -> None:
    docdb = _SlowDocDB()
    gems = GemEntityClass(docdb)  # type: ignore[arg-type]
    others = [await gems.create(name=f"Other {n}") for n in range(3)]

    results = await asyncio.gather(
        gems.create(name="Taken"),
        gems.create(name="TAKEN"),
        gems.update(str(others[0].id), {"name": "taken"}),
        gems.update(str(others[1].id), {"name": " Taken "}),
        gems.update(str(others[2].id), {"name": "tAKEN"}),
        return_exceptions=True,
    )

    assert sum(not isinstance(r, Exception) for r in results) == 1
    assert all(isinstance(r, ConflictError) for r in results if isinstance(r, Exception))
    named = [d["name"].strip().casefold() for d in docdb.documents.values()]
    assert named.count("taken") == 1


async def test_two_renames_to_each_others_names_at_the_same_moment_are_not_both_lost() -> None:
    docdb = _SlowDocDB()
    gems = GemEntityClass(docdb)  # type: ignore[arg-type]
    one = await gems.create(name="One")
    two = await gems.create(name="Two")

    results = await asyncio.gather(
        gems.update(str(one.id), {"name": "Same"}),
        gems.update(str(two.id), {"name": "SAME"}),
        return_exceptions=True,
    )

    assert sorted(type(r).__name__ for r in results) == ["ConflictError", "GemConfig"]


async def test_old_twins_can_be_saved_but_nothing_else_may_take_their_name() -> None:
    gems, docdb = _gems()
    _put(docdb, name="Twin")
    twin = _put(docdb, name="Twin")
    other = await gems.create(name="Other")

    assert (await gems.update(str(twin["_id"]), {"name": "Twin", "speaks_first": True})).name
    assert (await gems.update(str(twin["_id"]), {"name": "TWIN"})).name == "TWIN"
    with pytest.raises(ConflictError, match="There is a gem called T[Ww][Ii][Nn] already"):
        await gems.update(str(other.id), {"name": "twin"})
    with pytest.raises(ConflictError):
        await gems.create(name="twin")


# ---- the import


async def test_a_dry_run_refuses_a_taken_name_too() -> None:
    world = _World()
    data = await _export(world, [str(world.boss["_id"])])
    target = _DocDB()
    target.collections["Gems"] = [_config("  BOSS".strip())]

    with pytest.raises(Refused) as refused:
        await import_gems(_db(target), data, dry_run=True)

    assert refused.value.problems == ["There is a gem called BOSS in the database already"]
    assert len(target.collections["Gems"]) == 1


async def test_a_worker_in_the_file_may_have_the_name_of_a_gem_in_the_database() -> None:
    world = _World()
    data = await _export(world, [str(world.boss["_id"])])
    target = _DocDB()
    target.collections["Gems"] = [_config("READER"), _config("Writer")]

    lines = await import_gems(_db(target), data, dry_run=False)

    assert len(lines) == 1
    assert len(target.collections["Gems"]) == 5


async def test_a_deleted_gem_in_the_file_takes_no_name_and_gives_none() -> None:
    world = _World()
    world.source.collections["Gems"] += [
        {**_config("boss"), "deleted_at": _AT},
        {**_config("OTHER"), "deleted_at": _AT},
    ]
    data = await _export(world, [])
    target = _DocDB()
    target.collections["Gems"] = [_config("other")]
    # The file's live "Other" would take the database's "other": refused.
    with pytest.raises(Refused) as refused:
        await import_gems(_db(target), data, dry_run=False)
    assert refused.value.problems == ["There is a gem called other in the database already"]

    # With the live one gone from the database, the file's deleted twins make no trouble.
    target.collections["Gems"] = [{**_config("other"), "deleted_at": _AT}]
    await import_gems(_db(target), data, dry_run=False)
    assert len(target.collections["Gems"]) == 1 + 7


async def test_the_file_naming_one_gem_twice_says_the_first_spelling_once_per_name() -> None:
    world = _World()
    world.source.collections["Gems"] += [_config("ALPHA"), _config("alpha"), _config(" Alpha")]
    data = await _export(world, [])
    target = _DocDB()

    with pytest.raises(Refused) as refused:
        await import_gems(_db(target), data, dry_run=False)

    assert refused.value.problems == ["The file has more than one gem called ALPHA"]
    assert target.collections == {} or all(not v for v in target.collections.values())


async def test_an_id_already_in_the_database_is_still_refused_whatever_its_name() -> None:
    world = _World()
    data = await _export(world, [str(world.boss["_id"])])
    target = _DocDB()
    target.collections["Gems"] = [dict(world.boss)]
    before = list(target.collections["Gems"])

    with pytest.raises(Refused) as refused:
        await import_gems(_db(target), data, dry_run=False)

    assert any(
        str(world.boss["_id"]) in p and "in the database already" in p
        for p in refused.value.problems
    )
    assert target.collections["Gems"] == before
    assert not target.collections.get("GemLog")
