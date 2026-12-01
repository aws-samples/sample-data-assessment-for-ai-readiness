"""Stubbed-client tests for the detection checks added for AWS Context, catalog
discovery, semantic catalog search, and system tables (P2.19, P1.22, P2.18,
P6.6 and P6.8)."""

import boto3
import pytest
import yaml
from botocore.exceptions import ClientError
from pathlib import Path

from dafm.pillar_assessors import p1, p2, p6
from dafm.pillar_assessors._common import reset_run_cache

ROOT = Path(__file__).resolve().parent.parent
REGION = "us-east-1"


def _denied():
    return ClientError({"Error": {"Code": "AccessDeniedException", "Message": "denied"}}, "Op")


class _Stub:
    """Client stub. Canned responses are keyed by snake_case method name.

    A list value is consumed one item per call. An Exception value is raised.
    Methods with no canned response raise AccessDenied. Calls are counted.
    """

    def __init__(self, responses=None):
        self._responses = {k: (list(v) if isinstance(v, list) else v)
                           for k, v in (responses or {}).items()}
        self.calls = {}

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.setdefault(name, []).append(kwargs)
            if name not in self._responses:
                raise _denied()
            value = self._responses[name]
            if isinstance(value, list):
                value = value.pop(0)
            if isinstance(value, Exception):
                raise value
            return value
        return call


def _router(monkeypatch, module, **clients):
    """Route get_client(service, region) to stubs; other services are denied."""
    monkeypatch.setattr(module, "get_client",
                        lambda svc, region: clients.get(svc, _Stub()))


def _crit(result, index):
    return next(c for c in result["criteria"] if c["index"] == index)


@pytest.fixture(autouse=True)
def _fresh_run_cache():
    reset_run_cache()
    yield
    reset_run_cache()


class TestModelFields:
    """The fields the checks read must exist in the installed service model."""

    @staticmethod
    def _model(service, operation):
        client = boto3.client(service, region_name=REGION,
                              aws_access_key_id="x", aws_secret_access_key="x")
        return client.meta.service_model.operation_model(operation)

    def test_catalog_discovery_fields(self):
        out = self._model("glue", "GetCatalogDiscovery").output_shape
        assert set(out.members["Mode"].enum) == {"OPTED_IN", "OPTED_OUT"}

    def test_search_assets_fields(self):
        op = self._model("glue", "SearchAssets")
        assert op.input_shape.required_members == []
        assert "MaxResults" in op.input_shape.members
        assert "Items" in op.output_shape.members and "NextToken" in op.output_shape.members

    def test_list_agent_contexts_fields(self):
        op = self._model("context", "ListAgentContexts")
        assert "items" in op.output_shape.members and "nextToken" in op.output_shape.members

    def test_athena_system_table_fields(self):
        out = self._model("athena", "ListSystemTableStatuses").output_shape
        assert "Enabled" in out.members["Items"].member.members

    def test_emr_system_table_fields(self):
        out = self._model("emr", "GetSystemTablesConfiguration").output_shape
        tables = out.members["Configurations"].member.members["Tables"].member
        assert "ACTIVE" in tables.members["Status"].enum


class TestP1_22:
    def _run(self, monkeypatch, response):
        glue = _Stub({"get_catalog_discovery": response})
        _router(monkeypatch, p1, glue=glue)
        return _crit(p1.assess_p1(REGION), 22)

    def test_pass_when_opted_in_and_says_proxy(self, monkeypatch):
        c = self._run(monkeypatch, {"Mode": "OPTED_IN"})
        assert c["met"] is True and "undetermined" not in c
        assert "proxy for ingestion" in c["evidence"]["description"]

    def test_fail_when_opted_out(self, monkeypatch):
        c = self._run(monkeypatch, {"Mode": "OPTED_OUT"})
        assert c["met"] is False and "undetermined" not in c

    def test_undetermined_on_access_denied(self, monkeypatch):
        c = self._run(monkeypatch, _denied())
        assert c["undetermined"] is True
        assert "GetCatalogDiscovery" in c["evidence"]["description"]
        assert "AccessDeniedException" in c["evidence"]["description"]


