//! ParityGate v2 — the Rust port of the Messages API.
//!
//! Module layout mirrors `v1_python/` one-to-one so a divergence in a stage
//! points at exactly one file on each side.

pub mod config;
pub mod contract;
pub mod errors;
pub mod pipeline;
pub mod pricing;
pub mod py_json;
pub mod replay;
pub mod routes;
pub mod stages;
pub mod strict_json;
pub mod text;
pub mod upstream;
