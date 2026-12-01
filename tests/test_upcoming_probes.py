"""Conformance tests for advisory (not yet GA) probes in
dafm_config/upcoming_probes.yaml. These probes are not scored and must not
enter CRITERIA_REGISTRY until promoted."""

from datetime import date

from dafm.criteria_registry import CRITERIA_REGISTRY, PILLAR_NAMES
from dafm.taxonomy_loader import load_taxonomy, load_upcoming_probes

REQUIRED_FIELDS = {
    "pillar", "name", "question", "services", "vectors", "tension", "cost",
    "operational_overhead", "severity", "compliance", "launch_status",
    "launch_date", "source_launch", "note",
}
LEVELS = {"low", "medium", "high"}
# A plain "ga" entry is not allowed: it must be promoted into the registry instead.
LAUNCH_STATUSES = {"unreleased", "beta", "preview", "ga_pending_detection"}
EXPECTED_REGISTRY_SIZE = 147  # 142 original criteria + 5 promoted launches
PROMOTED_IDS = {"U1", "U2", "U4", "U5", "U8", "U9", "U10", "U11", "U12", "U13"}


def test_probes_load():
    assert set(load_upcoming_probes()) == {"U3", "U6", "U7"}


def test_promoted_ids_are_gone():
    assert PROMOTED_IDS.isdisjoint(load_upcoming_probes())


def test_remaining_probes_stay_advisory():
    probes = load_upcoming_probes()
    assert probes["U3"]["launch_status"] == "preview"
    assert probes["U7"]["launch_status"] == "unreleased"


def test_every_entry_has_all_fields():
    for key, entry in load_upcoming_probes().items():
        assert set(entry) == REQUIRED_FIELDS, key


def test_values_are_in_taxonomy_sets():
    taxonomy = load_taxonomy()
    vectors = set(taxonomy["readiness_vectors"])
    tensions = set(taxonomy["tensions"])
    frameworks = set(taxonomy["compliance_frameworks"]["catalog"])
    for key, e in load_upcoming_probes().items():
        assert e["pillar"] in PILLAR_NAMES, key
        assert e["vectors"] and set(e["vectors"]) <= vectors, key
        assert e["tension"] in tensions, key
        assert set(e["compliance"]) <= frameworks, key
        assert e["cost"] in LEVELS, key
        assert e["operational_overhead"] in LEVELS, key
        assert e["severity"] in LEVELS, key


def test_launch_status_and_date():
    for key, e in load_upcoming_probes().items():
        assert e["launch_status"] in LAUNCH_STATUSES, key
        assert isinstance(e["launch_date"], str), key
        date.fromisoformat(e["launch_date"])


def test_no_entry_is_ga():
    ga = [k for k, e in load_upcoming_probes().items() if e["launch_status"] == "ga"]
    assert ga == [], f"promote GA entries into the registry: {ga}"


def test_ids_do_not_collide_with_registry_keys():
    registry_keys = {f"{c.pillar}.{c.index}" for c in CRITERIA_REGISTRY}
    assert set(load_upcoming_probes()).isdisjoint(registry_keys)


def test_registry_size_unchanged():
    assert len(CRITERIA_REGISTRY) == EXPECTED_REGISTRY_SIZE


def test_plain_ga_is_rejected_as_a_status():
    assert "ga" not in LAUNCH_STATUSES


def test_u6_is_generally_available_but_pending_detection():
    u6 = load_upcoming_probes()["U6"]
    assert u6["launch_status"] == "ga_pending_detection"
    assert u6["pillar"] == "P2"
    assert u6["name"] == "Managed context service for agents"
    assert "IAM action" in u6["note"]
    assert "Service Authorization Reference" in u6["note"]
    assert "ListAgentContexts" in u6["note"]


def test_u6_is_not_a_scored_criterion():
    assert all(not (c.pillar == "P2" and c.index == 19) for c in CRITERIA_REGISTRY)
