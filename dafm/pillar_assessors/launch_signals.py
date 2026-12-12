"""
DAFM: read-only detection signals for the 2026 re:Invent agent and catalog launches.

Each signal makes one list call, caches it for the run, and reports one of three states:

    present  at least one resource was returned
    absent   the call succeeded and returned nothing
    unknown  the call failed (access denied, the service is not offered in the Region, or the
             installed SDK has no such operation)

Assessors use a signal only as an additional way to pass a criterion. An ``absent`` or
``unknown`` signal never lowers a result the existing checks already produced.

Every call is a List* or Get* request with a page size of at most 100. The IAM actions are in
dafm/role_provisioner/cfn_template.yaml.
"""
import datetime as dt
from dataclasses import dataclass

from dafm.pillar_assessors._common import RUN_CACHE, call_failed, safe_call

PRESENT, ABSENT, UNKNOWN = "present", "absent", "unknown"
# Glue 6.1 sends OpenLineage events to the Data Catalog for every table write.
GLUE_BUILT_IN_LINEAGE = (6, 1)


@dataclass(frozen=True)
class Signal:
    state: str
    count: int
    detail: str

    @property
    def present(self):
        return self.state == PRESENT


def _page_kwargs(client, operation, limit):
    """Page-size argument for ``operation``, or nothing if the model does not name one."""
    try:
        members = client.meta.service_model.operation_model(
            "".join(p.title() for p in operation.split("_"))).input_shape.members
    except Exception:  # a client without a service model, such as a test stub
        return {}
    for name in ("maxResults", "MaxResults"):
        if name in members:
            return {name: limit}
    return {}


def list_signal(get_client, region, service, operation, key, label, limit=1):
    """Run ``client.<operation>()`` once per run and summarize the list under ``key``."""
    cache_key = (service, operation, region, limit)
    if cache_key not in RUN_CACHE:
        client = get_client(service, region)
        if client is None or not hasattr(client, operation):
            RUN_CACHE[cache_key] = {"_error": f"installed SDK has no {service}.{operation}",
                                    "_code": "SdkLacksOperation"}
        else:
            RUN_CACHE[cache_key] = safe_call(
                lambda: getattr(client, operation)(**_page_kwargs(client, operation, limit)))
    result = RUN_CACHE[cache_key]
    if call_failed(result):
        return Signal(UNKNOWN, 0, f"{service} {operation} failed: {result.get('_code', 'unknown')}")
    n = len(result.get(key) or [])
    return Signal(PRESENT if n else ABSENT, n, f"{label}: {n if n else 'none'} found")


_AGENTCORE = "bedrock-agentcore-control"


def agentcore_policy_engines(get_client, region):
    return list_signal(get_client, region, _AGENTCORE, "list_policy_engines", "policyEngines",
                       "AgentCore policy engines")


def agentcore_gateways(get_client, region):
    return list_signal(get_client, region, _AGENTCORE, "list_gateways", "items", "AgentCore gateways")


def agentcore_workload_identities(get_client, region):
    return list_signal(get_client, region, _AGENTCORE, "list_workload_identities",
                       "workloadIdentities", "AgentCore workload identities", limit=2)


def agentcore_online_evaluations(get_client, region):
    return list_signal(get_client, region, _AGENTCORE, "list_online_evaluation_configs",
                       "onlineEvaluationConfigs", "AgentCore online evaluation configs")


def aws_context_agent_contexts(get_client, region):
    return list_signal(get_client, region, "context", "list_agent_contexts", "items",
                       "AWS Context agent contexts")


def omni_experiments(get_client, region):
    return list_signal(get_client, region, "cloudwatchomni", "list_experiments", "items",
                       "CloudWatch agent experiments")


def neptune_analytics_graphs(get_client, region):
    """Neptune Analytics graphs (the engine behind GraphRAG and Neptune Graph Sessions).

    Neptune Database clusters are a different API (``neptune``) and are checked separately."""
    return list_signal(get_client, region, "neptune-graph", "list_graphs", "graphs", "Neptune Analytics graphs")


# --- AWS Glue Data Catalog business context (glossaries, assets) -----------------------------------------
GLOSSARY_FRESH_DAYS = 90
_ASSET_SAMPLE = 25      # assets read from SearchAssets
_ASSET_DETAIL = 10      # assets read in full with GetAsset
_GLOSSARY_LIMIT = 10    # glossaries whose terms are listed


@dataclass(frozen=True)
class GdcContext:
    """Business context found in the Glue Data Catalog. state is present, absent or unknown."""
    state: str
    glossaries: int = 0
    terms: int = 0
    fresh: bool = False          # a glossary or term was updated within GLOSSARY_FRESH_DAYS
    sampled: int = 0             # assets read with GetAsset
    with_terms: int = 0          # of those, assets with at least one glossary term
    detail: str = ""

    @property
    def present(self):
        return self.state == PRESENT


