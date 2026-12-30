"""Dashboards and alerts are of no use if they ask for a metric that does not exist."""

import json
import re
from pathlib import Path

import pytest
import yaml
from prometheus_client import REGISTRY

from app.infra import metrics

ROOT = Path(__file__).parents[2]
DASHBOARD = json.loads((ROOT / "observability/grafana/dashboards/auction.json").read_text())
RULES = [
    rule
    for group in yaml.safe_load((ROOT / "observability/rules.yml").read_text())["groups"]
    for rule in group["rules"]
]
QUERIES = [t["expr"] for panel in DASHBOARD["panels"] for t in panel.get("targets", [])]
QUERIES += [rule["expr"] for rule in RULES]


@pytest.mark.parametrize("query", QUERIES)
def test_queries_use_metrics_that_exist(query):
    names = {
        name for family in REGISTRY.collect() for name in [family.name, f"{family.name}_total"]
    }
    names |= {f"{metrics.BID_SECONDS._name}_{part}" for part in ("bucket", "count", "sum")}
    names |= {f"{metrics.BROADCAST_SECONDS._name}_{part}" for part in ("bucket", "count", "sum")}
    used = re.findall(r"\bauction_\w+", query)
    assert set(used) <= names
    recorded = {rule["record"] for rule in RULES if "record" in rule}
    assert set(re.findall(r"auction:\w+:\w+", query)) <= recorded


def test_alerts_lead_to_the_runbook():
    sections = {
        re.sub(r"[^a-z0-9 ]", "", line.strip("# \n").lower()).replace(" ", "-")
        for line in (ROOT / "docs/runbook.md").read_text().splitlines()
        if line.startswith("#")
    }
    for rule in RULES:
        if "alert" in rule:
            file, _, section = rule["annotations"]["runbook"].partition("#")
            assert file == "docs/runbook.md"
            assert not section or section in sections, section
