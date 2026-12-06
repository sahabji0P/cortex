"""What the app relies on, pinned: a change to it fails here until it is made on purpose.

The contract is every route, every frame of `/v1/link` and its fields, and every kind of
log entry (see docs/chat-contract.md). It is kept in `tests/contract.json`. When a test
here fails because you changed the contract on purpose:

    uv run python -m tests.test_contract --write

then say "Contract change:" and what changed in the commit, update docs/chat-contract.md,
and say in the pull request which pull request of the app (cortex-desktop) follows it.
"""

import json
import re
import sys
from pathlib import Path
from typing import Any, get_args

from fastapi.routing import APIRoute, APIWebSocketRoute
from pydantic import BaseModel

from app import routers
from app.entities.chat_ent import ChatEvent
from app.entities.conversation_store import LogKind
from app.entities.voice_ent import VoiceEvent
from app.main import app
from app.routers.link.models import LinkModels

_ROOT = Path(__file__).resolve().parent.parent
_SNAPSHOT = _ROOT / "tests" / "contract.json"
_CONTRACT_DOC = _ROOT / "docs" / "chat-contract.md"
# The app's code cites these sections of the contract by heading.
_CITED_HEADINGS = ("Calls", "Compaction", "Connections", "A gem's log")


def _routes() -> list[str]:
    found: set[str] = set()
    for router in routers.V1:
        for route in router.routes:
            if isinstance(route, APIRoute):
                found |= {f"{method} {route.path}" for method in route.methods}
            elif isinstance(route, APIWebSocketRoute):
                found.add(f"WS {route.path}")
    return sorted(found)


def _bare(schema: Any) -> Any:
    """A schema without its prose: only what a client could break on."""
    if isinstance(schema, dict):
        return {
            key: _bare(value)
            for key, value in sorted(schema.items())
            if key not in {"description", "title"}
        }
    if isinstance(schema, list):
        return [_bare(value) for value in schema]
    return schema


def _frames() -> dict[str, Any]:
    models: dict[str, type[BaseModel]] = {}
    for side in (LinkModels.V1.Input, LinkModels.V1.Output):
        for name, value in vars(side).items():
            if isinstance(value, type) and issubclass(value, BaseModel):
                models[f"{side.__name__}.{name}"] = value
    models["ChatEvent"] = ChatEvent
    models["VoiceEvent"] = VoiceEvent
    return {name: _bare(model.model_json_schema()) for name, model in sorted(models.items())}


def _log_kinds() -> list[str]:
    return sorted(get_args(LogKind.__value__))


def _bodies() -> dict[str, Any]:
    """What every route takes and answers: a gem's config, a connection and the rest."""
    return _bare(app.openapi()["components"]["schemas"])


def contract() -> dict[str, Any]:
    return {
        "routes": _routes(),
        "bodies": _bodies(),
        "frames": _frames(),
        "log_kinds": _log_kinds(),
    }


def _literals(schema: Any) -> set[str]:
    """Every `const` and `enum` value in a schema: a frame's `type` among them."""
    found: set[str] = set()
    if isinstance(schema, dict):
        if isinstance(schema.get("const"), str):
            found.add(schema["const"])
        found |= {value for value in schema.get("enum", []) if isinstance(value, str)}
        for value in schema.values():
            found |= _literals(value)
    elif isinstance(schema, list):
        for value in schema:
            found |= _literals(value)
    return found


def _frame_types() -> set[str]:
    """Every frame `type` on the link. A call's events are sent with `call.` before them."""
    found: set[str] = set()
    for name, model in vars(LinkModels.V1.Input).items() | vars(LinkModels.V1.Output).items():
        if isinstance(model, type) and issubclass(model, BaseModel) and name != "Frame":
            found |= set(get_args(model.model_fields["type"].annotation))
    found |= set(get_args(ChatEvent.model_fields["type"].annotation))
    found |= {f"call.{kind}" for kind in get_args(VoiceEvent.model_fields["type"].annotation)}
    return found


