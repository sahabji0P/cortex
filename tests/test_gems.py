import asyncio
from collections.abc import Callable, Iterable, MutableMapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, cast

import pytest
from bson import ObjectId
from fastapi.routing import APIRoute
from pydantic import BaseModel, ValidationError

from app.core.errors import ConflictError, NotFoundError
from app.entities.gem_ent import (
    DEFAULT_GEM_INSTRUCTIONS,
    GEM_CONFIG_VERSION,
    WORKER_INSTRUCTIONS,
    GemConfig,
    GemEntityClass,
    GemVersionError,
    upgrade_gem_document,
)
from app.entities.tools import GEM_TOOL_NAMES, web_search_tool
from app.routers.gems.controller import router
from app.routers.gems.models import GemsModels
from app.routers.gems.service import GemsServiceV1Class

if TYPE_CHECKING:
    from app.adapters.docdb_adp import DocDBAdapterClass
    from app.adapters.parallel_adp import ParallelAdapterClass


class _DocDBFake:
    """Keeps documents as plain dicts and reads them back through `model_validate`.

    That is what the real adapter does, so a read here goes through the same
    versioning a read from Mongo does. Filters are matched as Mongo matches them: a
    field that is not there is None, and `$ne` is the one operator.
    """

    def __init__(self) -> None:
        self.documents: dict[ObjectId, dict[str, Any]] = {}

    @staticmethod
    def _matches(document: dict[str, Any], filters: MutableMapping[str, Any]) -> bool:
        for key, wanted in filters.items():
            found = document.get("_id" if key == "id" else key)
            if isinstance(wanted, dict):
                assert set(wanted) == {"$ne"}, wanted
                if found == wanted["$ne"]:
                    return False
            elif found != wanted:
                return False
        return True

    def _found(self, filters: MutableMapping[str, Any]) -> list[dict[str, Any]]:
        return [d for d in self.documents.values() if self._matches(d, filters)]

    async def get[T: BaseModel](
        self, collection: type[T], *, filters: MutableMapping[str, Any]
    ) -> T | None:
        found = self._found(filters)
        return collection.model_validate(found[0]) if found else None

    async def get_many[T: BaseModel](
        self,
        collection: type[T],
        *,
        filters: MutableMapping[str, Any],
        sort: Iterable[tuple[str, Literal[-1, 1]]] | None = None,
        unreadable: Callable[[Any, ValidationError], None] | None = None,
    ) -> list[T]:
        documents = self._found(filters)
        for field, direction in reversed(list(sort or [])):
            documents.sort(key=lambda document: document[field], reverse=direction == -1)
        return _read(collection, documents, unreadable)

    async def count(
        self, _collection: type[BaseModel], *, filters: MutableMapping[str, Any]
    ) -> int:
        return len(self._found(filters))

    async def insert[T: BaseModel](self, data: T) -> T:
        document = data.model_dump(by_alias=True)
        self.documents[document["_id"]] = document
        return data

    async def update(
        self,
        _collection: type[BaseModel],
        filters: MutableMapping[str, Any],
        update_data: MutableMapping[str, Any],
    ) -> int:
        found = self._found(filters)
        if not found:
            return 0
        found[0].update(update_data)
        return 1

    async def delete(self, _collection: type[BaseModel], filters: MutableMapping[str, Any]) -> int:
        found = self._found(filters)
        if not found:
            return 0
        del self.documents[found[0]["_id"]]
        return 1

    async def delete_many(
        self, _collection: type[BaseModel], _filters: MutableMapping[str, Any]
    ) -> int:
        # Only a gem's watches are deleted this way, and this fake keeps none.
        return 0


def _read[T: BaseModel](
    collection: type[T],
    documents: Iterable[dict[str, Any]],
    unreadable: Callable[[Any, ValidationError], None] | None,
) -> list[T]:
    """Documents read by their model, as the real adapter reads them."""
    read: list[T] = []
    for document in documents:
        try:
            read.append(collection.model_validate(document))
        except ValidationError as err:
            if unreadable is None:
                raise
            unreadable(document.get("_id"), err)
    return read


def _gems() -> tuple[GemEntityClass, _DocDBFake]:
    docdb = _DocDBFake()
    return GemEntityClass(cast("DocDBAdapterClass", docdb)), docdb


def _stored(**fields: Any) -> dict[str, Any]:
    """A config as it would sit in the database, in the current version unless told."""
    now = datetime(2026, 11, 17, tzinfo=UTC)
    return {
        "_id": ObjectId(),
        "version": GEM_CONFIG_VERSION,
        "name": "Gem Two",
        "instructions": "",
        "model": None,
        "speaks_first": False,
        "tools": ["web_search"],
        "created_at": now,
        "updated_at": now,
        **fields,
    }


def _put(docdb: _DocDBFake, **fields: Any) -> dict[str, Any]:
    """A config `_stored` makes, put in the database as if saved before."""
    document = _stored(**fields)
    docdb.documents[document["_id"]] = document
    return document


async def test_a_gem_is_stored_and_read_back_as_it_was_made() -> None:
    gems, docdb = _gems()

    made = await gems.create(
        name="  Gem Two  ",
        instructions="A patient tutor.",
        model="Sonnet 5.5",
        speaks_first=True,
        tools=[],
    )
    read = await gems.get(str(made.id))

    assert read == made
    assert read.name == "Gem Two"
    assert read.model == "Sonnet 5.5"
    assert read.speaks_first is True
    assert read.tools == []
    assert docdb.documents[made.id]["version"] == GEM_CONFIG_VERSION


