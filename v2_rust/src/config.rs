//! Runtime configuration, read once from the environment at startup.

use std::env;
use std::time::Duration;

const DEFAULT_PORT: u16 = 8002;
const DEFAULT_UPSTREAM_URL: &str = "http://127.0.0.1:8003";
const DEFAULT_UPSTREAM_TIMEOUT_S: f64 = 5.0;

#[derive(Debug, Clone)]
pub struct ServiceConfig {
    pub port: u16,
    pub upstream_url: String,
    pub upstream_timeout: Duration,
}

fn parse_var<T: std::str::FromStr>(name: &str, default: T) -> Result<T, String> {
    match env::var(name) {
        Err(_) => Ok(default),
        Ok(raw) => raw.trim().parse().map_err(|_| format!("{name} has an invalid value: {raw:?}")),
    }
}

impl ServiceConfig {
    pub fn from_env() -> Result<Self, String> {
        // v2 has no billing ledger: it is a shadow. Refuse to pretend otherwise.
        let dry_run: bool = parse_var("PARITYGATE_V2_DRY_RUN", true)?;
        if !dry_run {
            return Err("PARITYGATE_V2_DRY_RUN=false is not supported: v2 never writes the billing ledger".into());
        }
        let timeout_s: f64 = parse_var("PARITYGATE_UPSTREAM_TIMEOUT_S", DEFAULT_UPSTREAM_TIMEOUT_S)?;
        if !(timeout_s.is_finite() && timeout_s > 0.0) {
            return Err(format!("PARITYGATE_UPSTREAM_TIMEOUT_S must be positive, got {timeout_s}"));
        }
        let upstream_url = env::var("PARITYGATE_UPSTREAM_URL").unwrap_or_else(|_| DEFAULT_UPSTREAM_URL.to_owned());
        Ok(Self {
            port: parse_var("PARITYGATE_V2_PORT", DEFAULT_PORT)?,
            upstream_url: upstream_url.trim_end_matches('/').to_owned(),
            upstream_timeout: Duration::from_secs_f64(timeout_s),
        })
    }
}