def _section(doc: str, heading: str) -> str:
    match = re.search(rf"^## {re.escape(heading)}.*?(?=^## |\Z)", doc, re.M | re.S)
    assert match, f"docs/chat-contract.md has no section '## {heading}'"
    return match.group(0)


def test_the_contract_is_what_it_was() -> None:
    kept = json.loads(_SNAPSHOT.read_text())
    now = contract()
    changed = sorted(key for key in now if now[key] != kept.get(key))
    assert not changed, (
        f"The contract changed ({', '.join(changed)}). If you meant it: run "
        "`uv run python -m tests.test_contract --write`, write 'Contract change:' and what "
        "changed in the commit, update docs/chat-contract.md, and name the app's pull "
        "request that follows it. If you did not, undo the change."
    )


def test_every_route_is_in_the_contract_doc() -> None:
    doc = re.sub(r"\{[^}]*\}", "{}", _CONTRACT_DOC.read_text())
    missing = [
        route
        for route in _routes()
        if re.sub(r"\{[^}]*\}", "{}", route.split(" ", 1)[1]) not in doc
    ]
    assert not missing, f"say what these routes do in docs/chat-contract.md: {missing}"


def test_every_frame_type_is_in_the_contract_doc() -> None:
    doc = _CONTRACT_DOC.read_text()
    missing = sorted(kind for kind in _frame_types() if f"`{kind}`" not in doc)
    assert not missing, f"say what these frames are in docs/chat-contract.md: {missing}"


def test_every_log_kind_is_in_the_log_section_of_the_contract_doc() -> None:
    section = _section(_CONTRACT_DOC.read_text(), "A gem's log")
    missing = [kind for kind in _log_kinds() if f"`{kind}`" not in section]
    assert not missing, (
        f"""say what these log entries hold in docs/chat-contract.md ("A gem's log"): """
        f"{missing}"
    )


def test_the_headings_the_app_cites_are_kept() -> None:
    doc = _CONTRACT_DOC.read_text()
    for heading in _CITED_HEADINGS:
        _section(doc, heading)


def test_every_link_and_repo_path_in_the_docs_exists() -> None:
    """A relative link, or a path of this repo in backticks, in any doc, leads somewhere."""
    docs = [_ROOT / "AGENTS.md", _ROOT / "README.md", *sorted((_ROOT / "docs").glob("*.md"))]
    broken: list[str] = []
    for doc in docs:
        text = doc.read_text()
        links = re.findall(r"\]\((?!https?:|#|mailto:)([^)#\s]+)", text)
        paths = re.findall(r"`((?:app|tests|docs|scripts)/[\w./-]+)`", text)
        for target in links:
            if not (doc.parent / target).exists():
                broken.append(f"{doc.relative_to(_ROOT)}: link {target}")
        for target in paths:
            if not (_ROOT / target.rstrip("/.")).exists():
                broken.append(f"{doc.relative_to(_ROOT)}: `{target}`")
    assert not broken, f"these lead nowhere: {broken}"


def test_every_doc_the_code_points_at_exists() -> None:
    """A comment or message in code that names a doc names one that is there."""
    broken = [
        f"{path.relative_to(_ROOT)}: {target}"
        for folder in ("app", "scripts", "tests")
        for path in sorted((_ROOT / folder).rglob("*.py"))
        for target in re.findall(r"\b(docs/[\w.-]+\.md|AGENTS\.md|README\.md)", path.read_text())
        if not (_ROOT / target).exists()
    ]
    assert not broken, f"these point at a doc that is not there: {broken}"


if __name__ == "__main__":
    if sys.argv[1:] != ["--write"]:
        sys.exit("usage: uv run python -m tests.test_contract --write")
    _SNAPSHOT.write_text(json.dumps(contract(), indent=1, sort_keys=True) + "\n")
    print(f"wrote {_SNAPSHOT.relative_to(_ROOT)}")
