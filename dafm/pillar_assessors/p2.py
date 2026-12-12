"""
DAFM Pillar 2: Semantic Context & Retrieval (19 criteria)
"""
from dafm.pillar_assessors._common import (
    call_failed, get_catalog_discovery, get_client, make_criterion, safe_call,
)
from dafm.pillar_assessors import launch_signals as ls

_MAX_PAGES = 10


def _first_assets(glue):
    """Return (items, error). Reads at most one asset, following empty pages."""
    token = None
    for _ in range(_MAX_PAGES):
        kwargs = {"MaxResults": 1}
        if token:
            kwargs["NextToken"] = token
        page = safe_call(lambda: glue.search_assets(**kwargs))
        if call_failed(page):
            return [], page
        items = page.get("Items", [])
        token = page.get("NextToken")
        if items or not token:
            return items, None
    return [], {"_code": "PageLimitReached"}


def assess_p2(region):
    """Assess P2: Semantic Context & Retrieval."""
    criteria = []
    glue = get_client("glue", region)

    # Get all tables for metadata checks
    all_dbs = safe_call(lambda: glue.get_databases())
    all_tables = []
    if all_dbs and "_error" not in all_dbs:
        for db in all_dbs.get("DatabaseList", [])[:10]:
            tbls = safe_call(lambda: glue.get_tables(DatabaseName=db["Name"]))
            if tbls and "_error" not in tbls:
                all_tables.extend(tbls.get("TableList", []))

    # P2.1 to P2.4 can also pass from business context in the Glue Data Catalog (glossaries, terms and
    # the terms attached to assets). The table-parameter check below stays as the original path.
    gdc = ls.gdc_business_context(get_client, region)
    gdc_note = gdc.detail

    # P2.1 - Business glossary exists with defined terms
    has_glossary = any("glossary" in str(t.get("Parameters",{})).lower() or
                      "business_term" in str(t.get("Parameters",{})).lower()
                      for t in all_tables)
    criteria.append(make_criterion(1, "Business glossary exists with defined terms",
        has_glossary or gdc.present, f"Glossary metadata in tables: {has_glossary}; {gdc_note}", 60))

    # P2.2 - Terms linked to specific tables/columns
    linked = gdc.with_terms > 0
    criteria.append(make_criterion(2, "Terms linked to specific tables/columns",
        has_glossary or linked, f"Linked glossary terms in table metadata: {has_glossary}; {gdc_note}", 55))

    # P2.3 - Glossary covers >50% of business-critical assets. Read from a sample of the first
    # assets, at least 5, because the critical assets are not known to the assessment.
    covered = gdc.sampled >= 5 and gdc.with_terms * 2 > gdc.sampled
    criteria.append(make_criterion(3, "Glossary covers >50% of critical assets",
        has_glossary or covered,
        f"Requires manual assessment of glossary coverage; {gdc_note}", 40))

    # P2.4 - Glossary maintained (last update <90 days)
    criteria.append(make_criterion(4, "Glossary maintained (updated <90 days)",
        has_glossary or (gdc.present and gdc.fresh), f"Requires manual verification; {gdc_note}", 40))

    # P2.5 - Entity relationships formally defined
    neptune = get_client("neptune", region)
    # The Neptune API also returns Aurora and DocumentDB clusters unless the engine is filtered.
    neptune_clusters = safe_call(lambda: neptune.describe_db_clusters(
        Filters=[{"Name": "engine", "Values": ["neptune"]}]))
    has_neptune = neptune_clusters and "_error" not in neptune_clusters and len(neptune_clusters.get("DBClusters",[])) > 0
    # Neptune Analytics graphs (GraphRAG, Graph Sessions) are a separate API from Neptune Database.
    graphs = ls.neptune_analytics_graphs(get_client, region)
    has_graph = bool(has_neptune) or graphs.present
    criteria.append(make_criterion(5, "Entity relationships formally defined",
        has_graph, f"Neptune graph DB: {has_neptune}; {graphs.detail}", 70))

    # P2.6 - Hierarchical relationships modeled
    criteria.append(make_criterion(6, "Hierarchical relationships modeled",
        has_graph, f"Graph DB for hierarchy: {has_graph}", 60))

    # P2.7 - Synonym/alias mapping exists
    criteria.append(make_criterion(7, "Synonym/alias mapping exists",
        False, "No synonym mapping detected in catalog metadata", 50))

    # P2.8 - Relationships queryable programmatically (openCypher/SPARQL)
    criteria.append(make_criterion(8, "Relationships queryable via openCypher/SPARQL",
        has_graph, f"Neptune (openCypher support): {has_graph}", 75))

    # P2.9 - Column-level descriptions for >50% of critical columns
    cols_with_desc = 0
    total_cols = 0
    for t in all_tables[:20]:
        for col in t.get("StorageDescriptor", {}).get("Columns", []):
            total_cols += 1
            if col.get("Comment") and len(col["Comment"]) > 5:
                cols_with_desc += 1
    col_pct = (cols_with_desc / max(total_cols, 1)) * 100
    criteria.append(make_criterion(9, "Column-level descriptions >50% of critical columns",
        col_pct >= 50,
        f"{cols_with_desc}/{total_cols} columns have descriptions ({col_pct:.0f}%)", 75))

    # P2.10 - Data domains defined
    db_names = [db["Name"] for db in all_dbs.get("DatabaseList",[])] if all_dbs and "_error" not in all_dbs else []
    has_domains = len([n for n in db_names if n != "default"]) >= 2
    criteria.append(make_criterion(10, "Data domains defined",
        has_domains, f"Distinct databases as domains: {db_names[:10]}", 70))

    # P2.11 - Data ownership assigned per domain
    criteria.append(make_criterion(11, "Data ownership assigned per domain",
        False, "Requires manual verification of ownership metadata", 40))

    # P2.12 - Business context accessible to agents via API
    criteria.append(make_criterion(12, "Business context accessible via API",
        len(all_tables) > 0,
        f"Glue catalog API accessible with {len(all_tables)} tables", 65))

    # P2.13 - Vector embeddings exist for catalog metadata
    bedrock = get_client("bedrock-agent", region)
    kbs = safe_call(lambda: bedrock.list_knowledge_bases())
    has_kb = kbs and "_error" not in kbs and len(kbs.get("knowledgeBaseSummaries",[])) > 0
    criteria.append(make_criterion(13, "Vector embeddings exist for catalog metadata",
        has_kb, f"Bedrock Knowledge Bases: {has_kb}", 80))

    # P2.14 - Hybrid search available (BM25 + dense vector)
    opensearch = get_client("opensearch", region)
    os_domains = safe_call(lambda: opensearch.list_domain_names())
    has_os = os_domains and "_error" not in os_domains and len(os_domains.get("DomainNames",[])) > 0
    criteria.append(make_criterion(14, "Hybrid search available (BM25 + vector)",
        has_os or has_kb, f"OpenSearch: {has_os}, Bedrock KB: {has_kb}", 70))

    # P2.15 - GraphRAG available
    criteria.append(make_criterion(15, "GraphRAG available (ontology + vector)",
        has_graph and has_kb,
        f"Neptune + Bedrock KB: {has_graph and has_kb}", 65))

    # P2.16 - Text-to-SQL retrieval path exists
    criteria.append(make_criterion(16, "Text-to-SQL retrieval path exists",
        has_kb, "Bedrock KB can enable text-to-SQL via agents", 55))

    # P2.17 - Retrieval accuracy evaluated (groundedness tracking)
    # Agent evaluation services score agent output continuously, so they are another way to pass.
    online_evals = ls.agentcore_online_evaluations(get_client, region)
    experiments = ls.omni_experiments(get_client, region)
    criteria.append(make_criterion(17, "Retrieval accuracy evaluated",
        has_kb or online_evals.present or experiments.present,
        f"Bedrock KB supports groundedness evaluation: {has_kb}; {online_evals.detail}; "
        f"{experiments.detail}", 50))

    # P2.18 - Semantic catalog search. PASS needs business context and search turned
    # on (GetCatalogDiscovery, shared with P1.22) and at least one asset returned by
    # SearchAssets (smallest valid request: MaxResults=1; no inputs are required).
    # SearchAssets items expose only Id, Name, Description, CreatedAt, UpdatedAt and
    # AssetTypeId, so business context on the asset itself cannot be verified here.
    discovery = get_catalog_discovery(region, glue)
    name18 = "Semantic catalog search"
    if call_failed(discovery):
        criteria.append(make_criterion(18, name18, False,
            f"glue GetCatalogDiscovery failed: {discovery.get('_code', 'unknown')}",
            30, undetermined=True))
    elif discovery.get("Mode") == "OPTED_OUT":
        criteria.append(make_criterion(18, name18, False,
            "Catalog business context and search mode is OPTED_OUT", 70))
    elif discovery.get("Mode") != "OPTED_IN":
        criteria.append(make_criterion(18, name18, False,
            f"glue GetCatalogDiscovery returned an unexpected mode: {discovery.get('Mode')}",
            30, undetermined=True))
    else:
        assets, err = _first_assets(glue)
        if err is not None:
            criteria.append(make_criterion(18, name18, False,
                f"glue SearchAssets failed: {err.get('_code', 'unknown')}",
                30, undetermined=True))
        elif assets:
            criteria.append(make_criterion(18, name18, True,
                "Business context and search is OPTED_IN and SearchAssets returned an asset. "
                "SearchAssets items expose only id, name, description, timestamps and asset "
                "type, so business context on the asset itself was not verified.", 55))
        else:
            criteria.append(make_criterion(18, name18, False,
                "Business context and search is OPTED_IN but SearchAssets returned no assets",
                65))

    # P2.19 - Managed context graph for agents (AWS Context). PASS needs at least one agent
    # context. The assessment cannot read what the context holds, so the evidence says so.
    contexts = ls.aws_context_agent_contexts(get_client, region)
    name19 = "Managed context graph for agents"
    if contexts.state == ls.UNKNOWN:
        criteria.append(make_criterion(19, name19, False, contexts.detail, 30, undetermined=True))
    elif contexts.present:
        criteria.append(make_criterion(19, name19, True,
            "AWS Context has at least one agent context. The definitions it holds were not read.", 60))
    else:
        criteria.append(make_criterion(19, name19, False, "AWS Context has no agent contexts", 70))

    return {"code": "P2", "name": "Semantic Context & Retrieval", "total": 19, "criteria": criteria}