async def test_a_new_gem_has_the_defaults() -> None:
    gems, _ = _gems()

    gem = await gems.create(name="Gem Two")

    assert gem.version == GEM_CONFIG_VERSION
    assert gem.instructions == DEFAULT_GEM_INSTRUCTIONS
    assert gem.model is None
    assert gem.speaks_first is False
    assert gem.tools == ["web_search"]
    assert gem.created_at == gem.updated_at


@pytest.mark.parametrize(
    ("fields", "match"),
    [
        pytest.param({"name": ""}, None, id="empty name"),
        pytest.param({"name": "   "}, None, id="blank name"),
        pytest.param({"name": "x" * 101}, None, id="name too long"),
        pytest.param({"tools": ["web_search", " web_search"]}, "more than once", id="tool twice"),
        pytest.param({"description": "x" * 201}, None, id="description too long"),
        pytest.param({"image": ""}, None, id="empty image"),
        pytest.param({"image": "x" * 501}, None, id="image too long"),
        pytest.param({"voice": ""}, None, id="empty voice"),
        pytest.param({"speech_speed": 0.4}, None, id="speech too slow"),
        pytest.param({"speech_speed": 2.1}, None, id="speech too fast"),
    ],
)
async def test_a_gem_that_breaks_a_rule_is_not_stored(
    fields: dict[str, Any], match: str | None
) -> None:
    gems, docdb = _gems()
    sent: dict[str, Any] = {"name": "Gem Two", **fields}

    with pytest.raises(ValidationError, match=match):
        await gems.create(**sent)
    assert docdb.documents == {}


async def test_a_gem_can_only_be_given_a_tool_there_is() -> None:
    gems, docdb = _gems()

    with pytest.raises(ValidationError, match="cannot be given these tools: weather"):
        await gems.create(name="Gem Two", tools=["web_search", "weather"])
    assert docdb.documents == {}

    made = await gems.create(name="Gem Two", tools=[" web_search "])
    assert made.tools == ["web_search"]
    with pytest.raises(ValidationError, match="cannot be given these tools: weather"):
        await gems.update(str(made.id), {"tools": ["weather"]})
    assert (await gems.get(str(made.id))).tools == ["web_search"]


def test_every_tool_a_gem_can_be_given_is_a_tool_there_is() -> None:
    search = web_search_tool(cast("ParallelAdapterClass", object()))

    assert (search.name,) == GEM_TOOL_NAMES


async def test_a_time_the_database_hands_back_without_a_zone_is_read_as_utc() -> None:
    # The database keeps no zone. A client sent a time without one cannot read it.
    gems, docdb = _gems()
    document = _put(
        docdb, created_at=datetime(2026, 11, 17, 8, 0), updated_at=datetime(2026, 11, 17, 9, 30)
    )

    read = await gems.get(str(document["_id"]))
    (listed,) = await gems.list_all()

    assert read.created_at == listed.created_at == datetime(2026, 11, 17, 8, 0, tzinfo=UTC)
    assert read.updated_at == datetime(2026, 11, 17, 9, 30, tzinfo=UTC)
    assert '"created_at":"2026-11-17T08:00:00Z"' in read.model_dump_json()


async def test_a_stored_gem_with_a_tool_that_has_gone_still_loads_and_can_be_changed() -> None:
    # The tool is only left out when a call opens. The config keeps what it was given.
    gems, docdb = _gems()
    document = _put(docdb, tools=["web_search", "weather"])

    read = await gems.get(str(document["_id"]))
    changed = await gems.update(str(document["_id"]), {"name": "Gem Three"})

    assert read.tools == ["web_search", "weather"]
    assert changed.name == "Gem Three"
    assert changed.tools == ["web_search", "weather"]


async def test_a_gem_cannot_be_given_a_model_that_does_not_exist() -> None:
    gems, docdb = _gems()

    with pytest.raises(ValidationError):
        await gems.create(name="Gem Two", model=cast("Any", "GPT-2"))
    assert docdb.documents == {}

    made = await gems.create(name="Gem Two", model="Opus 5.5")
    with pytest.raises(ValidationError):
        await gems.update(str(made.id), {"model": "GPT-2"})
    assert (await gems.get(str(made.id))).model == "Opus 5.5"


async def test_a_stored_gem_whose_model_has_gone_is_answered_by_the_default() -> None:
    # One gem saved before a model was dropped must not stop every gem being listed.
    gems, docdb = _gems()
    document = _put(docdb, model="GPT-2")

    read = await gems.get(str(document["_id"]))
    listed = await gems.list_all()

    assert read.model is None
    assert [gem.model for gem in listed] == [None]


async def test_a_stored_gem_whose_thinking_level_has_gone_asks_for_none() -> None:
    # The same for a level a newer backend wrote and this code does not know.
    gems, docdb = _gems()
    document = _put(docdb, thinking="ultra")

    read = await gems.get(str(document["_id"]))

    assert read.thinking is None


