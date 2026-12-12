"""Tests for the launch signals added after the 2026 re:Invent launches: AgentCore, AWS Context,
CloudWatch agent experiments, AWS Assurance and Glue 6.1 built-in lineage.

Each signal is only an extra way to pass: absent or unknown results never lower a result the
existing checks already produced."""

import boto3
import pytest
import yaml
from pathlib import Path

from dafm.pillar_assessors import launch_signals as ls
from dafm.pillar_assessors import p1, p2, p3, p5, p6, p8
from dafm.pillar_assessors._common import reset_run_cache

from tests.test_detection_checks import _Stub, _crit, _router

ROOT = Path(__file__).resolve().parent.parent
AGENTCORE = "bedrock-agentcore-control"


@pytest.fixture(autouse=True)
def _fresh_run_cache():
    reset_run_cache()
    yield
    reset_run_cache()


def _agentcore(**lists):
    """A stub AgentCore control client. Lists left out are access denied."""
    keys = {"policy_engines": ("list_policy_engines", "policyEngines"),
            "gateways": ("list_gateways", "items"),
            "identities": ("list_workload_identities", "workloadIdentities"),
            "evals": ("list_online_evaluation_configs", "onlineEvaluationConfigs")}
    return _Stub({keys[k][0]: {keys[k][1]: v} for k, v in lists.items()})


class TestSignalStates:
    def test_present_absent_and_unknown(self):
        get = lambda svc, region: _agentcore(policy_engines=[{"policyEngineId": "a"}], gateways=[])
        assert ls.agentcore_policy_engines(get, "us-east-1").state == ls.PRESENT
        assert ls.agentcore_gateways(get, "us-east-1").state == ls.ABSENT
        unknown = ls.agentcore_workload_identities(get, "us-east-1")
        assert unknown.state == ls.UNKNOWN and "AccessDeniedException" in unknown.detail

    def test_missing_sdk_operation_is_unknown(self):
        class Old:  # a client from an SDK that predates the operation
            pass
        s = ls.agentcore_gateways(lambda svc, region: Old(), "us-east-1")
        assert s.state == ls.UNKNOWN and "SdkLacksOperation" in s.detail

    def test_service_missing_in_sdk_is_unknown(self):
        assert ls.aws_context_agent_contexts(lambda svc, region: None, "us-east-1").state == ls.UNKNOWN

    def test_one_call_per_run(self):
        stub = _agentcore(gateways=[{"id": "g"}])
        get = lambda svc, region: stub
        ls.agentcore_gateways(get, "us-east-1")
        ls.agentcore_gateways(get, "us-east-1")
        assert len(stub.calls["list_gateways"]) == 1

    def test_page_size_comes_from_the_service_model(self):
        client = boto3.client(AGENTCORE, region_name="us-east-1",
                              aws_access_key_id="x", aws_secret_access_key="x")
        assert ls._page_kwargs(client, "list_policy_engines", 1) == {"maxResults": 1}


class TestGlueBuiltInLineage:
    @pytest.mark.parametrize("versions,expected", [
        (["6.1"], ls.PRESENT), (["5.0", "6.1"], ls.PRESENT), (["6.10"], ls.PRESENT), (["7.0"], ls.PRESENT),
        (["5.0", "4.0"], ls.ABSENT), (["6.0"], ls.ABSENT), ([None], ls.ABSENT), ([], ls.ABSENT),
    ])
    def test_version_threshold(self, versions, expected):
        jobs = [{"Name": f"j{i}", "GlueVersion": v} for i, v in enumerate(versions)]
        stub = _Stub({"get_jobs": {"Jobs": jobs}})
        assert ls.glue_built_in_lineage(lambda s, r: stub, "us-east-1").state == expected

    def test_p3_passes_with_a_proxy_note(self, monkeypatch):
        glue = _Stub({"list_jobs": {"JobNames": ["a"]}, "get_jobs": {"Jobs": [{"GlueVersion": "6.1"}]}})
        _router(monkeypatch, p3, glue=glue)
        result = p3.assess_p3("us-east-1")
        for index in (3, 6, 7):
            c = _crit(result, index)
            assert c["met"] is True and "proxy" in c["evidence"]["description"], index
            assert "undetermined" not in c

    def test_p3_unchanged_without_glue_61(self, monkeypatch):
        glue = _Stub({"list_jobs": {"JobNames": ["a"]}, "get_jobs": {"Jobs": [{"GlueVersion": "5.0"}]}})
        _router(monkeypatch, p3, glue=glue)
        result = p3.assess_p3("us-east-1")
        for index in (3, 6, 7):
            c = _crit(result, index)
            assert c["met"] is False and c["undetermined"] is True, index