class TestP2_18:
    def _run(self, monkeypatch, discovery, search=None):
        responses = {"get_catalog_discovery": discovery}
        if search is not None:
            responses["search_assets"] = search
        glue = _Stub(responses)
        _router(monkeypatch, p2, glue=glue)
        return _crit(p2.assess_p2(REGION), 18), glue

    def test_pass_when_opted_in_with_an_asset(self, monkeypatch):
        c, glue = self._run(monkeypatch, {"Mode": "OPTED_IN"}, {"Items": [{"Id": "a1"}]})
        assert c["met"] is True and "undetermined" not in c
        assert "not verified" in c["evidence"]["description"]
        assert glue.calls["search_assets"] == [{"MaxResults": 1}]

    def test_fail_when_opted_in_but_no_asset(self, monkeypatch):
        c, _ = self._run(monkeypatch, {"Mode": "OPTED_IN"}, {"Items": []})
        assert c["met"] is False and "undetermined" not in c
        assert "no assets" in c["evidence"]["description"]

    def test_follows_an_empty_page_to_find_an_asset(self, monkeypatch):
        pages = [{"Items": [], "NextToken": "t1"}, {"Items": [{"Id": "a1"}]}]
        c, glue = self._run(monkeypatch, {"Mode": "OPTED_IN"}, pages)
        assert c["met"] is True
        assert glue.calls["search_assets"][1] == {"MaxResults": 1, "NextToken": "t1"}

    def test_fail_when_opted_out_without_searching(self, monkeypatch):
        c, glue = self._run(monkeypatch, {"Mode": "OPTED_OUT"})
        assert c["met"] is False and "undetermined" not in c
        assert "search_assets" not in glue.calls

    def test_undetermined_when_discovery_denied(self, monkeypatch):
        c, _ = self._run(monkeypatch, _denied())
        assert c["undetermined"] is True
        assert "GetCatalogDiscovery" in c["evidence"]["description"]

    def test_undetermined_when_search_denied(self, monkeypatch):
        c, _ = self._run(monkeypatch, {"Mode": "OPTED_IN"}, _denied())
        assert c["undetermined"] is True
        assert "SearchAssets" in c["evidence"]["description"]
        assert "AccessDeniedException" in c["evidence"]["description"]

    def test_discovery_is_fetched_once_for_p1_22_and_p2_18(self, monkeypatch):
        glue = _Stub({"get_catalog_discovery": {"Mode": "OPTED_IN"},
                      "search_assets": {"Items": [{"Id": "a"}]}})
        _router(monkeypatch, p1, glue=glue)
        _router(monkeypatch, p2, glue=glue)
        p1.assess_p1(REGION)
        p2.assess_p2(REGION)
        assert len(glue.calls["get_catalog_discovery"]) == 1


class TestP2_19:
    def _run(self, monkeypatch, response):
        ctx = _Stub({"list_agent_contexts": response})
        _router(monkeypatch, p2, context=ctx)
        return _crit(p2.assess_p2(REGION), 19)

    def test_pass_when_a_context_exists(self, monkeypatch):
        c = self._run(monkeypatch, {"items": [{"id": "c1", "status": "ACTIVE"}]})
        assert c["met"] is True and "undetermined" not in c
        assert "ACTIVE" in c["evidence"]["description"]

    def test_fail_when_none_exist(self, monkeypatch):
        c = self._run(monkeypatch, {"items": []})
        assert c["met"] is False and "undetermined" not in c

    def test_follows_an_empty_page(self, monkeypatch):
        c = self._run(monkeypatch, [{"items": [], "nextToken": "t"},
                                    {"items": [{"id": "c1", "status": "ACTIVE"}]}])
        assert c["met"] is True

    def test_undetermined_on_access_denied(self, monkeypatch):
        c = self._run(monkeypatch, _denied())
        assert c["undetermined"] is True
        assert "ListAgentContexts" in c["evidence"]["description"]
        assert "AccessDeniedException" in c["evidence"]["description"]

    def test_undetermined_when_no_client_in_region(self, monkeypatch):
        monkeypatch.setattr(p2, "get_client",
                            lambda svc, region: None if svc == "context" else _Stub())
        c = _crit(p2.assess_p2(REGION), 19)
        assert c["undetermined"] is True