async def test_an_update_changes_only_the_fields_given() -> None:
    gems, docdb = _gems()
    made = await gems.create(name="Gem Two", instructions="A patient tutor.", model="Opus 5.5")

    changed = await gems.update(str(made.id), {"name": " Gem Three ", "model": None})

    assert changed.name == "Gem Three"
    assert changed.model is None
    assert changed.instructions == "A patient tutor."
    assert changed.tools == ["web_search"]
    assert changed.created_at == made.created_at
    assert changed.updated_at > made.updated_at
    assert await gems.get(str(made.id)) == changed
    assert docdb.documents[made.id]["name"] == "Gem Three"


async def test_an_update_is_checked_like_a_new_gem() -> None:
    gems, _ = _gems()
    made = await gems.create(name="Gem Two")

    with pytest.raises(ValidationError):
        await gems.update(str(made.id), {"name": "  "})
    with pytest.raises(ValidationError):
        await gems.update(str(made.id), {"name": None})
    with pytest.raises(ValueError, match="cannot be changed"):
        await gems.update(str(made.id), {"created_at": datetime.now(UTC)})
    assert (await gems.get(str(made.id))).name == "Gem Two"


async def test_gems_are_listed_in_the_order_they_were_made_whatever_was_changed_since() -> None:
    gems, docdb = _gems()
    for name, made, changed in (("Second", 2, 9), ("Third", 3, 3), ("First", 1, 5)):
        _put(
            docdb,
            name=name,
            created_at=datetime(2026, 11, made, tzinfo=UTC),
            updated_at=datetime(2026, 11, changed, tzinfo=UTC),
        )

    assert [gem.name for gem in await gems.list_all()] == ["First", "Second", "Third"]


async def test_a_deleted_gem_is_gone() -> None:
    gems, _ = _gems()
    made = await gems.create(name="Gem Two")

    await gems.delete(str(made.id))

    with pytest.raises(NotFoundError):
        await gems.get(str(made.id))
    with pytest.raises(NotFoundError):
        await gems.delete(str(made.id))
    with pytest.raises(NotFoundError):
        await gems.update(str(made.id), {"name": "Gem Three"})
    assert not await gems.exists(str(made.id))
    assert not await gems.is_gem(str(made.id))


async def test_a_deleted_gem_is_kept_as_it_was_with_when_it_was_deleted() -> None:
    gems, docdb = _gems()
    made = await gems.create(name="Gem Two", instructions="A patient tutor.")

    await gems.delete(str(made.id))

    kept = await gems.get(str(made.id), or_deleted=True)
    assert kept.deleted_at is not None
    assert kept.model_dump(exclude={"deleted_at"}) == made.model_dump(exclude={"deleted_at"})
    assert await gems.exists(str(made.id), or_deleted=True)
    assert docdb.documents[made.id]["deleted_at"] is not None


async def test_deleted_gems_are_listed_apart_the_latest_deleted_first() -> None:
    gems, docdb = _gems()
    one, two, three = [await gems.create(name=name) for name in ("One", "Two", "Three")]
    await gems.create_worker(three, "reader")

    await gems.delete(str(one.id))
    await gems.delete(str(three.id))
    await gems.delete(str(two.id))
    # Deleted at three moments, whatever the clock's resolution.
    for gem, day in ((one, 1), (three, 2), (two, 3)):
        docdb.documents[gem.id]["deleted_at"] = datetime(2026, 12, day, tzinfo=UTC)

    assert await gems.list_all() == []
    # A worker deleted with its gem is not listed: only gems are.
    assert [gem.name for gem in await gems.list_deleted()] == ["Two", "Three", "One"]


