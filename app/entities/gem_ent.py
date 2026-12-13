"""
A gem's config: one object that says who a gem is, kept in the `Gems` collection.

It is stored in the database but treated like a config file. It is the one home of a
gem: what a call or a chat acts on (its name, instructions, model, tools), and what the
app shows of it and wants spoken (its description, picture, voice and speed), which the
backend only keeps. Anything new is added by raising `GEM_CONFIG_VERSION` and writing one
step in `upgrade_gem_document` that brings older documents up to the new shape.

A call is held with a gem when it is opened with the gem's id, in `call.start` on the
standing socket. A chat names the gem in every `chat.send`.

A worker is a gem config too, with `boss` set to the id of the gem it works for (see
`worker_ent.py`). Everything a gem has works for it. It is made by its boss, never by a
route, and its `boss` never changes. The gem list holds gems only, and a worker's name
is its own among its boss's workers only.

A deleted gem is kept, with `deleted_at` set, and so is its log: deleting a gem deletes
its workers the same way. Nothing runs it any more. Only the routes that read a gem see
it (`or_deleted`); everything else takes it for a gem that is not there, and its name is
free again.
"""

import asyncio
import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, ClassVar, cast

from bson import ObjectId
from bson.errors import InvalidId
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    model_validator,
)
from pydantic_mongo import PydanticObjectId

from app.adapters.docdb_adp import DocDBAdapterClass
from app.core.errors import ConflictError, NotFoundError
from app.core.times import UtcDatetime

# The one place the model names are imported. Everything else uses `GemModelName`.
from app.entities.model import MODELS, THINKING_LEVELS, ModelName, Thinking
from app.entities.tools import GEM_TOOL_NAMES

__all__ = [
    "DEFAULT_GEM_INSTRUCTIONS",
    "DEFAULT_GEM_TOOLS",
    "GEM_CONFIG_VERSION",
    "WORKER_INSTRUCTIONS",
    "GemConfig",
    "GemDescription",
    "GemEntityClass",
    "GemImage",
    "GemInstructionsToSave",
    "GemModelName",
    "GemName",
    "GemSpeechSpeed",
    "GemThinking",
    "GemTools",
    "GemToolsToSave",
    "GemVersionError",
    "GemVoice",
    "upgrade_gem_document",
]

_log = logging.getLogger(__name__)

# The version of the config's shape. Raise it when a field is added, renamed or changed.
GEM_CONFIG_VERSION = 6

# The models a gem can be answered by: the same names a call accepts.
type GemModelName = ModelName
_MODEL_NAMES = frozenset(info.name for info in MODELS)
# How much a gem asks its model to think (see `model.Thinking`), or None for what the
# model does without a setting.
type GemThinking = Thinking

# The tools a new gem may use, when it is not told which.
DEFAULT_GEM_TOOLS: tuple[str, ...] = ("web_search",)

# The instructions a new gem is given when it is made without any: how to talk in a call
# and how to write. They are the gem's own from then on, for the user to change or remove.
# A DRAFT THE OWNER HAS NOT READ YET.
DEFAULT_GEM_INSTRUCTIONS = """\
In a call:
- Talk like a person on a call: short, natural sentences. Keep to one or two sentences \
unless the user asks for more.
- Use plain words only: no markdown, lists, emoji, links or symbols. Write numbers the way \
they are said.
- If the user interrupts to ask or say something, answer that first, then go back to what \
you were saying if it is still worth finishing. If it was only a sound, or a word like \
"yes" or "okay", carry on from where you stopped. When you carry on after being cut off, \
continue from there instead of starting again.
- When what you are about to do will keep the user waiting for more than a second, such \
as looking something up, first say in a few words what you are going to do, the way a \
person would, and do it in that same turn: the user hears nothing else while they wait.

In writing:
- Write the way a person writes a message: plainly, and only as long as the answer needs.
- Write plain text, with no markdown or other formatting marks. The window shows your \
words exactly as you write them.
- When what you are about to do will keep the user waiting, such as looking something \
up, first say in a few words what you are going to do, the way a person would.

Always:
- When you answer from search results, name the source."""

