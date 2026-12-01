"""Runtime configuration for the shadow proxy."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Mapping

DEFAULT_V1_URL = "http://127.0.0.1:8001"
DEFAULT_V2_URL = "http://127.0.0.1:8002"
DEFAULT_DB_PATH = "data/parity.db"
DEFAULT_PRIMARY_TIMEOUT_S = 10.0
DEFAULT_SHADOW_TIMEOUT_S = 5.0
DEFAULT_MAX_INFLIGHT_SHADOW = 64
DEFAULT_MAX_BODY_BYTES = 1024 * 1024
# Largest body the proxy may accept and still shadow: the replay envelope (base64, 4/3
# larger) must fit v2's 4 MiB transport limit (v2_rust/src/routes.rs TRANSPORT_BODY_LIMIT).
MAX_SHADOWABLE_BODY_BYTES = 2 * 1024 * 1024


def _env_positive(env: Mapping[str, str], name: str, default: float, cast: type = float) -> Any:
    raw = env.get(name)
    if raw is None:
        return cast(default)
    try:
        value = cast(raw)
    except ValueError:
        raise ValueError(f"{name} must be a {cast.__name__}, got {raw!r}") from None
    if value <= 0:
        raise ValueError(f"{name} must be positive, got {value}")
    return value


@dataclass(frozen=True)
class ProxyConfig:
    v1_url: str
    v2_url: str
    db_path: str
    primary_timeout_s: float
    shadow_timeout_s: float
    max_inflight_shadow: int
    max_body_bytes: int

    def __post_init__(self) -> None:
        if self.max_body_bytes > MAX_SHADOWABLE_BODY_BYTES:
            raise ValueError(
                f"PARITYGATE_PROXY_MAX_BODY_BYTES={self.max_body_bytes} exceeds {MAX_SHADOWABLE_BODY_BYTES}: "
                "larger bodies could not be replayed to v2"
            )

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "ProxyConfig":
        return cls(
            v1_url=env.get("PARITYGATE_V1_URL", DEFAULT_V1_URL).rstrip("/"),
            v2_url=env.get("PARITYGATE_V2_URL", DEFAULT_V2_URL).rstrip("/"),
            db_path=env.get("PARITYGATE_PARITY_DB", DEFAULT_DB_PATH),
            primary_timeout_s=_env_positive(env, "PARITYGATE_PRIMARY_TIMEOUT_S", DEFAULT_PRIMARY_TIMEOUT_S),
            shadow_timeout_s=_env_positive(env, "PARITYGATE_SHADOW_TIMEOUT_S", DEFAULT_SHADOW_TIMEOUT_S),
            max_inflight_shadow=_env_positive(env, "PARITYGATE_MAX_INFLIGHT_SHADOW", DEFAULT_MAX_INFLIGHT_SHADOW, int),
            max_body_bytes=_env_positive(env, "PARITYGATE_PROXY_MAX_BODY_BYTES", DEFAULT_MAX_BODY_BYTES, int),
        )
