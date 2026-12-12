"""
DAFM — Relevance Engine Package

Service discovery, validation, classification, and config loading.
"""
from dafm.relevance_engine.config_loader import load_relevance_config
from dafm.relevance_engine.regional import (
    load_regional_availability,
    regional_exclusion_reason,
)

__all__ = [
    "load_relevance_config",
    "load_regional_availability",
    "regional_exclusion_reason",
]
