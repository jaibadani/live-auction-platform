"""The modules in app/services may only use each other in the ways listed here, and only
through what a module exports. Breaking a rule should be a decision, not an accident."""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2] / "app"
SHARED = {"errors", "pagination", "replies", "idempotency", "outbox", "live"}
MAY_USE = {
    "accounts": set(),
    "catalog": set(),
    "bidding": set(),
    "auctions": {"bidding", "catalog"},
    "escrow": {"accounts", "auctions"},
    "notifications": set(),
    "demo": {"accounts", "auctions", "catalog"},
    "search": set(),
}


def imports(path: Path) -> set[str]:
    """Full names, so `from app.services import x` gives app.services.x."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            found |= {f"{node.module}.{alias.name}" for alias in node.names}
    return found


def files(folder: str) -> list[Path]:
    return sorted((ROOT / folder).rglob("*.py"))


def module_of(path: Path) -> str:
    return path.relative_to(ROOT / "services").parts[0].removesuffix(".py")


def test_every_module_is_listed():
    modules = {module_of(path) for path in files("services")} - SHARED - {"__init__"}
    assert modules == set(MAY_USE)


@pytest.mark.parametrize("path", files("services"), ids=lambda p: str(p.relative_to(ROOT)))
def test_modules_use_only_what_they_may(path):
    me = module_of(path)
    for name in imports(path):
        if not name.startswith("app.services."):
            continue
        used, *rest = name.split(".")[2:]
        if used == me or used in SHARED:
            continue
        assert me not in SHARED, f"shared code must not depend on {used}"
        assert used in MAY_USE.get(me, set()), f"{me} must not use {used}"
        assert len(rest) <= 1, f"{me} must use {used} through its package, not {name}"


@pytest.mark.parametrize("path", files("domain"), ids=lambda p: p.name)
def test_domain_is_pure(path):
    allowed = ("app.domain.", "dataclasses.", "datetime.", "enum.", "uuid.", "collections.")
    assert not [name for name in imports(path) if not name.startswith(allowed)]


@pytest.mark.parametrize("folder", ["services", "infra", "domain"])
def test_layers_point_downwards(folder):
    above = {"domain": ("api", "services", "infra", "workers")}.get(folder, ("api", "workers"))
    above += ("services",) if folder == "infra" else ()
    for path in files(folder):
        for name in imports(path):
            assert not name.startswith(tuple(f"app.{layer}" for layer in above)), path
