"""There is one Dockerfile for each service. They may differ in what they start, not in how
they are built, so that a fix in one is not forgotten in the others."""

from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
FILES = sorted((ROOT / "docker").glob("*.Dockerfile"))


def name(path: Path) -> str:
    return path.name.removesuffix(".Dockerfile")


def test_every_service_has_a_dockerfile():
    workers = {path.stem for path in (ROOT / "app/workers").glob("*.py")} - {"__init__", "runtime"}
    assert {name(path) for path in FILES} == workers | {"api"}


@pytest.mark.parametrize("path", FILES, ids=name)
def test_dockerfile(path):
    lines = path.read_text().splitlines()
    assert sum(line.startswith("FROM ") for line in lines) == 2, "build and final stage"
    assert "USER 10001" in lines
    if name(path) != "api":
        assert lines[-1] == f'CMD ["python", "-m", "app.workers.{name(path)}"]'
        # Everything between the two comment lines at the top and the command.
        assert lines[2:-1] == (ROOT / "docker/relay.Dockerfile").read_text().splitlines()[2:-1]
