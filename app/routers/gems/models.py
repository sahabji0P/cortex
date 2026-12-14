from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.entities.gem_ent import (
    DEFAULT_GEM_TOOLS,
    GemDescription,
    GemImage,
    GemInstructionsToSave,
    GemModelName,
    GemName,
    GemSpeechSpeed,
    GemThinking,
    GemToolsToSave,
    GemVoice,
)


class GemsModels:
    class V1:
        class Input:
            class CreateGem(BaseModel):
                name: GemName
                description: GemDescription = ""
                image: GemImage | None = None
                instructions: GemInstructionsToSave = ""
                # A name from `GET /v1/voice/models`, or none for the configured default.
                model: GemModelName | None = None
                # How much it is asked to think, or none for what the model does by itself.
                thinking: GemThinking | None = None
                speaks_first: bool = False
                tools: GemToolsToSave = Field(default_factory=lambda: list(DEFAULT_GEM_TOOLS))
                voice: GemVoice | None = None
                speech_speed: GemSpeechSpeed = 1.0

            class UpdateGem(BaseModel):
                """A partial change. A field left out keeps its value.

                `model`, `thinking`, `image` and `voice` may be sent as null: the
                configured default model, no level (what the model does by itself), no
                picture, and no voice chosen. Nothing else may.
                """

                name: GemName | None = None
                description: GemDescription | None = None
                image: GemImage | None = None
                instructions: GemInstructionsToSave | None = None
                model: GemModelName | None = None
                thinking: GemThinking | None = None
                speaks_first: bool | None = None
                tools: GemToolsToSave | None = None
                voice: GemVoice | None = None
                speech_speed: GemSpeechSpeed | None = None

                @model_validator(mode="after")
                def _refuse_null(self) -> "GemsModels.V1.Input.UpdateGem":
                    for field in self.model_fields_set - {"model", "thinking", "image", "voice"}:
                        if getattr(self, field) is None:
                            raise ValueError(f"A gem's {field} cannot be null")
                    return self

                def changes(self) -> dict[str, object]:
                    """Only the fields that were sent, so a null that was sent is kept."""
                    return self.model_dump(exclude_unset=True)

        class Output:
            class Gem(BaseModel):
                id: str
                version: int
                name: str
                description: str
                image: str | None
                instructions: str
                model: GemModelName | None
                thinking: GemThinking | None
                speaks_first: bool
                tools: list[str]
                voice: str | None
                speech_speed: float
                # For a worker, the id of the gem it works for. Null for a gem.
                boss: str | None
                # When it was deleted. Null for a gem that is not deleted.
                deleted_at: datetime | None
                created_at: datetime
                updated_at: datetime

            class Worker(BaseModel):
                """One of a gem's workers, as it stands now.

                `task` is its latest task as its boss wrote it, and `started_at` and
                `ended_at` are of that task (`ended_at` null while it works): all three
                null for a worker that has had none. `last_active_at` is when its log
                last had anything written. `context_tokens` is the estimate
                `GET /v1/gems/{id}/context` gives, null when it cannot be worked out.
                `turns` is how many tasks it has had since it was last reset.
                """

                id: str
                name: str
                state: Literal["idle", "compacting", "working"]
                task: str | None
                started_at: datetime | None
                ended_at: datetime | None
                last_active_at: datetime | None
                context_tokens: int | None
                turns: int
                created_at: datetime

            class ChatMessage(BaseModel):
                # `tool`: the gem used a tool. `text` is what its `chat.tool` frame said.
                # `event`: an event one of the gem's watches caught. `text` is what its
                # `chat.event` frame said. `boss`: for a worker, a task its boss sent it.
                role: Literal["user", "boss", "gem", "tool", "event"]
                # A reply that was cut ends in "…".
                text: str
                at: datetime

            class Chat(BaseModel):
                """A gem's conversation so far, a call's turns included, oldest first."""

                messages: list["GemsModels.V1.Output.ChatMessage"]

            class Compacted(BaseModel):
                """A compaction: what came before `through` is sent as `summary` from now on."""

                summary: str
                # The seq of its own `request.sent`: remembered entries from it on are
                # sent whole.
                through: int

            class Context(BaseModel):
                """Where a gem's context stands.

                `tokens` is the estimated size of its next request. `cache_until` is when
                its cache expires, and `compact_from` when to offer a compaction: null
                while nothing was sent and after a compaction until the next request, and
                `compact_from` null too while the conversation is under the size. Once
                the settings written down differ from the last request's, the cache is
                gone from when they first did. `keep_cost_usd` is what the next request
                would cost with the conversation kept and the cache gone, and
                `compact_cost_usd` what compacting it is estimated to cost: null when a
                price is not known.
                """

                tokens: int
                cache_until: datetime | None
                compact_from: datetime | None
                keep_cost_usd: float | None
                compact_cost_usd: float | None

            class Log(BaseModel):
                """A page of a gem's log, oldest first.

                Every entry has `seq` (its number in the log), `at`, `kind` and `turn`,
                then its own fields by kind (see `docs/chat-contract.md`). `settings` is
                the `model`, `instructions` and `tools` in force just before the page's
                first entry, each as a `settings.changed` has it, or null if none was
                written yet.
                """

                entries: list[dict[str, Any]]
                settings: dict[str, Any]
