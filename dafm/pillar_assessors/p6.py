"""
DAFM — Pillar 6: Observability & Audit (12 criteria)
"""
from dafm.pillar_assessors._common import call_failed, get_client, make_criterion, safe_call
from dafm.pillar_assessors import launch_signals as ls

_MAX_PAGES = 10


def system_tables_status(athena, emr):
    """Report whether AWS system tables are enabled for query or job history.

    Reads athena ListSystemTableStatuses (Items[].Enabled) and emr
    GetSystemTablesConfiguration (Configurations[].Tables[].Status == ACTIVE).

    Returns:
        (enabled, errors): ``enabled`` lists the sources that report system tables
        enabled; ``errors`` lists "<service> <Operation> failed: <code>" strings
        for calls that failed.
    """
    enabled, errors = [], []

    token, athena_on = None, False
    for _ in range(_MAX_PAGES):
        kwargs = {"NextToken": token} if token else {}
        page = safe_call(lambda: athena.list_system_table_statuses(**kwargs))
        if call_failed(page):
            errors.append(f"athena ListSystemTableStatuses failed: {page.get('_code', 'unknown')}")
            break
        if any(i.get("Enabled") for i in page.get("Items", [])):
            athena_on = True
            break
        token = page.get("NextToken")
        if not token:
            break
    if athena_on:
        enabled.append("Athena query history")

    cfg = safe_call(lambda: emr.get_system_tables_configuration())
    if call_failed(cfg):
        errors.append(f"emr GetSystemTablesConfiguration failed: {cfg.get('_code', 'unknown')}")
    else:
        platforms = sorted({
            c.get("Platform", "unknown") for c in cfg.get("Configurations", [])
            if any(t.get("Status") == "ACTIVE" for t in c.get("Tables", []))
        })
        if platforms:
            enabled.append(f"EMR job history ({', '.join(platforms)})")

    return enabled, errors


