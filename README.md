# ParityGate

A laptop-sized AI prompt gateway, written first in Python and then migrated to
Rust **while live shadow traffic proves the two behave identically**. It builds
every idea from Anthropic's
[migrating an API to Rust](https://www.anthropic.com/research/migrating-api-to-rust)
article: shadow traffic, run-once-and-replay for a nondeterministic LLM, no double
billing, checkpoint diffing, privacy-safe fingerprints, and three verification loops.

```
 traffic generator ──► SHADOW PROXY :8000 ──► v1 Python :8001 ──► mock LLM :8003 (called ONCE)
  (messy prompts,          │  returns v1's answer to the client       │  bills to SQLite ledger
   emojis, tools)          │                                          ▼
                           └─(background)─► v2 Rust :8002 /internal/replay
                                            same request bytes + the SAME recorded LLM reply,
                                            dry run, never bills
                                                     │
                            blind verifier ◄─────────┘  compares 4 checkpoints + response,
                                 │                      stores only {stage, path, index, Δlen, tags}
                                 ▼
                     data/parity.db ──► dashboard  /  make next (agent brief)  /  CI parity gate
```

## Quickstart

Needs Python 3.10+ and a Rust toolchain (`brew install rust` or rustup).

```bash
make setup      # venv + deps + release build of v2
make up         # start mock LLM, v1, v2, proxy (detached; logs in .run/logs)
make traffic    # 20 req/s of messy traffic through the proxy (Ctrl-C to stop)
make dashboard  # http://127.0.0.1:8000/dashboard
make down       # stop everything
```

`make help` lists every target. `make status` shows what is running.

## Operating it

| Task | Command |
|---|---|
| Start / stop / inspect | `make up`, `make down`, `make status`, `make logs` |
| See it | open http://localhost:8000/dashboard — status, live request feed, bug list |
| Try one request by hand | dashboard → **Try a request** (presets for each quirk); shows Python's answer and Rust's verdict |
| Verdict for one request (API) | `curl localhost:8000/api/comparisons/<x-request-id>` |
| Send traffic | `make traffic RPS=20 COHORT=all\|casual\|power DURATION=0 SEED=` |
| Pause a cohort (Simpson's paradox) | run `make traffic COHORT=casual` and `make traffic COHORT=power` in two terminals, stop one |
| Inner loop (<1s) | `make check` — every golden case through both live services, with value diffs |
| Outer loop | `make next` — top fingerprint as an agent brief; `claude -p "$(make -s next)"` |
| Rebuild + restart v2 only | `make restart-v2` |
| Catch hardcoded config | `make rotate-tool-config` |
| Tests | `make test` (pytest + cargo test) |
| CI ratchet locally | `make ci-guardrails BASE=main` |
| Parity gate | `python -m tools.parity_gate --min-parity 100` |
| Benchmark | `make bench` (or `python -m tools.bench --path /internal/replay`) |
| Clear dashboard history | `make reset` (or the button) |
| Wipe everything | `make clean` |

Ports and wiring are environment variables, all optional:
`PARITYGATE_{PROXY,V1,V2,MOCK}_PORT`, `PARITYGATE_UPSTREAM_URL`, `PARITYGATE_V1_URL`,
`PARITYGATE_V2_URL`, `PARITYGATE_PARITY_DB`, `PARITYGATE_BILLING_DB`,
`PARITYGATE_SHADOW_TIMEOUT_S`, `PARITYGATE_MAX_INFLIGHT_SHADOW`,
`MOCK_MIN_LATENCY_MS`, `MOCK_MAX_LATENCY_MS`, `MOCK_FAILURE_RATE`.

## How each article idea maps to code

| Idea | Where |
|---|---|
| A 4-stage Messages API | `v1_python/stages/` ↔ `v2_rust/src/stages/` (validate, settings, prompt_build, output_parse) |
| Run once, replay | `proxy/app.py` records v1's LLM reply; `proxy/shadow.py` replays it to v2's `/internal/replay` |
| No double billing | only `v1_python/billing.py` writes; replay never bills; v2 refuses `PARITYGATE_V2_DRY_RUN=false` |
| Checkpointing | each stage emits a checkpoint; `proxy/verifier.py` stops at the first stage that differs |
| Privacy-safe fingerprints | verifier returns only stage, schema path (`tool_calls[*].arguments`), index, length delta; non-schema keys are redacted; tags are booleans (`proxy/features.py`) |
| Inner loop | `tools/check_parity.py` |
| Outer loop | `tools/next_fingerprint.py` → agent → `make restart-v2` → dashboard |
| Memory loop + CI ratchet | `CLAUDE.md`, `ci/check_locked_golden.py` (golden cases append-only), `ci/check_dual_change.py`, `.github/workflows/` |
| Load shedding | shadow work is bounded (`PARITYGATE_MAX_INFLIGHT_SHADOW`); overflow is recorded as `dropped`, never slows live traffic |

## The five planted Python quirks

| Quirk | v1 | What a naive Rust port does |
|---|---|---|
| Emoji escaping | `json.dumps` → `ensure_ascii` `\uXXXX` escapes | `serde_json` writes raw UTF-8 |
| Flag collision | thinking + `max_tokens < 100` → silently 150 | keeps 40 |
| Hidden whitespace | `system.rstrip()` only when `prompt_caching` | never strips |
| Dynamic tool config | fetches `web_search` description per request | hardcodes it |
| Banker's rounding | `round(2.5) == 2` | `.round()` gives 3 |

The full behavioural contract is in [docs/contract.md](docs/contract.md).

## What actually happened (git history)

Each step is a commit, so you can replay it: `git checkout v2-naive -- v2_rust && make restart-v2`.

| Commit / tag | Golden tests | Live shadow parity |
|---|---|---|
| `v2-naive`: first port | 21/25 (all failures: rounding) | — |
| `v2-tests-green`: rounding fixed | **25/25 green** | **76%**: 3 fingerprints |
| after `make rotate-tool-config` | still green | **71%**: a 4th fingerprint (hardcoded description) |
| fix `settings › max_tokens` | 26/26 | fingerprint → 0, but parity *drops* to 65%: fixing it unmasked requests that also diverge later (the verifier reports the first divergence only) |
| fix tool config, whitespace, escaping | 30/30 | **100%** on 748 comparisons, after another rotation |

Benchmark (`make bench`, M-series laptop, concurrency 32). Throughput is limited by the
shared single-process Python mock LLM, so CPU per request is the meaningful number:

| path | v1 CPU s / 1k req | v2 CPU s / 1k req |
|---|---|---|
| `/internal/replay` | 0.80 | 0.09 (≈9×) |
| `/v1/messages` (live, v1 also writes the ledger) | 3.43 | 0.13 (≈26×) |

## Break it on purpose (Phase 4)

```bash
git checkout -b demo/v1-only
# change any v1 behaviour, e.g. DEFAULT_MAX_TOKENS in v1_python/contract.py
git commit -am "v1: new default"
make ci-guardrails BASE=main     # FAIL: v1_python changed but v2_rust/src did not
make check                       # after `make up`: v1 and v2 now diverge
git checkout main && git branch -D demo/v1-only
```

Editing a recorded golden case fails the same way (`ci/check_locked_golden.py`).

## Layout

```
v1_python/        legacy service (FastAPI): contract, stages/, pipeline, billing, replay
v2_rust/          Rust port (axum + serde): same module layout, tests/golden.rs
mock_upstream/    nondeterministic mock LLM + rotating tool-config endpoint
proxy/            shadow proxy, blind verifier, feature tags, SQLite store
dashboard/        single-page live dashboard (served by the proxy)
traffic/          cohort-based messy traffic generator
tools/            devctl, check_parity, next_fingerprint, record_golden, parity_gate, bench
tests/            pytest suites + golden/cases/*.json (append-only)
ci/               guardrail scripts used by .github/workflows/guardrails.yml
```

## Troubleshooting

- **`port … already in use`**: something else holds the port; change it with `PARITYGATE_*_PORT`
  or stop it. `make status` shows which service.
- **Dashboard banner "can't reach the proxy"**: `make up`, then `make logs`.
- **`shadow_error: v2_unreachable`**: v2 is down or restarting. Those rows are excluded from
  parity, by design.
- **`make next` shows a fixed fingerprint**: it uses a 60s window; send fresh traffic.

## Security notes

Everything binds to 127.0.0.1. The debug header and `/internal/*` routes are internal
protocol: the proxy never forwards a client's debug header, but v1 and v2 should not be exposed directly.
