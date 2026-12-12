"""Tests for the six scored criteria promoted from GA launches, the new
detection checks, the UNDETERMINED fallback, and the regional rule."""

import boto3
import pytest
import yaml
from botocore.exceptions import ClientError
from pathlib import Path

from dafm import collector
from dafm.criteria_registry import CRITERIA_REGISTRY, get_criterion
from dafm.models import RelevanceConfig, RelevanceStatus
from dafm.pillar_assessors import p1, p2, p3, p5, p6, p7
from dafm.relevance_engine import regional
from dafm.relevance_engine.regional import regional_exclusion_reason

ROOT = Path(__file__).resolve().parent.parent
NEW_KEYS = ["P1.22", "P1.23", "P2.18", "P5.18", "P7.16"]

EXPECTED_TAGS = {
    "P1.22": (["interoperable", "relevance"], "coverage_vs_precision", "low", "low", "medium", []),
    "P1.23": (["interoperable", "open_framework"], "portable_vs_maturity", "medium", "medium", "medium", []),
    "P2.18": (["relevance", "ai_only"], "coverage_vs_precision", "low", "medium", "high", []),
    "P5.18": (["fine_grained_access_control", "governance"], "centralization_vs_federation",
              "medium", "medium", "high", ["SOC2", "HIPAA", "FINRA", "GDPR"]),
    "P7.16": (["current", "interoperable", "open_framework"], "freshness_vs_cost",
              "medium", "low", "high", ["SOC2"]),
}


def _denied():
    return ClientError({"Error": {"Code": "AccessDeniedException", "Message": "denied"}}, "Op")


class _Stub:
    """Client stub: every method call raises, or returns a canned response."""

    def __init__(self, responses=None, raises=None):
        self._responses = responses or {}
        self._raises = raises

    def __getattr__(self, name):
        def call(*args, **kwargs):
            if name in self._responses:
                value = self._responses[name]
                if isinstance(value, Exception):
                    raise value
                return value
            if self._raises is not None:
                raise self._raises
            raise _denied()
        return call


def _by_index(result, index):
    return next(c for c in result["criteria"] if c["index"] == index)


@pytest.fixture(autouse=True)
def _fresh_run_cache():
    from dafm.pillar_assessors._common import reset_run_cache
    reset_run_cache()
    yield
    reset_run_cache()


class TestNewCriteriaExist:
    @pytest.mark.parametrize("key", NEW_KEYS)
    def test_registered_with_expected_tags(self, key):
        pillar, index = key.split(".")
        c = get_criterion(pillar, int(index))
        assert c is not None and c.description
        vectors, tension, cost, overhead, severity, compliance = EXPECTED_TAGS[key]
        assert (c.vectors, c.tension, c.cost, c.operational_overhead, c.severity, c.compliance) == (
            vectors, tension, cost, overhead, severity, compliance)

    def test_service_lists(self):
        assert get_criterion("P5", 18).services == ["lakeformation", "iam", "glue", "redshift"]
        assert get_criterion("P7", 16).services == ["rds"]

    def test_total_is_original_plus_six(self):
        assert len(CRITERIA_REGISTRY) == 142 + 5 + 1

    def test_p2_19_is_scored(self):
        assert get_criterion("P2", 19).name == "Managed context graph for agents"

    def test_tag_file_entries_exist_for_new_keys(self):
        tags = yaml.safe_load((ROOT / "dafm_config" / "criteria_tags.yaml").read_text())
        assert all(k in tags for k in NEW_KEYS)


class TestSdkOperationsExist:
    """Every API the new checks call must exist in the installed botocore."""

    @pytest.mark.parametrize("service,operation", [
        ("glue", "GetCatalogs"),
        ("glue", "GetGlueIdentityCenterConfiguration"),
        ("lakeformation", "DescribeLakeFormationIdentityCenterConfiguration"),
        ("rds", "DescribeDBClusters"),
        ("glue", "GetCatalogDiscovery"),
        ("glue", "SearchAssets"),
        ("athena", "ListSystemTableStatuses"),
        ("emr", "GetSystemTablesConfiguration"),
    ])
    def test_operation_in_installed_sdk(self, service, operation):
        client = boto3.client(service, region_name="us-east-1",
                              aws_access_key_id="x", aws_secret_access_key="x")
        assert operation in client.meta.service_model.operation_names

    def test_role_template_grants_the_new_read_actions(self):
        template = (ROOT / "dafm" / "role_provisioner" / "cfn_template.yaml").read_text()
        for action in ("glue:GetCatalogs", "glue:GetGlueIdentityCenterConfiguration",
                       "lakeformation:DescribeLakeFormationIdentityCenterConfiguration"):
            assert f'"{action}"' in template