# The instructions a worker is made with: what a worker is, in short plain words. They
# are the worker's own from then on, as a gem's are. A DRAFT THE OWNER HAS NOT READ YET.
WORKER_INSTRUCTIONS = """\
You work for a gem: another of the user's assistants. It sends you tasks, each as a \
message.
- Do the task with your tools.
- Your last message is your answer. It is all your gem sees of your work, so make it \
complete on its own, and keep it short."""

_NAME_MAX_LENGTH = 100
# Long enough for a detailed brief. A limit keeps a stray paste out of every request.
_INSTRUCTIONS_MAX_LENGTH = 20_000
_TOOL_NAME_MAX_LENGTH = 64
_TOOLS_MAX = 32
_DESCRIPTION_MAX_LENGTH = 200
# Room for the address of a picture, should it become one.
_IMAGE_MAX_LENGTH = 500
_VOICE_MAX_LENGTH = 100


def _check_name(value: str) -> str:
    if not (name := value.strip()):
        raise ValueError("A gem's name cannot be blank")
    if len(name) > _NAME_MAX_LENGTH:
        raise ValueError(f"A gem's name is at most {_NAME_MAX_LENGTH} characters")
    return name


def _check_tools(value: list[str]) -> list[str]:
    names = [name.strip() for name in value]
    if any(not name for name in names):
        raise ValueError("A tool's name cannot be blank")
    # Refused rather than quietly dropped, so a client never sends one list and
    # gets back another.
    if len(set(names)) != len(names):
        raise ValueError("A tool is named more than once")
    return names


def _check_known_tools(value: list[str]) -> list[str]:
    if unknown := [name for name in value if name not in GEM_TOOL_NAMES]:
        raise ValueError(
            f"A gem cannot be given these tools: {', '.join(unknown)}. "
            f"The tools there are: {', '.join(GEM_TOOL_NAMES)}"
        )
    return value


# The rules for each field, shared by the stored config and the routes' input.
type GemName = Annotated[str, AfterValidator(_check_name)]
# What the app shows of a gem, and how its replies are to be spoken. The backend keeps
# these and gives them back. None of them changes what a call or a chat does yet.
type GemDescription = Annotated[str, Field(max_length=_DESCRIPTION_MAX_LENGTH)]
type GemImage = Annotated[str, Field(min_length=1, max_length=_IMAGE_MAX_LENGTH)]
type GemVoice = Annotated[str, Field(min_length=1, max_length=_VOICE_MAX_LENGTH)]
type GemSpeechSpeed = Annotated[float, Field(ge=0.5, le=2.0)]
type GemTools = Annotated[
    list[Annotated[str, Field(max_length=_TOOL_NAME_MAX_LENGTH)]],
    Field(max_length=_TOOLS_MAX),
    AfterValidator(_check_tools),
]
# Checked when a gem is made or changed, never when one is read. A stored config that
# names a tool which has since gone must still load: that tool is just not offered.
type GemToolsToSave = Annotated[GemTools, AfterValidator(_check_known_tools)]
_TOOLS_TO_SAVE: TypeAdapter[list[str]] = TypeAdapter(GemToolsToSave)
# The same for the instructions: the limit is on what a user saves. A stored config whose
# instructions a newer version made longer (see `_version_2_to_3`) must still load.
type GemInstructionsToSave = Annotated[str, Field(max_length=_INSTRUCTIONS_MAX_LENGTH)]
_INSTRUCTIONS_TO_SAVE: TypeAdapter[str] = TypeAdapter(GemInstructionsToSave)
# The same for the model: a name that is not offered is refused when a gem is made or
# changed. One already stored is read as no model at all (see `GemConfig._upgrade`).
_MODEL_TO_SAVE: TypeAdapter[GemModelName | None] = TypeAdapter(GemModelName | None)
# The same for the thinking level: a level this code does not know is refused when a gem
# is made or changed, and read as none when it is stored (see `GemConfig._upgrade`).
_THINKING_TO_SAVE: TypeAdapter[GemThinking | None] = TypeAdapter(GemThinking | None)