def assess_p6(region):
    """Assess P6: Observability & Audit."""
    criteria = []
    ct = get_client("cloudtrail", region)
    cw = get_client("cloudwatch", region)
    logs = get_client("logs", region)

    # Check CloudTrail
    trails = safe_call(lambda: ct.describe_trails())
    has_trail = trails and "_error" not in trails and len(trails.get("trailList",[])) > 0

    # Check data events
    data_events_enabled = False
    if has_trail:
        for trail in trails.get("trailList", []):
            selectors = safe_call(lambda: ct.get_event_selectors(TrailName=trail["Name"]))
            if selectors and "_error" not in selectors:
                adv = selectors.get("AdvancedEventSelectors", [])
                basic = selectors.get("EventSelectors", [])
                if adv or any(es.get("IncludeManagementEvents") for es in basic):
                    for sel in basic:
                        if sel.get("DataResources"):
                            data_events_enabled = True
                    if "S3" in str(adv) or "Glue" in str(adv):
                        data_events_enabled = True

    # P6.1 - Agent-to-data interactions logged (CloudTrail data events)
    criteria.append(make_criterion(1, "Agent-to-data interactions logged",
        data_events_enabled, f"CloudTrail data events: {data_events_enabled}", 90))

    # P6.2 - Intent context included in logs
    criteria.append(make_criterion(2, "Intent context in logs (user-agent/metadata)",
        False, "Intent context in request metadata requires manual check", 45))

    # P6.3 - Distributed tracing (OTEL or X-Ray)
    xray_groups = safe_call(lambda: get_client("xray", region).get_groups())
    has_xray = xray_groups and "_error" not in xray_groups
    otel_logs = safe_call(lambda: logs.describe_log_groups(logGroupNamePrefix="/aws/xray"))
    has_otel = otel_logs and "_error" not in otel_logs and len(otel_logs.get("logGroups",[])) > 0
    criteria.append(make_criterion(3, "Distributed tracing (OTEL/X-Ray)",
        has_xray or has_otel, f"X-Ray: {has_xray}, OTEL logs: {has_otel}", 80))

    # P6.4 - Traces follow open standard (OTEL exporter)
    criteria.append(make_criterion(4, "Traces follow open standard (OTEL)",
        has_otel, f"OTEL log groups: {has_otel}", 65))

    # P6.5 - Per-agent cost measurable (cost allocation tags)
    criteria.append(make_criterion(5, "Per-agent cost measurable",
        False, "Cost allocation tags on agent resources not verified", 45))

    # P6.6 - Per-query cost attributable (Athena workgroup/Redshift logging)
    athena = get_client("athena", region)
    wgs = safe_call(lambda: athena.list_work_groups())
    has_wgs = wgs and "_error" not in wgs and len(wgs.get("WorkGroups",[])) > 1
    # AWS system tables (job and query history queryable with SQL) are an
    # additional way to pass P6.6 and P6.8. If no path passes and a system tables
    # call failed, the result is UNDETERMINED rather than failed.
    system_enabled, system_errors = system_tables_status(athena, get_client("emr", region))
    system_text = (f"System tables enabled: {', '.join(system_enabled)}"
                   if system_enabled else "System tables enabled: none")
    if has_wgs:
        criteria.append(make_criterion(6, "Per-query cost attributable",
            True, f"Athena workgroups for cost separation: {has_wgs}", 70))
    elif system_enabled:
        criteria.append(make_criterion(6, "Per-query cost attributable",
            True, f"Athena workgroups for cost separation: False; {system_text}", 70))
    elif system_errors:
        criteria.append(make_criterion(6, "Per-query cost attributable",
            False, f"Athena workgroups for cost separation: False; {'; '.join(system_errors)}", 40,
            undetermined=True))
    else:
        criteria.append(make_criterion(6, "Per-query cost attributable",
            False, f"Athena workgroups for cost separation: False; {system_text}", 70))

    # P6.7 - Cost anomaly detection active
    ce = get_client("ce", "us-east-1")
    anomalies = safe_call(lambda: ce.get_anomaly_monitors())
    has_anomaly = anomalies and "_error" not in anomalies and len(anomalies.get("AnomalyMonitors",[])) > 0
    criteria.append(make_criterion(7, "Cost anomaly detection active",
        has_anomaly, f"Cost anomaly monitors: {has_anomaly}", 85))

    # P6.8 - Audit queryable with SQL (<5 min answer time)
    if has_trail and has_wgs:
        criteria.append(make_criterion(8, "Audit queryable with SQL",
            True, f"CloudTrail + Athena workgroups: {has_trail and has_wgs}", 65))
    elif system_enabled:
        criteria.append(make_criterion(8, "Audit queryable with SQL",
            True, f"CloudTrail + Athena workgroups: False; {system_text}", 65))
    elif system_errors:
        criteria.append(make_criterion(8, "Audit queryable with SQL",
            False, f"CloudTrail + Athena workgroups: False; {'; '.join(system_errors)}", 40,
            undetermined=True))
    else:
        criteria.append(make_criterion(8, "Audit queryable with SQL",
            False, f"CloudTrail + Athena workgroups: False; {system_text}", 65))

    # P6.9 - Machine access logged (not just humans)
    criteria.append(make_criterion(9, "Machine access logged",
        has_trail, "CloudTrail captures all API calls including machine identity", 80))

    # P6.10 - Logs cover data-layer access
    criteria.append(make_criterion(10, "Logs cover data-layer access",
        data_events_enabled, f"Data events enabled: {data_events_enabled}", 85))

    # P6.11 - Audit Manager / Config rules active
    config = get_client("config", region)
    config_rules = safe_call(lambda: config.describe_config_rules())
    has_config = config_rules and "_error" not in config_rules and len(config_rules.get("ConfigRules",[])) > 0
    # AWS Assurance collects audit evidence continuously; an environment is the signal.
    assurance = ls.assurance_environments(get_client, region)
    has_evidence_service = bool(has_config) or assurance.present
    criteria.append(make_criterion(11, "AWS Config / Audit Manager active",
        has_evidence_service, f"Config rules: {has_config}; {assurance.detail}", 80))

    # P6.12 - Regulatory evidence packs producible
    criteria.append(make_criterion(12, "Regulatory evidence packs producible",
        has_evidence_service and has_trail,
        f"Config or Assurance + CloudTrail for evidence: {has_evidence_service and has_trail}", 60))

    return {"code": "P6", "name": "Observability & Audit", "total": 12, "criteria": criteria}