class TestAccessDeniedIsUndetermined:
    def test_p1_p5_p7_new_checks(self, monkeypatch):
        for module in (p1, p5, p7):
            monkeypatch.setattr(module, "get_client", lambda svc, region: _Stub())
        r1, r5, r7 = p1.assess_p1("us-east-1"), p5.assess_p5("us-east-1"), p7.assess_p7("us-east-1")
        for result, index in ((r1, 23), (r5, 18), (r7, 16)):
            c = _by_index(result, index)
            assert c["undetermined"] is True and c["met"] is False

    def test_denied_detection_checks_name_the_operation(self, monkeypatch):
        for module in (p1, p2):
            monkeypatch.setattr(module, "get_client", lambda svc, region: _Stub())
        r1, r2 = p1.assess_p1("us-east-1"), p2.assess_p2("us-east-1")
        for result, index, operation in ((r1, 22, "GetCatalogDiscovery"),
                                         (r2, 18, "GetCatalogDiscovery")):
            c = _by_index(result, index)
            assert c["undetermined"] is True
            text = c["evidence"]["description"]
            assert operation in text and "AccessDeniedException" in text

    def test_upgraded_checks_fall_back_to_undetermined(self, monkeypatch):
        for module in (p3, p6):
            monkeypatch.setattr(module, "get_client", lambda svc, region: _Stub())
        r3, r6 = p3.assess_p3("us-east-1"), p6.assess_p6("us-east-1")
        for result, indexes in ((r3, (3, 6, 7)), (r6, (6, 8))):
            for i in indexes:
                assert _by_index(result, i)["undetermined"] is True


class TestDetectionPositiveCases:
    def test_p1_23_passes_with_external_federated_catalog(self, monkeypatch):
        catalogs = {"CatalogList": [
            {"Name": "ext", "FederatedCatalog": {"Identifier": "x", "ConnectionName": "my-conn"}},
            {"Name": "s3t", "FederatedCatalog": {"Identifier": "arn:aws:s3tables:x", "ConnectionName": "aws:s3tables"}},
        ]}
        monkeypatch.setattr(p1, "get_client", lambda svc, region: _Stub({"get_catalogs": catalogs}))
        c = _by_index(p1.assess_p1("us-east-1"), 23)
        assert c["met"] is True and "undetermined" not in c
        assert "1" in c["evidence"]["description"]

    def test_p5_18_passes_when_identity_center_configured(self, monkeypatch):
        stub = _Stub({"describe_lake_formation_identity_center_configuration": {"InstanceArn": "arn"}})
        monkeypatch.setattr(p5, "get_client", lambda svc, region: stub)
        c = _by_index(p5.assess_p5("us-east-1"), 18)
        assert c["met"] is True and "undetermined" not in c

    def test_p7_16_passes_on_supported_version_and_says_enablement_unknown(self, monkeypatch):
        clusters = {"DBClusters": [{"EngineVersion": "17.11"}, {"EngineVersion": "16.4"}]}
        monkeypatch.setattr(p7, "get_client", lambda svc, region: _Stub({"describe_db_clusters": clusters}))
        c = _by_index(p7.assess_p7("us-east-1"), 16)
        assert c["met"] is True
        assert "not visible through the API" in c["evidence"]["description"]

    def test_p7_16_fails_cleanly_on_old_versions(self, monkeypatch):
        clusters = {"DBClusters": [{"EngineVersion": "17.10"}, {"EngineVersion": "18.5"}]}
        monkeypatch.setattr(p7, "get_client", lambda svc, region: _Stub({"describe_db_clusters": clusters}))
        c = _by_index(p7.assess_p7("us-east-1"), 16)
        assert c["met"] is False and "undetermined" not in c

    @pytest.mark.parametrize("version,expected", [
        ("17.10", False), ("17.11", True), ("18.5", False), ("18.6", True),
        ("19.0", True), ("16.9", False), ("bad", False), (None, False),
    ])
    def test_version_rule(self, version, expected):
        assert p7.aurora_pg_supports_embedded_duckdb(version) is expected