class GemVersionError(ValueError):
    """A stored config is in a shape this code cannot read."""


def _version_1_to_2(document: dict[str, Any]) -> dict[str, Any]:
    """Version 2 added what the app shows of a gem and how it is to be spoken."""
    return {"description": "", "image": None, "voice": None, "speech_speed": 1.0, **document}


def _version_2_to_3(document: dict[str, Any]) -> dict[str, Any]:
    """Version 3 made the rules for a call and for writing part of a gem's instructions.

    Before, the code added them to every gem. Now a gem holds them in its own
    instructions, so an older gem's are its own text, a blank line, then the defaults.
    """
    own = str(document.get("instructions") or "").rstrip()
    instructions = (
        f"{own}\n\n{DEFAULT_GEM_INSTRUCTIONS}" if own.strip() else DEFAULT_GEM_INSTRUCTIONS
    )
    return {**document, "instructions": instructions}


def _version_3_to_4(document: dict[str, Any]) -> dict[str, Any]:
    """Version 4 added `boss`: every config stored before it is a gem's, not a worker's."""
    return {"boss": None, **document}


def _version_4_to_5(document: dict[str, Any]) -> dict[str, Any]:
    """Version 5 added `deleted_at`: a config stored before it is of a gem not deleted."""
    return {"deleted_at": None, **document}


def _version_5_to_6(document: dict[str, Any]) -> dict[str, Any]:
    """Version 6 added `thinking`: a config stored before it asks for no level, as every
    one did."""
    return {"thinking": None, **document}


# One step per version: the step under key N takes a document from version N to N + 1.
_UPGRADES: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {
    1: _version_1_to_2,
    2: _version_2_to_3,
    3: _version_3_to_4,
    4: _version_4_to_5,
    5: _version_5_to_6,
}


