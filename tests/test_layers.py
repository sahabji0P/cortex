"""The layers import one way, and only adapters reach an outside service.

    config ← core ← adapters ← entities ← routers ← main

A module may import its own layer and those to its left, never one to its right. An SDK
that calls an outside service is imported only in `app/adapters`.
"""

import ast
from pathlib import Path

import pytest

_APP = Path(__file__).resolve().parent.parent / "app"
_LAYERS = ("config", "core", "adapters", "entities", "routers", "main")
# Packages that call an outside service. `bson` and `pydantic_mongo` are only types.
_SDKS = frozenset({"openai", "anthropic", "cartesia", "mcp", "pymongo", "parallel", "httpx"})


def _layer(module: str) -> str | None:
    """The layer of `app.x.y`, or None for `app` itself."""
    parts = module.split(".")
    return parts[1] if len(parts) > 1 and parts[1] in _LAYERS else None


def _module(path: Path) -> str:
    relative = path.relative_to(_APP.parent).with_suffix("")
    parts = relative.parts[:-1] if relative.name == "__init__" else relative.parts
    return ".".join(parts)


def _imports(path: Path) -> list[tuple[int, str]]:
    """Every module this file imports, with its line, `TYPE_CHECKING` imports among them."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(path.read_text(), str(path))):
        if isinstance(node, ast.Import):
            found += [(node.lineno, alias.name) for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.append((node.lineno, node.module))
            # `from app import routers` names a layer in the alias, not the module.
            if node.module == "app":
                found += [(node.lineno, f"app.{alias.name}") for alias in node.names]
    return found


_FILES = sorted(_APP.rglob("*.py"))


@pytest.mark.parametrize("path", _FILES, ids=lambda p: str(p.relative_to(_APP.parent)))
def test_a_module_imports_only_its_own_layer_and_those_below(path: Path) -> None:
    here = _layer(_module(path))
    if here is None:
        return
    wrong = [
        f"line {line}: {module} ({_layer(module)})"
        for line, module in _imports(path)
        if module.startswith("app.")
        and (there := _layer(module)) is not None
        and _LAYERS.index(there) > _LAYERS.index(here)
    ]
    assert not wrong, f"{here} may not import a layer above it: {wrong}"


@pytest.mark.parametrize("path", _FILES, ids=lambda p: str(p.relative_to(_APP.parent)))
def test_only_an_adapter_imports_an_sdk(path: Path) -> None:
    if _layer(_module(path)) == "adapters":
        return
    wrong = [
        f"line {line}: {module}" for line, module in _imports(path) if module.split(".")[0] in _SDKS
    ]
    assert not wrong, f"call an outside service through an adapter, not its SDK: {wrong}"
