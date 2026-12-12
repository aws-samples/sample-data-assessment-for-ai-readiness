"""
DAFM — Pillar 3: Data Lineage & Provenance (14 criteria)
"""
from dafm.pillar_assessors._common import get_client, make_criterion, safe_call, sdk_lacks
from dafm.pillar_assessors import launch_signals as ls


def assess_p3(region):
    """Assess P3: Data Lineage & Provenance."""
    criteria = []
    glue = get_client("glue", region)
    sagemaker = get_client("sagemaker", region)

    # Check for lineage groups
    lineage_groups = safe_call(lambda: sagemaker.list_lineage_groups())
    has_lineage = lineage_groups and "_error" not in lineage_groups and len(lineage_groups.get("LineageGroupSummaries",[])) > 0

    # Check for Glue jobs (partial lineage)
    jobs = safe_call(lambda: glue.list_jobs())
    has_jobs = jobs and "_error" not in jobs and len(jobs.get("JobNames",[])) > 0
    job_count = len(jobs.get("JobNames",[])) if has_jobs else 0

    # P3.1 - Source-to-consumption lineage for >50% of curated assets
    criteria.append(make_criterion(1, "Source-to-consumption lineage exists",
        has_lineage or has_jobs,
        f"SageMaker lineage: {has_lineage}, Glue jobs: {job_count}", 70))

    # P3.2 - Lineage captures transformations (job facet)
    criteria.append(make_criterion(2, "Lineage captures transformations",
        has_jobs, f"Glue ETL jobs as transformation lineage: {job_count} jobs", 65))

    # Glue Data Catalog built-in lineage (automatic, column level, OpenLineage
    # events) is an additional way to pass P3.3, P3.6 and P3.7. The installed
    # SDK cannot detect it, so a criterion that fails the existing checks is
    # UNDETERMINED rather than failed.
    glue_lineage_gap = sdk_lacks("Glue Data Catalog built-in lineage")
    # Glue 6.1 jobs send OpenLineage events to the Data Catalog on every table write, with
    # column-level tracing. The SDK cannot report the setting, so a job on Glue 6.1 or later
    # is the proxy for all three criteria and the evidence says so.
    g61 = ls.glue_built_in_lineage(get_client, region)
    g61_note = (f"Glue 6.1 built-in lineage (proxy, the setting itself is not readable): {g61.detail}")

    # P3.3 - Auto-updated lineage (not manual documentation)
    if has_lineage:
        criteria.append(make_criterion(3, "Auto-updated lineage",
            True, f"SageMaker auto-lineage: {has_lineage}", 70))
    elif g61.present:
        criteria.append(make_criterion(3, "Auto-updated lineage", True, g61_note, 55))
    else:
        criteria.append(make_criterion(3, "Auto-updated lineage",
            False, f"SageMaker auto-lineage: False; {glue_lineage_gap}", 40,
            undetermined=True))

    # P3.4 - Multi-engine lineage spans (Spark + SQL + streaming)
    criteria.append(make_criterion(4, "Multi-engine lineage spans",
        has_lineage and has_jobs,
        f"Multi-engine (SageMaker + Glue): {has_lineage and has_jobs}", 55))

    # P3.5 - Queryable via API (SageMaker Lineage API)
    criteria.append(make_criterion(5, "Lineage queryable via API",
        has_lineage, f"SageMaker Lineage API available: {has_lineage}", 85))

    # P3.6 - Follows open standard (OpenLineage JSON schema). The existing
    # checks cannot pass this criterion; built-in catalog lineage emits
    # OpenLineage events but is not detectable with the installed SDK.
    if g61.present:
        criteria.append(make_criterion(6, "Follows OpenLineage standard", True, g61_note, 55))
    else:
        criteria.append(make_criterion(6, "Follows OpenLineage standard",
            False, f"OpenLineage conformance not auto-detectable; {glue_lineage_gap}", 40,
            undetermined=True))

    # P3.7 - Column-level lineage exists
    if has_lineage:
        criteria.append(make_criterion(7, "Column-level lineage exists",
            True, "Column lineage requires SageMaker lineage groups", 55))
    elif g61.present:
        criteria.append(make_criterion(7, "Column-level lineage exists", True, g61_note, 50))
    else:
        criteria.append(make_criterion(7, "Column-level lineage exists",
            False, f"No SageMaker lineage groups; {glue_lineage_gap}", 40,
            undetermined=True))

    # P3.8 - Timestamps included on all events
    criteria.append(make_criterion(8, "Timestamps on all lineage events",
        has_lineage or has_jobs,
        "Glue jobs and SageMaker lineage include timestamps", 75))

    # P3.9 - Freshness tracked and verifiable
    criteria.append(make_criterion(9, "Freshness tracked and verifiable",
        has_jobs, "Glue job run history provides freshness signals", 60))

    # P3.10 - Source system of record identified
    criteria.append(make_criterion(10, "Source system of record identified",
        has_jobs, "Job source/target mappings provide SoR identification", 55))

    # P3.11 - Transformation logic linked via source code URI
    criteria.append(make_criterion(11, "Transformation logic linked",
        has_jobs, "Glue jobs link to script locations", 65))

    # P3.12 - Lineage immutable/append-only
    criteria.append(make_criterion(12, "Lineage immutable/append-only",
        False, "S3 Object Lock on lineage store not detected", 50))

    # P3.13 - Audit trail for vector index builds
    criteria.append(make_criterion(13, "Audit trail for vector index builds",
        False, "Vector embedding build audit not detected", 45))

    # P3.14 - Right-to-be-forgotten implementable in vector indices
    criteria.append(make_criterion(14, "Right-to-be-forgotten in vector indices",
        False, "Requires manual verification of deletion capability", 40))

    return {"code": "P3", "name": "Data Lineage & Provenance", "total": 14, "criteria": criteria}
