"""The manifests fit the images and keep to the rules for safe pods."""

from pathlib import Path

import pytest
import yaml

from app.infra import kafka

ROOT = Path(__file__).parents[2]
DOCS = [d for f in sorted((ROOT / "k8s").glob("*.yaml")) for d in yaml.safe_load_all(f.open()) if d]
PODS = [d for d in DOCS if d["kind"] in ("Deployment", "Job")]
SCALERS = list(yaml.safe_load_all((ROOT / "k8s/autoscaling/keda.yaml").open()))


def name(doc) -> str:
    return doc["metadata"]["name"]


def container(doc):
    (found,) = doc["spec"]["template"]["spec"]["containers"]
    return found


def test_every_image_is_used():
    built = {f"auction-{p.name.split('.')[0]}" for p in (ROOT / "docker").glob("*.Dockerfile")}
    assert {container(doc)["image"].split(":")[0] for doc in PODS} == built


@pytest.mark.parametrize("doc", PODS, ids=name)
def test_pods_are_locked_down(doc):
    pod, box = doc["spec"]["template"]["spec"], container(doc)
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["automountServiceAccountToken"] is False
    assert box["securityContext"]["readOnlyRootFilesystem"] is True
    assert box["securityContext"]["allowPrivilegeEscalation"] is False
    assert box["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    assert box["resources"]["limits"]["memory"]


@pytest.mark.parametrize("doc", [d for d in PODS if d["kind"] == "Deployment"], ids=name)
def test_a_stuck_pod_is_restarted(doc):
    box = container(doc)
    ports = {port["name"] for port in box["ports"]}
    assert box["livenessProbe"]["httpGet"]["port"] in ports


@pytest.mark.parametrize("scaler", SCALERS, ids=name)
def test_scaling_follows_the_lag_up_to_the_partitions(scaler):
    spec = scaler["spec"]
    assert spec["scaleTargetRef"]["name"] in {name(doc) for doc in PODS}
    assert spec["maxReplicaCount"] == kafka.PARTITIONS
    assert [trigger["type"] for trigger in spec["triggers"]] == ["kafka"]


def test_a_scaled_deployment_does_not_set_its_own_number():
    """Otherwise every `kubectl apply` would undo the scaling."""
    scaled = {s["spec"]["scaleTargetRef"]["name"] for s in SCALERS} | {
        d["spec"]["scaleTargetRef"]["name"] for d in DOCS if d["kind"] == "HorizontalPodAutoscaler"
    }
    assert not [name(d) for d in PODS if name(d) in scaled and "replicas" in d["spec"]]