def _aware(ts):
    if ts is None:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc)


def gdc_business_context(get_client, region, now=None):
    """Read glossaries and a small sample of assets from the Glue Data Catalog (read-only, bounded).

    Calls: ListGlossaries (one page), ListGlossaryTerms (one page for each of the first 10 glossaries),
    SearchAssets (one page of 25) and GetAsset (first 10 assets). The sample is not the set of critical
    assets, and the evidence text says so.
    """
    cache_key = ("gdc-context", region)
    if cache_key in RUN_CACHE:
        return RUN_CACHE[cache_key]
    now = now or dt.datetime.now(dt.timezone.utc)
    glue = get_client("glue", region)
    if glue is None or not hasattr(glue, "list_glossaries"):
        RUN_CACHE[cache_key] = GdcContext(UNKNOWN, detail="glue ListGlossaries failed: SdkLacksOperation")
        return RUN_CACHE[cache_key]
    g = safe_call(lambda: glue.list_glossaries(MaxResults=50))
    if call_failed(g):
        RUN_CACHE[cache_key] = GdcContext(UNKNOWN, detail=f"glue ListGlossaries failed: {g.get('_code', 'unknown')}")
        return RUN_CACHE[cache_key]
    glossaries = g.get("Items") or []
    cutoff = now - dt.timedelta(days=GLOSSARY_FRESH_DAYS)
    fresh = any((_aware(x.get("UpdatedAt")) or cutoff) > cutoff for x in glossaries)
    terms = 0
    for gl in glossaries[:_GLOSSARY_LIMIT]:
        t = safe_call(lambda gl=gl: glue.list_glossary_terms(GlossaryIdentifier=gl["Id"], MaxResults=50))
        if call_failed(t):
            continue
        items = t.get("Items") or []
        terms += len(items)
        fresh = fresh or any((_aware(x.get("UpdatedAt")) or cutoff) > cutoff for x in items)
    sampled = with_terms = 0
    assets_note = ""
    found = safe_call(lambda: glue.search_assets(MaxResults=_ASSET_SAMPLE))
    if call_failed(found):
        assets_note = f"; glue SearchAssets failed: {found.get('_code', 'unknown')}"
    else:
        for item in (found.get("Items") or [])[:_ASSET_DETAIL]:
            a = safe_call(lambda item=item: glue.get_asset(Identifier=item["Id"]))
            if call_failed(a):
                continue
            sampled += 1
            with_terms += 1 if a.get("GlossaryTerms") else 0
    state = PRESENT if (glossaries and terms) else ABSENT
    detail = (f"Glue Data Catalog: {len(glossaries)} glossaries, {terms} terms listed"
              f"{', updated within 90 days' if fresh else ''}; {with_terms} of {sampled} sampled assets carry a glossary term"
              f" (the sample is the first assets returned, not the critical assets){assets_note}")
    RUN_CACHE[cache_key] = GdcContext(state, len(glossaries), terms, fresh, sampled, with_terms, detail)
    return RUN_CACHE[cache_key]


def assurance_environments(get_client, region):
    return list_signal(get_client, region, "assurance", "list_environments", "environments",
                       "AWS Assurance environments")


def _version(text):
    try:
        return tuple(int(x) for x in str(text).split("."))
    except ValueError:
        return (0,)


def glue_built_in_lineage(get_client, region):
    """Glue jobs on version 6.1 or later (first page of up to 100 jobs).

    Glue 6.1 sends OpenLineage events to the Glue Data Catalog for every table write. The SDK
    has no operation that reports the setting, so a job on 6.1 or later is the proxy.
    """
    cache_key = ("glue", "get_jobs", region, 100)
    if cache_key not in RUN_CACHE:
        client = get_client("glue", region)
        RUN_CACHE[cache_key] = (safe_call(lambda: client.get_jobs(MaxResults=100))
                                if client is not None else
                                {"_error": "no glue client", "_code": "NoClient"})
    result = RUN_CACHE[cache_key]
    if call_failed(result):
        return Signal(UNKNOWN, 0, f"glue GetJobs failed: {result.get('_code', 'unknown')}")
    jobs = result.get("Jobs") or []
    recent = [j for j in jobs if _version(j.get("GlueVersion")) >= GLUE_BUILT_IN_LINEAGE]
    detail = f"{len(recent)} of {len(jobs)} Glue jobs (first page) run Glue 6.1 or later"
    return Signal(PRESENT if recent else ABSENT, len(recent), detail)
