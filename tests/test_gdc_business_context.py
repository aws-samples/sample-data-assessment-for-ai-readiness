"""Glue Data Catalog business context for P2.1 to P2.4, the P4.18 second path, and recommendation order."""

import datetime as dt
from pathlib import Path

import boto3
import pytest
import yaml

from dafm.pillar_assessors import launch_signals as ls
from dafm.pillar_assessors import p2, p4
from dafm.pillar_assessors._common import reset_run_cache

from tests.test_detection_checks import _Stub, _crit, _router

ROOT = Path(__file__).resolve().parent.parent
NOW = dt.datetime(2026, 12, 11, tzinfo=dt.timezone.utc)


@pytest.fixture(autouse=True)
def _fresh_run_cache():
    reset_run_cache()
    yield
    reset_run_cache()


def _glue(glossaries=None, terms=None, assets=None, details=None, search_error=False):
    """Stub Glue client. details maps asset id to the GlossaryTerms list GetAsset returns."""
    class G(_Stub):
        def __getattr__(self, name):
            if name == "get_asset":
                def call(**kw):
                    self.calls.setdefault(name, []).append(kw)
                    return {"Id": kw["Identifier"], "GlossaryTerms": (details or {}).get(kw["Identifier"], [])}
                return call
            if name == "list_glossary_terms":
                def call(**kw):
                    self.calls.setdefault(name, []).append(kw)
                    return {"Items": (terms or {}).get(kw["GlossaryIdentifier"], [])}
                return call
            return super().__getattr__(name)
    responses = {}
    if glossaries is not None:
        responses["list_glossaries"] = {"Items": glossaries}
    if assets is not None and not search_error:
        responses["search_assets"] = {"Items": assets}
    return G(responses)


def _gl(id_, days_ago=400):
    return {"Id": id_, "Name": id_, "UpdatedAt": NOW - dt.timedelta(days=days_ago)}


def _term(id_, days_ago=400):
    return {"Id": id_, "Name": id_, "UpdatedAt": NOW - dt.timedelta(days=days_ago)}


class TestGdcContextSignal:
    def test_glossary_with_terms_is_present(self):
        g = _glue([_gl("g1")], {"g1": [_term("t1")]}, [], {})
        c = ls.gdc_business_context(lambda s, r: g, "us-east-1", now=NOW)
        assert c.present and c.glossaries == 1 and c.terms == 1 and not c.fresh

    def test_empty_glossary_is_absent(self):
        g = _glue([_gl("g1")], {"g1": []}, [], {})
        assert ls.gdc_business_context(lambda s, r: g, "us-east-1", now=NOW).state == ls.ABSENT

    def test_recent_update_is_fresh(self):
        g = _glue([_gl("g1")], {"g1": [_term("t1", days_ago=10)]}, [], {})
        assert ls.gdc_business_context(lambda s, r: g, "us-east-1", now=NOW).fresh

    def test_denied_is_unknown_and_names_the_call(self):
        c = ls.gdc_business_context(lambda s, r: _Stub(), "us-east-1", now=NOW)
        assert c.state == ls.UNKNOWN and "ListGlossaries" in c.detail and "AccessDeniedException" in c.detail

    def test_asset_sample_is_bounded(self):
        assets = [{"Id": f"a{i}"} for i in range(25)]
        g = _glue([_gl("g1")], {"g1": [_term("t1")]}, assets, {})
        ls.gdc_business_context(lambda s, r: g, "us-east-1", now=NOW)
        assert len(g.calls["get_asset"]) == ls._ASSET_DETAIL
        assert g.calls["search_assets"][0] == {"MaxResults": ls._ASSET_SAMPLE}

    def test_search_failure_keeps_glossary_result(self):
        g = _glue([_gl("g1")], {"g1": [_term("t1")]}, assets=[], search_error=True)
        c = ls.gdc_business_context(lambda s, r: g, "us-east-1", now=NOW)
        assert c.present and c.sampled == 0 and "SearchAssets failed" in c.detail