class TestPolicyEnginesAndGateways:
    def _p8(self, monkeypatch, **lists):
        _router(monkeypatch, p8, **{AGENTCORE: _agentcore(**lists)})
        return p8.assess_p8("us-east-1")

    def test_policy_engine_passes_cedar_criteria(self, monkeypatch):
        r = self._p8(monkeypatch, policy_engines=[{"id": "e"}], gateways=[])
        assert _crit(r, 5)["met"] and _crit(r, 8)["met"]
        assert _crit(r, 14)["met"] is False  # engine without a gateway is not tool-layer enforcement

    def test_engine_plus_gateway_passes_tool_layer(self, monkeypatch):
        r = self._p8(monkeypatch, policy_engines=[{"id": "e"}], gateways=[{"id": "g"}])
        c = _crit(r, 14)
        assert c["met"] and "not checked" in c["evidence"]["description"]

    def test_denied_keeps_the_old_failure_and_names_the_cause(self, monkeypatch):
        r = self._p8(monkeypatch)
        for index in (5, 8, 14):
            c = _crit(r, index)
            assert c["met"] is False and "undetermined" not in c
        assert "AccessDeniedException" in _crit(r, 5)["evidence"]["description"]

    def test_p5_cedar_and_identities(self, monkeypatch):
        _router(monkeypatch, p5, **{AGENTCORE: _agentcore(
            policy_engines=[{"id": "e"}], identities=[{"n": 1}, {"n": 2}])})
        r = p5.assess_p5("us-east-1")
        assert _crit(r, 13)["met"] and _crit(r, 5)["met"] and _crit(r, 8)["met"]

    def test_one_identity_is_not_distinct(self, monkeypatch):
        _router(monkeypatch, p5, **{AGENTCORE: _agentcore(identities=[{"n": 1}])})
        r = p5.assess_p5("us-east-1")
        assert _crit(r, 5)["met"] is False
        assert "name heuristic" in _crit(r, 5)["evidence"]["description"]

    def test_gateway_passes_tool_interface(self, monkeypatch):
        _router(monkeypatch, p1, **{AGENTCORE: _agentcore(gateways=[{"id": "g"}])})
        assert _crit(p1.assess_p1("us-east-1"), 4)["met"] is True


class TestContextExperimentsAssurance:
    def test_aws_context_states(self, monkeypatch):
        cases = [({"items": [{"id": "x"}]}, True, False), ({"items": []}, False, False), (None, False, True)]
        for response, met, undetermined in cases:
            reset_run_cache()
            ctx = _Stub({"list_agent_contexts": response} if response is not None else {})
            _router(monkeypatch, p2, context=ctx)
            c = _crit(p2.assess_p2("us-east-1"), 19)
            assert c["met"] is met and c.get("undetermined", False) is undetermined, response

    def test_experiments_pass_retrieval_evaluation(self, monkeypatch):
        _router(monkeypatch, p2, cloudwatchomni=_Stub({"list_experiments": {"items": [{"id": "e"}]}}))
        assert _crit(p2.assess_p2("us-east-1"), 17)["met"] is True

    def test_online_evaluations_pass_retrieval_evaluation(self, monkeypatch):
        _router(monkeypatch, p2, **{AGENTCORE: _agentcore(evals=[{"id": "o"}])})
        assert _crit(p2.assess_p2("us-east-1"), 17)["met"] is True

    def test_assurance_environment_passes_audit_criteria(self, monkeypatch):
        trails = _Stub({"describe_trails": {"trailList": [{"Name": "t"}]}})
        _router(monkeypatch, p6, assurance=_Stub({"list_environments": {"environments": [{"id": "e"}]}}),
                cloudtrail=trails)
        r = p6.assess_p6("us-east-1")
        assert _crit(r, 11)["met"] is True and _crit(r, 12)["met"] is True


class TestSdkAndTemplate:
    @pytest.mark.parametrize("service,operation", [
        (AGENTCORE, "ListGateways"), (AGENTCORE, "ListPolicyEngines"), (AGENTCORE, "ListWorkloadIdentities"),
        (AGENTCORE, "ListOnlineEvaluationConfigs"), ("context", "ListAgentContexts"),
        ("cloudwatchomni", "ListExperiments"), ("assurance", "ListEnvironments"), ("glue", "GetJobs"),
    ])
    def test_operation_in_installed_sdk(self, service, operation):
        client = boto3.client(service, region_name="us-east-1",
                              aws_access_key_id="x", aws_secret_access_key="x")
        assert operation in client.meta.service_model.operation_names

    def test_glue_job_model_has_glue_version(self):
        client = boto3.client("glue", region_name="us-east-1",
                              aws_access_key_id="x", aws_secret_access_key="x")
        assert "GlueVersion" in client.meta.service_model.shape_for("Job").members

    @pytest.mark.parametrize("action", [
        "bedrock-agentcore:ListGateways", "bedrock-agentcore:ListPolicyEngines",
        "bedrock-agentcore:ListWorkloadIdentities", "bedrock-agentcore:ListOnlineEvaluationConfigs",
        "context:ListAgentContexts", "cloudwatch:ListExperiments", "assurance:ListEnvironments",
        "glue:GetJobs",
    ])
    def test_role_template_grants_each_read_action(self, action):
        template = (ROOT / "dafm" / "role_provisioner" / "cfn_template.yaml").read_text()
        assert f'"{action}"' in template

    def test_template_actions_are_read_only(self):
        import re
        text = (ROOT / "dafm" / "role_provisioner" / "cfn_template.yaml").read_text()
        actions = re.findall(r'^\s*- "([a-z0-9-]+:[A-Za-z*]+)"$', text, re.M)
        assert len(actions) > 50
        writes = [a for a in actions if a.split(":")[1].startswith(("Put", "Create", "Delete", "Update"))]
        assert writes == []