class TestSystemTables:
    TRAIL = {"trailList": [{"Name": "t"}]}
    TWO_WGS = {"WorkGroups": [{"Name": "a"}, {"Name": "b"}]}
    ONE_WG = {"WorkGroups": [{"Name": "primary"}]}

    def _run(self, monkeypatch, athena_extra=None, emr=None, cloudtrail=None):
        athena = _Stub({"list_work_groups": self.ONE_WG, **(athena_extra or {})})
        clients = {"athena": athena}
        if emr is not None:
            clients["emr"] = _Stub({"get_system_tables_configuration": emr})
        if cloudtrail is not None:
            clients["cloudtrail"] = _Stub({"describe_trails": cloudtrail})
        _router(monkeypatch, p6, **clients)
        result = p6.assess_p6(REGION)
        return _crit(result, 6), _crit(result, 8)

    @staticmethod
    def _emr(status):
        return {"Configurations": [{"Platform": "EMR_EC2", "SystemTables": {"Mode": "ALL"},
                                    "Tables": [{"TableType": "JOB_RUNS", "Status": status}]}]}

    ATHENA_ON = {"list_system_table_statuses":
                 {"Items": [{"TableName": "QUERY_EXECUTIONS", "Enabled": True}]}}
    ATHENA_OFF = {"list_system_table_statuses":
                  {"Items": [{"TableName": "QUERY_EXECUTIONS", "Enabled": False}]}}

    def test_athena_system_tables_pass_both(self, monkeypatch):
        p66, p68 = self._run(monkeypatch, self.ATHENA_ON, self._emr("DISABLED"))
        for c in (p66, p68):
            assert c["met"] is True and "undetermined" not in c
            assert "Athena query history" in c["evidence"]["description"]

    def test_emr_active_table_passes_both(self, monkeypatch):
        p66, p68 = self._run(monkeypatch, self.ATHENA_OFF, self._emr("ACTIVE"))
        for c in (p66, p68):
            assert c["met"] is True
            assert "EMR job history (EMR_EC2)" in c["evidence"]["description"]

    def test_fail_when_both_report_disabled(self, monkeypatch):
        p66, p68 = self._run(monkeypatch, self.ATHENA_OFF, self._emr("DISABLED"))
        for c in (p66, p68):
            assert c["met"] is False and "undetermined" not in c

    def test_undetermined_when_a_call_is_denied_and_nothing_passes(self, monkeypatch):
        p66, p68 = self._run(monkeypatch, self.ATHENA_OFF, emr=_denied())
        for c in (p66, p68):
            assert c["undetermined"] is True
            assert "GetSystemTablesConfiguration" in c["evidence"]["description"]
            assert "AccessDeniedException" in c["evidence"]["description"]

    def test_both_calls_denied_names_both_operations(self, monkeypatch):
        p66, _ = self._run(monkeypatch)
        text = p66["evidence"]["description"]
        assert p66["undetermined"] is True
        assert "ListSystemTableStatuses" in text and "GetSystemTablesConfiguration" in text

    def test_existing_workgroup_path_still_passes_when_calls_fail(self, monkeypatch):
        p66, p68 = self._run(monkeypatch, {"list_work_groups": self.TWO_WGS}, emr=_denied(),
                             cloudtrail=self.TRAIL)
        assert p66["met"] is True and "undetermined" not in p66
        assert p68["met"] is True and "undetermined" not in p68

    def test_p6_entries_are_not_region_restricted(self):
        data = yaml.safe_load((ROOT / "dafm_config" / "regional_availability.yaml").read_text())
        assert "P6.6" not in data and "P6.8" not in data


class TestIamTemplate:
    def _template(self):
        return (ROOT / "dafm" / "role_provisioner" / "cfn_template.yaml").read_text()

    @pytest.mark.parametrize("action", [
        "aws-catalog:GetCatalogDiscovery", "glue:SearchAssets",
        "athena:ListSystemTableStatuses", "elasticmapreduce:GetSystemTablesConfiguration",
    ])
    def test_verified_actions_present(self, action):
        assert f'"{action}"' in self._template()

    def test_unverified_context_action_not_granted(self):
        assert '"context:' not in self._template()
