"""Runtime configuration for the v1 service, read once from the environment at startup."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

DEFAULT_UPSTREAM_URL = "http://127.0.0.1:8003"
DEFAULT_UPSTREAM_TIMEOUT_S = 5.0
DEFAULT_BILLING_DB = "data/billing.db"


def _env_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number, got {raw!r}") from None
    if value <= 0:
        raise ValueError(f"{name} must be positive, got {value}")
    return value


@dataclass(frozen=True)
class ServiceConfig:
    upstream_url: str
    upstream_timeout_s: float
    billing_db_path: str

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "ServiceConfig":
        return cls(
            upstream_url=env.get("PARITYGATE_UPSTREAM_URL", DEFAULT_UPSTREAM_URL).rstrip("/"),
            upstream_timeout_s=_env_float(env, "PARITYGATE_UPSTREAM_TIMEOUT_S", DEFAULT_UPSTREAM_TIMEOUT_S),
            billing_db_path=env.get("PARITYGATE_BILLING_DB", DEFAULT_BILLING_DB),
        )
