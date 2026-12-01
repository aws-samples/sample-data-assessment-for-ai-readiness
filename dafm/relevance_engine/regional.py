"""
DAFM Relevance Engine: regional availability rule.

Some capabilities only run in certain AWS Regions. ``dafm_config/regional_availability.yaml``
maps a criterion key (for example ``"P7.16"``) to the Regions where its capability runs. If the
assessed Region is not in that list, the criterion is not applicable there.

The loader follows the same path-resolution style as ``dafm.taxonomy_loader``
(CWD-relative first, then the package root) and fails soft: a missing or
unreadable file, or a missing PyYAML, means no criterion is region-restricted.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Optional


def _candidate_paths() -> list[Path]:
    """Candidate locations for ``regional_availability.yaml`` in priority order."""
    return [
        Path("dafm_config/regional_availability.yaml"),
        Path(__file__).resolve().parent.parent.parent
        / "dafm_config"
        / "regional_availability.yaml",
    ]


@lru_cache(maxsize=1)
def load_regional_availability() -> dict:
    """Return ``{criterion_key: [region, ...]}``, or ``{}`` if unavailable.

    The result is cached; call ``load_regional_availability.cache_clear()`` to
    pick up on-disk edits.
    """
    path = next((p for p in _candidate_paths() if p.exists()), None)
    if path is None:
        return {}
    try:
        import yaml

        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        str(key): [str(r) for r in regions]
        for key, regions in data.items()
        if isinstance(regions, list)
    }


def regional_exclusion_reason(criterion_key: str, region: Optional[str]) -> Optional[str]:
    """Return an exclusion reason if the criterion does not run in ``region``.

    Returns ``None`` when the criterion has no entry, when no Region is given,
    or when the Region is listed.
    """
    if not region:
        return None
    allowed = load_regional_availability().get(criterion_key)
    if allowed is None or region in allowed:
        return None
    return f"capability not available in {region}"