class TestUndeterminedReachesResults:
    def test_full_pipeline_records_undetermined_status(self, monkeypatch):
        monkeypatch.setattr(collector, "run_probes", lambda region, profile_name=None: [])
        assessor_results = {"P1": {"criteria": [
            {"index": 22, "met": False, "undetermined": True,
             "evidence": {"description": "installed SDK lacks an API to detect x"}}]}}
        monkeypatch.setattr("dafm.pillar_assessors.run_pillar_assessors",
                            lambda region, profile_name=None: assessor_results)
        results = collector._run_full_pipeline("us-east-1")
        r = next(x for x in results if (x.pillar, x.index) == ("P1", 22))
        assert r.relevance_status == RelevanceStatus.UNDETERMINED
        assert r.confidence_reduced is True and r.score == 0.0


class TestRegionalRule:
    """The regional rule mechanism, exercised with an inline mapping.

    No shipped criterion is Region-restricted, so the tests write a temporary
    mapping file and point the loader at it. P7.16 stands in as the restricted
    criterion.
    """

    KEY = ("P7", 16)

    @pytest.fixture
    def region_map(self, monkeypatch, tmp_path):
        path = tmp_path / "regional_availability.yaml"
        path.write_text(yaml.safe_dump({"P7.16": ["us-east-1", "us-west-2"]}))
        monkeypatch.setattr(regional, "_candidate_paths", lambda: [path])
        regional.load_regional_availability.cache_clear()
        yield
        regional.load_regional_availability.cache_clear()

    def _config(self):
        return RelevanceConfig(services={}, criteria_relevance={}, generated_at="2026-12-01")

    def _pick(self, results):
        return next(x for x in results if (x.pillar, x.index) == self.KEY)

    def test_not_applicable_outside_listed_regions(self, region_map):
        r = self._pick(collector._run_config_mode(self._config(), "ap-south-1"))
        assert r.relevance_status == RelevanceStatus.NOT_APPLICABLE
        assert r.exclusion_reason == "capability not available in ap-south-1"

    @pytest.mark.parametrize("region", ["us-east-1", "us-west-2"])
    def test_relevant_inside_listed_regions(self, region_map, region):
        r = self._pick(collector._run_config_mode(self._config(), region))
        assert r.relevance_status == RelevanceStatus.RELEVANT

    def test_full_pipeline_applies_rule(self, region_map, monkeypatch):
        monkeypatch.setattr(collector, "run_probes", lambda region, profile_name=None: [])
        monkeypatch.setattr("dafm.pillar_assessors.run_pillar_assessors",
                            lambda region, profile_name=None: {})
        r = self._pick(collector._run_full_pipeline("ap-south-1"))
        assert r.relevance_status == RelevanceStatus.NOT_APPLICABLE

    def test_criteria_without_entry_are_unaffected(self, region_map):
        assert regional_exclusion_reason("P1.1", "ap-south-1") is None
        results = collector._run_config_mode(self._config(), "ap-south-1")
        others = [x for x in results if (x.pillar, x.index) != self.KEY]
        assert all(x.relevance_status == RelevanceStatus.RELEVANT for x in others)

    def test_no_region_means_no_exclusion(self, region_map):
        assert regional_exclusion_reason("P7.16", None) is None

    def test_missing_file_fails_soft(self, monkeypatch):
        monkeypatch.setattr(regional, "_candidate_paths", lambda: [Path("/nonexistent/x.yaml")])
        regional.load_regional_availability.cache_clear()
        try:
            assert regional.load_regional_availability() == {}
            assert regional_exclusion_reason("P7.16", "ap-south-1") is None
        finally:
            regional.load_regional_availability.cache_clear()

    def test_shipped_file_maps_only_aws_context(self):
        data = yaml.safe_load((ROOT / "dafm_config" / "regional_availability.yaml").read_text())
        assert data == {"P2.19": ["us-east-1", "us-west-2", "eu-west-1"]}
        regional.load_regional_availability.cache_clear()
        assert regional.load_regional_availability() == data
