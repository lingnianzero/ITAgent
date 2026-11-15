"""Compatibility access to the bundled tomato domain definition."""

from functools import lru_cache
from pathlib import Path

from domain_config import DomainSpec

TOMATO_CONFIG = Path(__file__).resolve().parent / "domains" / "tomato.toml"


@lru_cache(maxsize=1)
def get_tomato_spec() -> DomainSpec:
    return DomainSpec.from_toml(TOMATO_CONFIG)