async def test_a_deleted_gem_whose_config_cannot_be_read_is_left_out_of_the_list(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A config this code cannot read can be deleted (a delete writes only `deleted_at`),
    # so the list of the deleted ones must not fail on it for ever after.
    gems, docdb = _gems()
    kept = await gems.create(name="Gem Two")
    newer = _put(docdb, version=GEM_CONFIG_VERSION + 1, looks="blue")
    await gems.delete(str(newer["_id"]))
    await gems.delete(str(kept.id))

    assert [gem.id for gem in await gems.list_deleted()] == [kept.id]
    assert f"deleted gem {newer['_id']}" in caplog.text


async def test_a_deleted_gems_name_is_free_again() -> None:
    gems, _ = _gems()
    old = await gems.create(name="Gem Two")
    reader = await gems.create_worker(await gems.create(name="Gem Three"), "reader")
    boss = await gems.get(str(reader.boss))

    await gems.delete(str(old.id))
    await gems.delete(str(reader.id))
    new = await gems.create(name="Gem Two")
    # A worker's name is free among its boss's workers too: a new one may take it.
    again = await gems.create_worker(boss, "Reader")

    assert [gem.id for gem in await gems.list_all()] == [boss.id, new.id]
    assert await gems.worker_named(str(boss.id), "reader") == again
    assert [worker.id for worker in await gems.workers_of(str(boss.id))] == [again.id]
    workers = await gems.workers_of(str(boss.id), or_deleted=True)
    assert {worker.id for worker in workers} == {again.id, reader.id}


async def test_no_two_gems_have_one_name_whatever_its_case() -> None:
    gems, docdb = _gems()
    first = await gems.create(name="Gem Two")
    other = await gems.create(name="Gem Three")

    with pytest.raises(ConflictError, match="a gem called Gem Two already"):
        await gems.create(name="  gem two ")
    with pytest.raises(ConflictError, match="a gem called Gem Two already"):
        await gems.update(str(other.id), {"name": "GEM TWO"})
    # A gem keeps its own name, in another case too, and a save that keeps it is fine.
    assert (await gems.update(str(first.id), {"name": "gem two"})).name == "gem two"
    assert (await gems.update(str(other.id), {"name": "Gem Three", "description": "x"})).name
    # A worker's name is not a gem's, so a gem may take it.
    await gems.create_worker(first, "Reader")
    await gems.create(name="reader")
    # Two gems stored with one name before this rule can still be saved, but not renamed
    # onto each other.
    _put(docdb, name="Twin")
    twin = _put(docdb, name="Twin")
    assert (await gems.update(str(twin["_id"]), {"name": "Twin", "description": "y"})).name
    assert len(await gems.list_all()) == 5


@pytest.mark.parametrize("gem_id", [str(ObjectId()), "not-an-id", ""])
async def test_a_missing_or_malformed_id_is_not_found(gem_id: str) -> None:
    gems, _ = _gems()

    with pytest.raises(NotFoundError):
        await gems.get(gem_id)
    with pytest.raises(NotFoundError):
        await gems.update(gem_id, {"name": "Gem Three"})
    with pytest.raises(NotFoundError):
        await gems.delete(gem_id)


def test_a_config_in_the_current_version_is_read_as_it_is() -> None:
    document = _stored(version=GEM_CONFIG_VERSION)

    assert upgrade_gem_document(document) == document


def test_a_config_from_a_newer_version_is_refused() -> None:
    document = _stored(version=GEM_CONFIG_VERSION + 1, looks="blue")

    with pytest.raises(GemVersionError, match="newer"):
        upgrade_gem_document(document)
    with pytest.raises(ValidationError, match="newer"):
        GemConfig.model_validate(document)


@pytest.mark.parametrize("version", [0, -1, "1", True, None])
def test_a_config_whose_version_is_not_a_version_is_refused(version: object) -> None:
    with pytest.raises(GemVersionError):
        upgrade_gem_document(_stored(version=version))


def test_a_config_without_a_version_is_read_as_version_1_and_brought_up_to_date() -> None:
    # Version 1 is the first shape, so a config with no version cannot be older.
    # Reading it as version 1 lets a config written by hand leave the field out.
    document = _stored()
    del document["version"]

    assert upgrade_gem_document(document)["version"] == GEM_CONFIG_VERSION
    assert GemConfig.model_validate(document).version == GEM_CONFIG_VERSION


def test_a_version_1_config_gains_what_version_2_added_with_nothing_chosen() -> None:
    document = _stored(version=1, name="Gem Two", instructions="A patient tutor.")

    gem = GemConfig.model_validate(document)

    assert gem.version == GEM_CONFIG_VERSION
    assert (gem.description, gem.image, gem.voice, gem.speech_speed) == ("", None, None, 1.0)
    # What it already held is as it was, with what version 3 added after its instructions.
    assert (gem.name, gem.instructions, gem.tools) == (
        "Gem Two",
        f"A patient tutor.\n\n{DEFAULT_GEM_INSTRUCTIONS}",
        ["web_search"],
    )


async def test_a_version_1_config_is_stored_in_the_new_shape_once_it_is_changed() -> None:
    gems, docdb = _gems()
    document = _put(docdb, version=1)

    await gems.update(str(document["_id"]), {"description": "Keeps the accounts."})

    stored = docdb.documents[document["_id"]]
    assert stored["version"] == GEM_CONFIG_VERSION
    assert stored["description"] == "Keeps the accounts."
    assert (stored["image"], stored["voice"], stored["speech_speed"]) == (None, None, 1.0)


@pytest.mark.parametrize(
    ("own", "instructions"),
    [
        ("A patient tutor.", f"A patient tutor.\n\n{DEFAULT_GEM_INSTRUCTIONS}"),
        ("A patient tutor.\n\n", f"A patient tutor.\n\n{DEFAULT_GEM_INSTRUCTIONS}"),
        ("", DEFAULT_GEM_INSTRUCTIONS),
        ("  \n", DEFAULT_GEM_INSTRUCTIONS),
    ],
)
def test_a_version_2_config_has_the_default_instructions_after_its_own(
    own: str, instructions: str
) -> None:
    # Before version 3 the code added the rules for a call and for writing to every gem.
    gem = GemConfig.model_validate(_stored(version=2, instructions=own))

    assert gem.version == GEM_CONFIG_VERSION
    assert gem.instructions == instructions


def test_a_version_3_config_is_a_gem_and_no_worker() -> None:
    gem = GemConfig.model_validate(_stored(version=3, instructions="A patient tutor."))

    assert gem.version == GEM_CONFIG_VERSION
    assert gem.boss is None
    assert gem.instructions == "A patient tutor."


def test_a_version_4_config_is_of_a_gem_not_deleted() -> None:
    document = _stored(version=4, instructions="A patient tutor.")

    upgraded = upgrade_gem_document(document)
    gem = GemConfig.model_validate(document)

    assert upgraded == {**document, "version": 6, "deleted_at": None, "thinking": None}
    assert gem.version == GEM_CONFIG_VERSION
    assert gem.deleted_at is None
    assert gem.instructions == "A patient tutor."


def test_a_version_5_config_asks_for_no_thinking_level() -> None:
    # Before version 6, every request was made with the least thinking its model allows.
    document = _stored(version=5)

    upgraded = upgrade_gem_document(document)
    gem = GemConfig.model_validate(document)

    assert upgraded == {**document, "version": 6, "thinking": None}
    assert gem.version == GEM_CONFIG_VERSION
    assert gem.thinking is None


async def test_a_version_4_config_deleted_keeps_its_time_when_read() -> None:
    # A delete sets only `deleted_at`, so a config stored in an older shape keeps it.
    gems, docdb = _gems()
    document = _put(docdb, version=4)

    await gems.delete(str(document["_id"]))

    assert docdb.documents[document["_id"]]["version"] == 4
    gem = await gems.get(str(document["_id"]), or_deleted=True)
    assert gem.version == GEM_CONFIG_VERSION
    assert gem.deleted_at is not None


# ---- workers


async def test_a_worker_is_made_with_its_bosss_model_and_tools_and_the_worker_instructions() -> (
    None
):
    gems, docdb = _gems()
    boss = await gems.create(name="Gem Two", model="Opus 5.5", tools=["web_search"])

    worker = await gems.create_worker(boss, "  researcher ")

    assert worker.name == "researcher"
    assert worker.boss == str(boss.id)
    assert worker.instructions == WORKER_INSTRUCTIONS
    assert (worker.model, worker.tools) == ("Opus 5.5", ["web_search"])
    assert docdb.documents[worker.id]["boss"] == str(boss.id)
    assert await gems.get(str(worker.id)) == worker


async def test_a_worker_is_made_with_the_model_asked_for_and_none_that_is_not_offered() -> None:
    gems, _ = _gems()
    boss = await gems.create(name="Gem Two", model="Opus 5.5")

    worker = await gems.create_worker(boss, "reader", model="Haiku 5.5")

    assert worker.model == "Haiku 5.5"
    with pytest.raises(ValidationError):
        await gems.create_worker(boss, "writer", model=cast("Any", "Haiku 1"))
    assert [made.id for made in await gems.workers_of(str(boss.id))] == [worker.id]


async def test_the_gem_list_holds_gems_and_a_gems_workers_are_listed_newest_first() -> None:
    gems, docdb = _gems()
    boss = await gems.create(name="Gem Two")
    other = await gems.create(name="Gem Three")
    first = await gems.create_worker(boss, "reader")
    docdb.documents[first.id]["created_at"] = datetime(2026, 11, 1, tzinfo=UTC)
    second = await gems.create_worker(boss, "writer")
    await gems.create_worker(other, "reader")

    assert [gem.id for gem in await gems.list_all()] == [boss.id, other.id]
    assert [worker.id for worker in await gems.workers_of(str(boss.id))] == [second.id, first.id]
    assert await gems.workers_of(str(first.id)) == []
    assert await gems.workers_of("not-an-id") == []
    assert len(await gems.all_workers()) == 3


async def test_a_workers_name_is_its_own_among_its_bosss_workers_whatever_its_case() -> None:
    gems, _ = _gems()
    boss = await gems.create(name="Gem Two")
    other = await gems.create(name="Gem Three")
    reader = await gems.create_worker(boss, "Reader")

    with pytest.raises(ConflictError, match="has a worker called reader already"):
        await gems.create_worker(boss, "reader")
    # Another gem's worker may have the same name, and so may a gem.
    await gems.create_worker(other, "Reader")
    await gems.create(name="Reader")
    assert await gems.worker_named(str(boss.id), "READER") == reader
    assert await gems.worker_named(str(boss.id), "writer") is None


async def test_a_worker_has_no_workers_and_a_name_that_is_not_one_is_refused() -> None:
    gems, _ = _gems()
    boss = await gems.create(name="Gem Two")
    worker = await gems.create_worker(boss, "reader")

    with pytest.raises(ConflictError, match="no workers of its own"):
        await gems.create_worker(worker, "helper")
    with pytest.raises(ValidationError):
        await gems.create_worker(boss, "  ")
    with pytest.raises(ValidationError):
        await gems.create_worker(boss, "x" * 101)


async def test_a_workers_boss_cannot_be_changed_and_its_name_stays_its_own() -> None:
    gems, _ = _gems()
    boss = await gems.create(name="Gem Two")
    other = await gems.create(name="Gem Three")
    reader = await gems.create_worker(boss, "reader")
    await gems.create_worker(boss, "writer")
    told: list[tuple[str, str]] = []
    gems.when_worker_changed(lambda boss_id, worker_id: told.append((boss_id, worker_id)))

    with pytest.raises(ValueError, match="cannot be changed"):
        await gems.update(str(reader.id), {"boss": str(other.id)})
    with pytest.raises(ConflictError, match="called writer already"):
        await gems.update(str(reader.id), {"name": "Writer"})
    changed = await gems.update(str(reader.id), {"name": "Reader", "description": "Reads."})

    assert (changed.name, changed.boss) == ("Reader", str(boss.id))
    # Its boss's other workers hear of a save; a gem's own save is no worker's.
    await gems.update(str(boss.id), {"name": "Gem Four"})
    assert told == [(str(boss.id), str(reader.id))]
    # A patch that names a boss leaves it out: only the gem's own fields are changed.
    patch = GemsModels.V1.Input.UpdateGem.model_validate({"boss": str(other.id), "name": "R"})
    assert patch.changes() == {"name": "R"}


async def test_deleting_a_gem_deletes_its_workers_and_deleting_a_worker_tells_its_boss() -> None:
    gems, _ = _gems()
    boss = await gems.create(name="Gem Two")
    reader = await gems.create_worker(boss, "reader")
    writer = await gems.create_worker(boss, "writer")
    deleted: list[ObjectId] = []
    told: list[tuple[str, str]] = []
    gems.when_deleted(deleted.append)
    gems.when_worker_changed(lambda boss_id, worker_id: told.append((boss_id, worker_id)))

    await gems.delete(str(writer.id))
    assert deleted == [writer.id]
    assert told == [(str(boss.id), str(writer.id))]

    await gems.delete(str(boss.id))
    # Its workers first, each as a gem is, then the gem. Nobody's worker changed.
    assert deleted == [writer.id, reader.id, boss.id]
    assert told == [(str(boss.id), str(writer.id))]
    # Each is kept, deleted: the gem's workers are its own, the writer's deleted first.
    (kept,) = await gems.list_deleted()
    assert kept.id == boss.id
    workers = await gems.workers_of(str(boss.id), or_deleted=True)
    assert [worker.name for worker in workers] == ["writer", "reader"]
    assert all(worker.deleted_at is not None for worker in workers)
    assert await gems.workers_of(str(boss.id)) == []
    # Those deleted with it share its time: the writer, deleted on its own before, not.
    [with_it] = await gems.deleted_with(str(boss.id))
    assert (with_it.id, with_it.deleted_at) == (reader.id, kept.deleted_at)


async def test_a_gem_not_deleted_has_no_workers_deleted_with_it() -> None:
    gems, _ = _gems()
    boss = await gems.create(name="Gem Two")
    worker = await gems.create_worker(boss, "reader")
    await gems.delete(str(worker.id))

    assert await gems.deleted_with(str(boss.id)) == []
    assert await gems.deleted_with(str(ObjectId())) == []


async def test_a_deleted_gem_whose_config_cannot_be_read_gives_all_its_deleted_workers() -> None:
    # Its time cannot be read, so the workers deleted with it cannot be told apart.
    gems, docdb = _gems()
    boss = _put(docdb, version=GEM_CONFIG_VERSION + 1, looks="blue")
    early = _put(docdb, boss=str(boss["_id"]), name="reader")
    late = _put(docdb, boss=str(boss["_id"]), name="writer")
    await gems.delete(str(early["_id"]))
    await gems.delete(str(boss["_id"]))

    assert {worker.id for worker in await gems.deleted_with(str(boss["_id"]))} == {
        early["_id"],
        late["_id"],
    }


async def test_a_gem_has_no_say_in_when_it_is_compacted() -> None:
    # Only the user compacts a gem. A config or a patch that names a setting for it, as
    # an app built for one may send, loads and changes the rest all the same.
    service = GemsServiceV1Class(_gems()[0])
    made = await service.create_gem(GemsModels.V1.Input.CreateGem(name="Gem Two"))

    patch = GemsModels.V1.Input.UpdateGem.model_validate({"compaction": "never", "name": "Two"})
    changed = await service.update_gem(made.id, patch)

    assert GEM_CONFIG_VERSION == 6
    assert "compaction" not in changed.model_dump()
    assert changed.name == "Two"
    assert "compaction" not in GemConfig.model_validate(_stored(compaction="never")).model_dump()


async def test_an_older_gem_with_long_instructions_still_loads_and_can_be_changed() -> None:
    # The limit is on what a user saves. The step to version 3 adds the defaults after
    # the gem's own text, which can take it past the limit: it must load all the same,
    # or the whole list of gems fails with it.
    gems, docdb = _gems()
    own = "x" * 19_900
    document = _put(docdb, version=2, instructions=own)

    (listed,) = await gems.list_all()
    renamed = await gems.update(str(document["_id"]), {"name": "Gem Three"})

    assert len(listed.instructions) > 20_000
    assert renamed.instructions == listed.instructions == f"{own}\n\n{DEFAULT_GEM_INSTRUCTIONS}"
    with pytest.raises(ValidationError):
        await gems.update(str(document["_id"]), {"instructions": "x" * 20_001})
    with pytest.raises(ValidationError):
        await gems.create(name="Gem Two", instructions="x" * 20_001)


@pytest.mark.parametrize("version", [2, None])
async def test_an_older_gem_changed_twice_has_the_default_instructions_once(
    version: int | None,
) -> None:
    gems, docdb = _gems()
    document = _stored(version=version, instructions="A patient tutor.")
    if version is None:
        del document["version"]
    docdb.documents[document["_id"]] = document
    gem_id = str(document["_id"])
    upgraded = f"A patient tutor.\n\n{DEFAULT_GEM_INSTRUCTIONS}"

    # Only the name is changed: the upgraded instructions are stored with the new version.
    await gems.update(gem_id, {"name": "Gem Three"})
    assert docdb.documents[document["_id"]]["version"] == GEM_CONFIG_VERSION
    assert docdb.documents[document["_id"]]["instructions"] == upgraded
    assert (await gems.get(gem_id)).instructions == upgraded

    await gems.update(gem_id, {"name": "Gem Four"})
    read = await gems.get(gem_id)
    assert (read.name, read.instructions) == ("Gem Four", upgraded)
    assert docdb.documents[document["_id"]]["instructions"] == upgraded


@pytest.mark.parametrize(
    ("sent", "kept"),
    [
        pytest.param("", DEFAULT_GEM_INSTRUCTIONS, id="empty"),
        pytest.param("   ", DEFAULT_GEM_INSTRUCTIONS, id="spaces"),
        pytest.param("\n\n", DEFAULT_GEM_INSTRUCTIONS, id="newlines"),
        pytest.param("A patient tutor.", "A patient tutor.", id="its own"),
    ],
)
async def test_a_new_gem_keeps_its_instructions_or_is_given_the_defaults_for_blank(
    sent: str, kept: str
) -> None:
    gems, _ = _gems()

    gem = await gems.create(name="Gem Two", instructions=sent)

    assert gem.instructions == kept


async def test_instructions_changed_to_blank_are_stored_blank() -> None:
    # The user removed them: they are not given the defaults again.
    gems, _ = _gems()
    made = await gems.create(name="Gem Two")

    changed = await gems.update(str(made.id), {"instructions": ""})

    assert changed.instructions == ""
    assert (await gems.get(str(made.id))).instructions == ""


async def test_a_gem_keeps_what_the_app_shows_of_it_and_how_it_is_to_be_spoken() -> None:
    gems, _ = _gems()

    made = await gems.create(
        name="Gem One",
        description="Looks after my money.",
        image="owl#6aa9ff",
        voice="Voice One",
        speech_speed=1.25,
    )
    read = await gems.get(str(made.id))

    assert (read.description, read.image, read.voice, read.speech_speed) == (
        "Looks after my money.",
        "owl#6aa9ff",
        "Voice One",
        1.25,
    )
    # The picture and the voice can be taken away again. The rest cannot be null.
    cleared = await gems.update(str(made.id), {"image": None, "voice": None})
    assert (cleared.image, cleared.voice) == (None, None)
    assert cleared.description == "Looks after my money."


def test_a_patch_may_set_the_picture_and_the_voice_to_null_but_not_the_rest() -> None:
    patch = GemsModels.V1.Input.UpdateGem.model_validate({"image": None, "voice": None})
    assert patch.changes() == {"image": None, "voice": None}

    for field in ("description", "speech_speed"):
        with pytest.raises(ValidationError, match="cannot be null"):
            GemsModels.V1.Input.UpdateGem.model_validate({field: None})


async def test_a_gem_keeps_the_thinking_level_it_is_given_and_can_be_cleared() -> None:
    gems, _ = _gems()

    made = await gems.create(name="Gem One", thinking="high")
    assert (await gems.get(str(made.id))).thinking == "high"

    changed = await gems.update(str(made.id), {"thinking": "max"})
    assert changed.thinking == "max"

    # Null is what it did before there was a level, and it may be set back to it.
    cleared = await gems.update(str(made.id), {"thinking": None})
    assert cleared.thinking is None


async def test_a_gem_cannot_be_given_a_thinking_level_there_is_not() -> None:
    gems, docdb = _gems()

    with pytest.raises(ValidationError):
        await gems.create(name="Gem Two", thinking=cast("Any", "ultra"))
    assert docdb.documents == {}

    made = await gems.create(name="Gem Two")
    with pytest.raises(ValidationError):
        await gems.update(str(made.id), {"thinking": "ultra"})
    assert (await gems.get(str(made.id))).thinking is None


async def test_the_routes_carry_a_gems_thinking_level_and_take_null_to_clear_it() -> None:
    service = GemsServiceV1Class(_gems()[0])

    made = await service.create_gem(GemsModels.V1.Input.CreateGem(name="Gem Two", thinking="high"))
    assert made.thinking == "high"

    patch = GemsModels.V1.Input.UpdateGem.model_validate({"thinking": None})
    assert (await service.update_gem(made.id, patch)).thinking is None


async def test_overlapping_model_and_thinking_patches_keep_both_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gems, docdb = _gems()
    service = GemsServiceV1Class(gems)
    made = await service.create_gem(GemsModels.V1.Input.CreateGem(name="Gem Two", model="6 Luna"))
    saving_level, finish_level, changing_model = asyncio.Event(), asyncio.Event(), asyncio.Event()
    update = docdb.update

    async def pause_first_save(
        collection: type[BaseModel],
        filters: MutableMapping[str, Any],
        values: MutableMapping[str, Any],
    ) -> int:
        if not saving_level.is_set():
            saving_level.set()
            await finish_level.wait()
        return await update(collection, filters, values)

    async def change_model() -> None:
        changing_model.set()
        await service.update_gem(made.id, GemsModels.V1.Input.UpdateGem(model="6.1 Sol"))

    monkeypatch.setattr(docdb, "update", pause_first_save)
    async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
        tasks.create_task(
            service.update_gem(made.id, GemsModels.V1.Input.UpdateGem(thinking="high"))
        )
        await saving_level.wait()
        tasks.create_task(change_model())
        await changing_model.wait()
        finish_level.set()

    saved = await gems.get(made.id)
    assert (saved.model, saved.thinking) == ("6.1 Sol", "high")


def _service() -> GemsServiceV1Class:
    return GemsServiceV1Class(_gems()[0])


def test_the_routes_are_the_ones_a_client_expects() -> None:
    routes = {
        (method, route.path, route.status_code)
        for route in router.routes
        if isinstance(route, APIRoute)
        for method in route.methods
    }

    assert routes == {
        ("POST", "/v1/gems", 201),
        ("GET", "/v1/gems", None),
        # The gems deleted, which are kept with their logs.
        ("GET", "/v1/gems/deleted", None),
        ("GET", "/v1/gems/{gem_id}", None),
        # The gem's written conversation, for showing on screen.
        ("GET", "/v1/gems/{gem_id}/chat", None),
        # Resets it: the gem starts again, knowing nothing from before.
        ("POST", "/v1/gems/{gem_id}/reset", 204),
        # Compacts it: what it remembers is sent as a summary.
        ("POST", "/v1/gems/{gem_id}/compact", None),
        # Its size, when its cache expires, when to offer a compaction, and what keeping
        # it and compacting it would cost.
        ("GET", "/v1/gems/{gem_id}/context", None),
        ("GET", "/v1/gems/{gem_id}/log", None),
        ("GET", "/v1/gems/{gem_id}/log/{seq}", None),
        ("GET", "/v1/gems/{gem_id}/log/{seq}/sent", None),
        # Its workers, each with what it does now.
        ("GET", "/v1/gems/{gem_id}/workers", None),
        ("GET", "/v1/gems/{gem_id}/workers/retired", None),
        ("PATCH", "/v1/gems/{gem_id}", None),
        ("DELETE", "/v1/gems/{gem_id}", 204),
    }
    # The deleted gems are not taken for a gem whose id is "deleted".
    paths = [route.path for route in router.routes if isinstance(route, APIRoute)]
    assert paths.index("/v1/gems/deleted") < paths.index("/v1/gems/{gem_id}")


async def test_the_service_hands_out_a_gem_with_its_id_as_text_and_its_version() -> None:
    service = _service()

    made = await service.create_gem(
        GemsModels.V1.Input.CreateGem(name="Gem Two", model="Haiku 5.5")
    )
    read = await service.get_gem(made.id)

    assert read == made
    assert ObjectId(made.id)
    assert made.version == GEM_CONFIG_VERSION
    assert made.tools == ["web_search"]
    # The app sends an empty text for a new gem; one sent with none is the same.
    assert made.instructions == DEFAULT_GEM_INSTRUCTIONS
    assert [gem.id for gem in await service.list_gems()] == [made.id]


async def test_the_service_changes_only_what_a_patch_sends() -> None:
    service = _service()
    made = await service.create_gem(
        GemsModels.V1.Input.CreateGem(name="Gem Two", model="Opus 5.5", speaks_first=True)
    )

    patch = GemsModels.V1.Input.UpdateGem.model_validate({"model": None})
    changed = await service.update_gem(made.id, patch)

    assert changed.model is None
    assert changed.name == "Gem Two"
    assert changed.speaks_first is True


async def test_the_service_deletes_a_gem_and_keeps_it_apart() -> None:
    service = _service()
    made = await service.create_gem(GemsModels.V1.Input.CreateGem(name="Gem Two"))
    other = await service.create_gem(GemsModels.V1.Input.CreateGem(name="Gem Three"))
    assert made.deleted_at is None

    await service.delete_gem(made.id)

    # Read as it was, with when it was deleted. Nothing changes it, nor deletes it again.
    read = await service.get_gem(made.id)
    assert read.deleted_at is not None
    assert read.model_dump(exclude={"deleted_at"}) == made.model_dump(exclude={"deleted_at"})
    assert await service.list_gems() == [other]
    assert await service.list_deleted_gems() == [read]
    with pytest.raises(NotFoundError):
        await service.update_gem(made.id, GemsModels.V1.Input.UpdateGem(name="Gem Four"))
    with pytest.raises(NotFoundError):
        await service.delete_gem(made.id)
    with pytest.raises(NotFoundError):
        await service.get_gem("not-an-id")


@pytest.mark.parametrize(
    "body",
    [
        {"name": "  "},
        {"name": "Gem Two", "model": "GPT-2"},
        {"name": "Gem Two", "tools": ["web_search", "web_search"]},
        {"name": "Gem Two", "tools": ["weather"]},
        {"name": "Gem Two", "instructions": "x" * 20_001},
    ],
)
def test_a_new_gem_that_breaks_a_rule_is_refused(body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        GemsModels.V1.Input.CreateGem.model_validate(body)


@pytest.mark.parametrize("field", ["name", "instructions", "speaks_first", "tools"])
def test_a_patch_cannot_set_a_field_other_than_the_model_to_null(field: str) -> None:
    with pytest.raises(ValidationError, match="cannot be null"):
        GemsModels.V1.Input.UpdateGem.model_validate({field: None})


def test_a_patch_cannot_give_a_tool_there_is_not() -> None:
    with pytest.raises(ValidationError, match="cannot be given these tools"):
        GemsModels.V1.Input.UpdateGem.model_validate({"tools": ["weather"]})


def test_a_patch_keeps_only_the_fields_sent_and_a_null_model() -> None:
    patch = GemsModels.V1.Input.UpdateGem.model_validate({"name": " Gem Three ", "model": None})

    assert patch.changes() == {"name": "Gem Three", "model": None}
    assert GemsModels.V1.Input.UpdateGem().changes() == {}