class TestNeptuneAnalytics:
    def _p2(self, monkeypatch, graphs=None, database=None):
        clients = {}
        if graphs is not None:
            clients["neptune-graph"] = _Stub({"list_graphs": {"graphs": graphs}})
        if database is not None:
            clients["neptune"] = _Stub({"describe_db_clusters": {"DBClusters": database}})
        _router(monkeypatch, p2, **clients)
        return p2.assess_p2("us-east-1")

    def test_graph_passes_the_four_graph_criteria(self, monkeypatch):
        r = self._p2(monkeypatch, graphs=[{"id": "g-1"}], database=[])
        for index in (5, 6, 8):
            assert _crit(r, index)["met"] is True, index
        assert "Neptune Analytics graphs: 1 found" in _crit(r, 5)["evidence"]["description"]

    def test_graphrag_needs_a_graph_and_a_knowledge_base(self, monkeypatch):
        kb = _Stub({"list_knowledge_bases": {"knowledgeBaseSummaries": [{"knowledgeBaseId": "k"}]}})
        _router(monkeypatch, p2, **{"neptune-graph": _Stub({"list_graphs": {"graphs": [{"id": "g"}]}}),
                                   "bedrock-agent": kb})
        assert _crit(p2.assess_p2("us-east-1"), 15)["met"] is True

    def test_graph_alone_does_not_pass_graphrag(self, monkeypatch):
        r = self._p2(monkeypatch, graphs=[{"id": "g-1"}])
        assert _crit(r, 15)["met"] is False

    def test_database_cluster_still_passes(self, monkeypatch):
        r = self._p2(monkeypatch, graphs=[], database=[{"DBClusterIdentifier": "c"}])
        assert _crit(r, 5)["met"] is True

    def test_no_graph_and_denied_keeps_failing(self, monkeypatch):
        r = self._p2(monkeypatch)
        c = _crit(r, 5)
        assert c["met"] is False and "undetermined" not in c

    def test_operation_exists_and_action_is_granted(self):
        client = boto3.client("neptune-graph", region_name="us-east-1",
                              aws_access_key_id="x", aws_secret_access_key="x")
        assert "ListGraphs" in client.meta.service_model.operation_names
        template = (ROOT / "dafm" / "role_provisioner" / "cfn_template.yaml").read_text()
        assert '"neptune-graph:ListGraphs"' in template

    def test_graph_criteria_are_relevant_when_only_a_graph_exists(self):
        from dafm.criteria_registry import get_criterion
        from dafm.relevance_engine.probes import PROBE_REGISTRY
        assert "neptune-graph" in PROBE_REGISTRY
        for index in (5, 6, 8, 15):
            assert "neptune-graph" in get_criterion("P2", index).services, index


class TestNeptuneEngineFilter:
    """neptune.describe_db_clusters also returns Aurora and DocumentDB clusters unless the engine is filtered.
    Checked against a real account on 2026-12-11: two aurora-postgresql clusters came back and the graph
    criteria passed with no Neptune resource in the account."""

    def test_assessor_asks_for_neptune_clusters_only(self, monkeypatch):
        neptune = _Stub({"describe_db_clusters": {"DBClusters": []}})
        _router(monkeypatch, p2, neptune=neptune)
        p2.assess_p2("us-east-1")
        assert neptune.calls["describe_db_clusters"] == [{"Filters": [{"Name": "engine", "Values": ["neptune"]}]}]

    def test_relevance_probe_asks_for_neptune_clusters_only(self):
        from dafm.relevance_engine.probes import _build_call_kwargs
        assert _build_call_kwargs("neptune", "describe_db_clusters") == {
            "Filters": [{"Name": "engine", "Values": ["neptune"]}]}

    def test_filter_is_accepted_by_the_sdk_model(self):
        client = boto3.client("neptune", region_name="us-east-1",
                              aws_access_key_id="x", aws_secret_access_key="x")
        members = client.meta.service_model.operation_model("DescribeDBClusters").input_shape.members
        assert "Filters" in members
