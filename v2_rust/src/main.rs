use std::net::SocketAddr;
use std::process::ExitCode;
use std::sync::Arc;

use paritygate_v2::config::ServiceConfig;
use paritygate_v2::routes::{router, AppState};
use paritygate_v2::upstream::{HttpCompletionSource, HttpToolConfigSource};
use tracing_subscriber::EnvFilter;

const BIND_HOST: [u8; 4] = [127, 0, 0, 1];

async fn shutdown_signal() {
    let ctrl_c = async {
        let _ = tokio::signal::ctrl_c().await;
    };
    let mut terminate = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
        .expect("installing a SIGTERM handler cannot fail on unix");
    tokio::select! {
        _ = ctrl_c => {},
        _ = terminate.recv() => {},
    }
}

#[tokio::main]
async fn main() -> ExitCode {
    tracing_subscriber::fmt().with_env_filter(EnvFilter::try_from_default_env().unwrap_or_else(|_| "info".into())).init();

    let config = match ServiceConfig::from_env() {
        Ok(config) => config,
        Err(message) => {
            tracing::error!("invalid configuration: {message}");
            return ExitCode::FAILURE;
        }
    };
    let client = match reqwest::Client::builder().timeout(config.upstream_timeout).build() {
        Ok(client) => client,
        Err(error) => {
            tracing::error!("cannot build HTTP client: {error}");
            return ExitCode::FAILURE;
        }
    };
    let state = Arc::new(AppState {
        tool_config: HttpToolConfigSource::new(client.clone(), &config.upstream_url),
        completion: HttpCompletionSource::new(client, &config.upstream_url),
    });

    let address = SocketAddr::from((BIND_HOST, config.port));
    let listener = match tokio::net::TcpListener::bind(address).await {
        Ok(listener) => listener,
        Err(error) => {
            tracing::error!("cannot bind {address}: {error}");
            return ExitCode::FAILURE;
        }
    };
    tracing::info!("v2 listening on http://{address} (dry run: never bills)");
    if let Err(error) = axum::serve(listener, router(state)).with_graceful_shutdown(shutdown_signal()).await {
        tracing::error!("server error: {error}");
        return ExitCode::FAILURE;
    }
    ExitCode::SUCCESS
}