class TestP2GlossaryCriteria:
    def _p2(self, monkeypatch, glue):
        _router(monkeypatch, p2, glue=glue)
        return p2.assess_p2("us-east-1")

    def test_glossary_passes_p2_1_only_when_nothing_is_linked(self, monkeypatch):
        r = self._p2(monkeypatch, _glue([_gl("g1")], {"g1": [_term("t1")]}, [], {}))
        assert _crit(r, 1)["met"] is True
        assert _crit(r, 2)["met"] is False and _crit(r, 3)["met"] is False and _crit(r, 4)["met"] is False

    def test_linked_terms_pass_p2_2(self, monkeypatch):
        assets = [{"Id": "a1"}]
        r = self._p2(monkeypatch, _glue([_gl("g1")], {"g1": [_term("t1")]}, assets, {"a1": [{"Id": "t1"}]}))
        assert _crit(r, 2)["met"] is True and _crit(r, 3)["met"] is False  # sample under 5

    def test_coverage_needs_five_assets_and_more_than_half(self, monkeypatch):
        assets = [{"Id": f"a{i}"} for i in range(6)]
        details = {f"a{i}": [{"Id": "t1"}] for i in range(4)}
        r = self._p2(monkeypatch, _glue([_gl("g1")], {"g1": [_term("t1")]}, assets, details))
        c = _crit(r, 3)
        assert c["met"] is True and "not the critical assets" in c["evidence"]["description"]

    def test_exactly_half_is_not_over_half(self, monkeypatch):
        assets = [{"Id": f"a{i}"} for i in range(6)]
        details = {f"a{i}": [{"Id": "t1"}] for i in range(3)}
        r = self._p2(monkeypatch, _glue([_gl("g1")], {"g1": [_term("t1")]}, assets, details))
        assert _crit(r, 3)["met"] is False

    def test_fresh_glossary_passes_p2_4(self, monkeypatch):
        now = dt.datetime.now(dt.timezone.utc)
        glossary = {"Id": "g1", "Name": "g1", "UpdatedAt": now - dt.timedelta(days=5)}
        term = {"Id": "t1", "Name": "t1", "UpdatedAt": now - dt.timedelta(days=5)}
        r = self._p2(monkeypatch, _glue([glossary], {"g1": [term]}, [], {}))
        assert _crit(r, 4)["met"] is True

    def test_denied_leaves_the_original_result_and_names_the_cause(self, monkeypatch):
        r = self._p2(monkeypatch, _Stub())
        for index in (1, 2, 3, 4):
            c = _crit(r, index)
            assert c["met"] is False and "undetermined" not in c, index
        assert "ListGlossaries failed: AccessDeniedException" in _crit(r, 1)["evidence"]["description"]


class TestP418:
    def test_online_evaluation_passes_without_model_monitor(self, monkeypatch):
        evals = _Stub({"list_online_evaluation_configs": {"onlineEvaluationConfigs": [{"id": "o"}]}})
        _router(monkeypatch, p4, **{"bedrock-agentcore-control": evals})
        c = _crit(p4.assess_p4("us-east-1"), 18)
        assert c["met"] is True and "in maintenance" in c["evidence"]["description"]

    def test_model_monitor_still_passes(self, monkeypatch):
        sm = _Stub({"list_monitoring_schedules": {"MonitoringScheduleSummaries": [{"MonitoringScheduleName": "m"}]}})
        _router(monkeypatch, p4, sagemaker=sm)
        assert _crit(p4.assess_p4("us-east-1"), 18)["met"] is True

    def test_neither_fails(self, monkeypatch):
        _router(monkeypatch, p4)
        assert _crit(p4.assess_p4("us-east-1"), 18)["met"] is False


class TestRecommendationsAndTemplate:
    @staticmethod
    def _recs():
        return yaml.safe_load((ROOT / "dafm_config" / "recommendations.yaml").read_text())

    @pytest.mark.parametrize("key,first", [("P1.7", "AWS Glue Data Catalog"), ("P2.1", "AWS Glue Data Catalog"),
                                           ("P3.1", "AWS Glue")])
    def test_glue_comes_first(self, key, first):
        assert self._recs()[key]["aws_solutions"][0]["service"] == first

    def test_no_entry_names_bare_datazone_first(self):
        for key, rec in self._recs().items():
            if rec.get("aws_solutions"):
                assert rec["aws_solutions"][0]["service"] != "Amazon DataZone", key

    @pytest.mark.parametrize("operation", ["ListGlossaries", "ListGlossaryTerms", "GetAsset"])
    def test_operations_exist_and_actions_are_granted(self, operation):
        client = boto3.client("glue", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")
        assert operation in client.meta.service_model.operation_names
        template = (ROOT / "dafm" / "role_provisioner" / "cfn_template.yaml").read_text()
        assert f'"glue:{operation}"' in template