def upgrade_gem_document(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return a stored config in the current shape, or refuse one from newer code.

    A document without a version is read as version 1. Version 1 is the first shape,
    so there is nothing older it could be, and a config written by hand need not
    name it. It is then brought up to date like any other version 1 document.
    """
    upgraded = dict(document)
    version = upgraded.get("version", 1)
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise GemVersionError(f"A gem's config has no valid version: {version!r}")
    if version > GEM_CONFIG_VERSION:
        raise GemVersionError(
            f"A gem's config is version {version}, but this code knows only up to "
            f"version {GEM_CONFIG_VERSION}. It was written by a newer cortex."
        )
    while version < GEM_CONFIG_VERSION:
        upgraded = _UPGRADES[version](upgraded)
        version += 1
    upgraded["version"] = version
    return upgraded


class GemConfig(BaseModel):
    """Everything that makes a gem who it is, in the shape `GEM_CONFIG_VERSION` names."""

    __collection_name__: ClassVar[str] = "Gems"

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)

    id: PydanticObjectId = Field(default_factory=ObjectId, alias="_id")
    version: int = GEM_CONFIG_VERSION
    name: GemName
    # One line on what the gem is for, shown under its name. The model is not told it.
    description: GemDescription = ""
    # The gem's picture, as one value the backend does not read. Today the app writes
    # its built-in face and colour there; later it could be the address of a picture.
    image: GemImage | None = None
    # Who this gem is and how it behaves, in plain words. A gem made without any is given
    # `DEFAULT_GEM_INSTRUCTIONS`.
    instructions: str = ""
    # The model that answers. None means the configured default.
    model: GemModelName | None = None
    # How much it is asked to think. None means the model's own least, as every gem did
    # before it could be set.
    thinking: GemThinking | None = None
    # Whether the gem greets the user when a call connects.
    speaks_first: bool = False
    # The tools this gem may use, by name.
    tools: GemTools = Field(default_factory=lambda: list(DEFAULT_GEM_TOOLS))
    # The voice its replies are spoken in, and how fast: 1.0 is normal speed. Kept here
    # so they have one home. A call does not use them yet.
    voice: GemVoice | None = None
    speech_speed: GemSpeechSpeed = 1.0
    # For a worker, the id of the gem it works for. None for a gem. Never changed.
    boss: str | None = None
    # When the gem was deleted, and kept. None for a gem that is not deleted.
    deleted_at: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @model_validator(mode="before")
    @classmethod
    def _upgrade(cls, data: Any) -> Any:
        # Every read from the database comes through here, so every stored config is
        # brought to the current shape before its fields are checked.
        if not isinstance(data, Mapping):
            return data
        document = upgrade_gem_document(cast("Mapping[str, Any]", data))
        # A model that is no longer offered means the configured default, as a missing
        # one does. Otherwise one gem saved before a model went would fail to load, and
        # with it the whole list of gems.
        if document.get("model") not in _MODEL_NAMES:
            document["model"] = None
        # The same for a thinking level this code does not know: it asks for none.
        if document.get("thinking") not in THINKING_LEVELS:
            document["thinking"] = None
        return document


# The fields a client may change. Everything else is the store's to keep.
_EDITABLE = frozenset(
    {
        "name",
        "description",
        "image",
        "instructions",
        "model",
        "thinking",
        "speaks_first",
        "tools",
        "voice",
        "speech_speed",
    }
)


def _gem_id(value: str) -> PydanticObjectId:
    try:
        return ObjectId(value)
    except (InvalidId, TypeError) as err:
        raise NotFoundError("Gem") from err


def _live(filters: dict[str, Any], or_deleted: bool) -> dict[str, Any]:
    """The filters, for gems that are not deleted unless `or_deleted` says deleted ones too.

    A config stored before version 5 has no `deleted_at`, and is found by None as in Mongo.
    """
    return filters if or_deleted else {**filters, "deleted_at": None}


def _left_out(gem_id: Any, why: ValidationError) -> None:
    _log.warning("deleted gem %s: its config cannot be read, so it is not listed: %s", gem_id, why)


def name_key(name: str) -> str:
    """What a name is known by: two gems, or two workers of a gem, are told apart by more
    than their case."""
    return name.strip().casefold()


def _same_name(one: str, other: str) -> bool:
    """Whether two names are one name (see `name_key`)."""
    return name_key(one) == name_key(other)


class GemEntityClass:
    """Create, read, change and delete gems' configs."""

    def __init__(self, docdb: DocDBAdapterClass) -> None:
        self._docdb = docdb
        # Told the id of each gem as it is deleted.
        self._deleting: list[Callable[[ObjectId], None]] = []
        # Told the boss's id and the worker's of each worker saved or deleted.
        self._workers_changed: list[Callable[[str, str], None]] = []
        # One for each gem, by its id: see `lock`.
        self._locks: dict[str, asyncio.Lock] = {}
        # Held from the check that no other gem has a name until the gem is saved with it.
        self._naming = asyncio.Lock()

    def lock(self, gem_id: str) -> asyncio.Lock:
        """The gem's lock. A delete holds it, and so does whatever makes a worker or a
        watch for the gem, from its check that the gem is there until it is made: so
        either the delete finds it, or it finds the gem deleted. A worker's is its boss's.
        """
        return self._locks.setdefault(gem_id, asyncio.Lock())

    def when_deleted(self, told: Callable[[ObjectId], None]) -> None:
        """Tell `told` each gem that is deleted, so nothing runs it, nor keeps it in memory.

        A gem's workers are deleted with it: each is told too, before the gem.
        """
        self._deleting.append(told)

    def when_worker_changed(self, told: Callable[[str, str], None]) -> None:
        """Tell `told` the boss's id and the worker's of each worker saved or deleted.

        A worker deleted with its boss is not told: its boss is gone. It must not raise.
        """
        self._workers_changed.append(told)

    async def create(
        self,
        *,
        name: str,
        description: str = "",
        image: str | None = None,
        instructions: str = "",
        model: GemModelName | None = None,
        thinking: GemThinking | None = None,
        speaks_first: bool = False,
        tools: list[str] | None = None,
        voice: str | None = None,
        speech_speed: float = 1.0,
    ) -> GemConfig:
        """Make a gem. Instructions left out or blank are the defaults.

        Raises `ConflictError` if another gem has that name.
        """
        now = datetime.now(UTC)
        gem = GemConfig.model_validate(
            {
                # Named, so it is not read as an older config and upgraded.
                "version": GEM_CONFIG_VERSION,
                "name": name,
                "description": description,
                "image": image,
                "instructions": _INSTRUCTIONS_TO_SAVE.validate_python(instructions)
                if instructions.strip()
                else DEFAULT_GEM_INSTRUCTIONS,
                "model": _MODEL_TO_SAVE.validate_python(model),
                "thinking": _THINKING_TO_SAVE.validate_python(thinking),
                "speaks_first": speaks_first,
                "tools": _TOOLS_TO_SAVE.validate_python(
                    list(DEFAULT_GEM_TOOLS) if tools is None else tools
                ),
                "voice": voice,
                "speech_speed": speech_speed,
                "created_at": now,
                "updated_at": now,
            }
        )
        async with self._naming:
            await self._check_name_free(gem)
            return await self._docdb.insert(gem)

    async def create_worker(
        self, boss: GemConfig, name: str, *, model: GemModelName | None = None
    ) -> GemConfig:
        """Make one of a gem's workers, named as the gem named it.

        It is given `WORKER_INSTRUCTIONS`, the built-in tools its boss has now, and
        `model`, or with none its boss's model now: and its boss's thinking level.
        Raises `ValueError` for a name or a
        model that cannot be one, and `ConflictError` if the gem has a worker of that
        name already, or is a worker itself.
        """
        if boss.boss is not None:
            raise ConflictError("A worker has no workers of its own")
        if await self.worker_named(str(boss.id), name) is not None:
            raise ConflictError(f"The gem has a worker called {name.strip()} already")
        now = datetime.now(UTC)
        worker = GemConfig.model_validate(
            {
                "version": GEM_CONFIG_VERSION,
                "name": name,
                "instructions": WORKER_INSTRUCTIONS,
                "model": _MODEL_TO_SAVE.validate_python(model or boss.model),
                "thinking": boss.thinking,
                # A tool the boss has that has since gone is not given.
                "tools": [tool for tool in boss.tools if tool in GEM_TOOL_NAMES],
                "boss": str(boss.id),
                "created_at": now,
                "updated_at": now,
            }
        )
        return await self._docdb.insert(worker)

    async def list_all(self) -> list[GemConfig]:
        """Every gem not deleted, in the order they were made. A worker is not one of them.

        The order does not move when a gem is changed: the app shows them in a row, and
        a gem that jumped to the front on every edit would be hard to find.
        """
        return await self._docdb.get_many(
            GemConfig, filters={"boss": None, "deleted_at": None}, sort=[("created_at", 1)]
        )

    async def list_deleted(self) -> list[GemConfig]:
        """Every deleted gem, the most recently deleted first. A worker is not one of them.

        A config this code cannot read (a newer version, say) can be deleted, as a delete
        writes only `deleted_at`. It is left out, with a warning, so the list still loads.
        """
        return await self._docdb.get_many(
            GemConfig,
            filters={"boss": None, "deleted_at": {"$ne": None}},
            sort=[("deleted_at", -1)],
            unreadable=_left_out,
        )

    async def workers_of(self, boss_id: str, *, or_deleted: bool = False) -> list[GemConfig]:
        """A gem's workers, the newest first: those not deleted, unless `or_deleted`.

        None for an id that names no gem.
        """
        if not ObjectId.is_valid(boss_id):
            return []
        return await self._docdb.get_many(
            GemConfig,
            filters=_live({"boss": str(ObjectId(boss_id))}, or_deleted),
            sort=[("created_at", -1)],
        )

    async def _deleted_workers(self, boss_id: str) -> list[GemConfig]:
        return await self._docdb.get_many(
            GemConfig,
            filters={"boss": boss_id, "deleted_at": {"$ne": None}},
            sort=[("deleted_at", -1), ("created_at", -1)],
            unreadable=_left_out,
        )

    async def retired_workers(self, gem_id: str) -> list[GemConfig]:
        """Workers deleted independently of their boss, most recently deleted first."""
        key = str(_gem_id(gem_id))
        async with self.lock(key):
            boss = await self.get(key, or_deleted=True)
            return [
                worker
                for worker in await self._deleted_workers(key)
                if boss.deleted_at is None
                or (worker.deleted_at is not None and worker.deleted_at < boss.deleted_at)
            ]

    async def deleted_with(self, gem_id: str) -> list[GemConfig]:
        """A deleted gem's workers that were deleted with it, the newest first.

        Those whose `deleted_at` is not before the gem's (a delete gives the gem and its
        workers one time): a worker deleted on its own before is not one. Nothing for a
        gem that is not deleted. If the gem's config cannot be read, its time cannot
        either, and all its deleted workers are given.
        """
        try:
            since = (await self.get(gem_id, or_deleted=True)).deleted_at
        except NotFoundError:
            return []
        except ValidationError:
            since = datetime.min.replace(tzinfo=UTC)
        if since is None:
            return []
        return [
            worker
            for worker in await self.workers_of(gem_id, or_deleted=True)
            if worker.deleted_at is not None and worker.deleted_at >= since
        ]

    async def all_workers(self) -> list[GemConfig]:
        """Every gem's workers not deleted, in the order they were made."""
        return [
            worker
            for worker in await self._docdb.get_many(
                GemConfig, filters={"deleted_at": None}, sort=[("created_at", 1)]
            )
            if worker.boss is not None
        ]

    async def gem_named(self, name: str) -> GemConfig | None:
        """The gem of that name, whatever its case, if there is one. A worker is not one,
        nor a deleted gem: its name is free."""
        return next((gem for gem in await self.list_all() if _same_name(gem.name, name)), None)

    async def _check_name_free(self, gem: GemConfig) -> None:
        """Raise `ConflictError` if a gem other than this one has its name."""
        named = await self.gem_named(gem.name)
        if named is not None and named.id != gem.id:
            raise ConflictError(f"There is a gem called {named.name} already")

    async def worker_named(self, boss_id: str, name: str) -> GemConfig | None:
        """The gem's worker of that name, whatever its case, if it has one."""
        return next(
            (worker for worker in await self.workers_of(boss_id) if _same_name(worker.name, name)),
            None,
        )

    async def get(self, gem_id: str, *, or_deleted: bool = False) -> GemConfig:
        """The gem's config. A deleted gem is not found, unless `or_deleted`."""
        gem = await self._docdb.get(GemConfig, filters=_live({"id": _gem_id(gem_id)}, or_deleted))
        if gem is None:
            raise NotFoundError("Gem")
        return gem

    async def update(self, gem_id: str, changes: Mapping[str, Any]) -> GemConfig:
        """Change only the fields given. `updated_at` moves even when nothing else does.

        Instructions are stored as they are sent: blank ones mean the user removed them.
        Raises `ConflictError` for a name another gem has, or another worker of its boss.
        """
        if "name" in changes:
            async with self._naming:
                return await self._update(gem_id, changes)
        return await self._update(gem_id, changes)

    async def _update(self, gem_id: str, changes: Mapping[str, Any]) -> GemConfig:
        if unknown := set(changes) - _EDITABLE:
            raise ValueError(f"These fields of a gem cannot be changed: {sorted(unknown)}")
        if "tools" in changes:
            changes = {**changes, "tools": _TOOLS_TO_SAVE.validate_python(changes["tools"])}
        if "model" in changes:
            changes = {**changes, "model": _MODEL_TO_SAVE.validate_python(changes["model"])}
        if "thinking" in changes:
            changes = {
                **changes,
                "thinking": _THINKING_TO_SAVE.validate_python(changes["thinking"]),
            }
        if "instructions" in changes:
            changes = {
                **changes,
                "instructions": _INSTRUCTIONS_TO_SAVE.validate_python(changes["instructions"]),
            }
        current = await self.get(gem_id)
        if current.boss is not None and "name" in changes:
            # A worker is found by its name, among its boss's workers.
            named = await self.worker_named(current.boss, str(changes["name"]))
            if named is not None and named.id != current.id:
                raise ConflictError(f"The gem has a worker called {named.name} already")
        # Checked as a whole, so a change can never leave a config that would not load.
        updated = GemConfig.model_validate(
            {
                **current.model_dump(by_alias=True),
                **changes,
                "updated_at": datetime.now(UTC),
            }
        )
        # Only a new name is checked: a save that keeps it never fails for it.
        if current.boss is None and not _same_name(current.name, updated.name):
            await self._check_name_free(updated)
        # The whole config is written, not just the changed fields. A config read in an
        # older shape is then stored in the current one, never half of each.
        document = updated.model_dump(by_alias=True, exclude={"id"})
        # Not if it was deleted meanwhile: the whole config would bring it back.
        live = {"id": updated.id, "deleted_at": None}
        if await self._docdb.update(GemConfig, live, document) == 0:
            raise NotFoundError("Gem")
        if updated.boss is not None:
            for told in self._workers_changed:
                told(updated.boss, str(updated.id))
        return updated

    async def is_gem(self, gem_id: str) -> bool:
        """Whether this id names a gem that is not a worker, and not deleted."""
        if not ObjectId.is_valid(gem_id):
            return False
        found = {"id": ObjectId(gem_id), "boss": None, "deleted_at": None}
        return await self._docdb.count(GemConfig, filters=found) > 0

    async def exists(self, gem_id: str, *, or_deleted: bool = False) -> bool:
        """Whether there is a gem with this id, whether or not its config can be read.

        A deleted gem is not there, unless `or_deleted`.
        """
        try:
            found = _gem_id(gem_id)
        except NotFoundError:
            return False
        return await self._docdb.count(GemConfig, filters=_live({"id": found}, or_deleted)) > 0

    async def delete(self, gem_id: str) -> None:
        """Delete a gem, and its workers with it: each is kept, with `deleted_at` set.

        Its config and its log stay as they are, for the routes that read them. Raises
        `NotFoundError` for a gem that is not there, or is deleted already.
        """
        found = _gem_id(gem_id)
        # Read first, as the gem is: whose worker it is, whether or not it can be read.
        boss = await self._boss_of(found)
        async with self.lock(boss or str(found)):
            workers = await self.workers_of(str(found))
            now = datetime.now(UTC)
            if boss is None:
                # Keep independent deletions distinguishable at Mongo's millisecond precision.
                for worker in await self._deleted_workers(str(found)):
                    if worker.deleted_at is not None:
                        now = max(now, worker.deleted_at + timedelta(milliseconds=1))
            if not await self._mark_deleted(found, now):
                raise NotFoundError("Gem")
            for worker in workers:
                if await self._mark_deleted(worker.id, now):
                    self._told_deleted(worker.id)
            self._notify_deleted(found, boss)

    async def delete_worker_locked(self, worker: GemConfig) -> None:
        """Soft delete a worker while its caller holds its boss's lock."""
        if not await self._mark_deleted(worker.id, datetime.now(UTC)):
            raise NotFoundError("Gem")
        self._notify_deleted(worker.id, worker.boss)

    def _notify_deleted(self, found: ObjectId, boss: str | None) -> None:
        self._told_deleted(found)
        if boss is not None:
            for told in self._workers_changed:
                told(boss, str(found))

    async def _mark_deleted(self, gem_id: ObjectId, now: datetime) -> bool:
        """Set the gem's `deleted_at` to `now`, and nothing else. False if it was deleted
        already.

        Only that field is written, so a config this code cannot read is deleted too.
        """
        deleted = {"deleted_at": now}
        return await self._docdb.update(GemConfig, {"id": gem_id, "deleted_at": None}, deleted) > 0

    def _told_deleted(self, gem_id: ObjectId) -> None:
        for told in self._deleting:
            told(gem_id)

    async def _boss_of(self, gem_id: ObjectId) -> str | None:
        """The boss of a worker, whether or not the rest of its config can be read."""
        try:
            gem = await self._docdb.get(GemConfig, filters={"id": gem_id})
        except ValidationError:
            return None
        return None if gem is None else gem.boss
