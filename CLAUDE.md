# ParityGate — rules for coding agents

This repo migrates a Python service (`v1_python/`, the **source of truth**) to Rust
(`v2_rust/`) while shadow traffic proves they behave identically. Read this before
touching either side. These rules exist because each one was broken at least once.

## Non-negotiable rules

1. **v1 is the reference.** When v1 and v2 disagree, v2 is wrong — even when v1's
   behaviour looks like a bug. Never "fix" v1 to match v2.
2. **Golden cases are append-only.** Never edit or delete anything in `tests/golden/cases/`.
   Reproduce a bug by adding a NEW case, then record v1's output with
   `python -m tools.record_golden <file>`. Never hand-write an `expected` block.
   (CI enforces this: `ci/check_locked_golden.py`.)
3. **Never hardcode what v1 fetches at runtime.** The `web_search` description comes
   from `GET /internal/tool-config` on every request and rotates. A hardcoded string
   passes for a while, then breaks. (Caught by `quirk_tool_config_is_fetched_not_hardcoded`
   and `make rotate-tool-config`.)
4. **Changing v1 behaviour requires the same change in v2** in the same PR, plus a new
   golden case. (CI enforces this: `ci/check_dual_change.py`.)
5. **No user text in logs, fingerprints or tags.** `proxy/verifier.py` returns structure
   only (stage, schema path, index, length delta). Keep it that way.
6. **Mirror the layout.** `v1_python/stages/X.py` ↔ `v2_rust/src/stages/X.rs`. One stage per file.

## Python-isms the port must reproduce (all are deliberate)

| Behaviour in v1 | Rust equivalent |
|---|---|
| `json.dumps(args, separators=(",", ":"))` → `ensure_ascii` escapes (`🔥` → `\ud83d\udd25`, DEL → `\u007f`), float `repr` (`2.5e-07`) | `py_json::dumps_compact` |
| `thinking_mode` + `max_tokens < 100` → silently 150 | `settings::resolve_max_tokens` |
| system prompt `.rstrip()` only when `prompt_caching` | `prompt_build::render_system` |
| `round()` is half-to-even (`round(2.5) == 2`) | `f64::round_ties_even` |
| `str.strip()` whitespace includes U+001C–U+001F | `text::py_strip` / `py_rstrip` |
| `len(str)` counts code points, not bytes | `text::char_len` |
| JSON: no NaN/Infinity, ints beyond u64 become floats, depth ≤ 64 | `strict_json::parse_strict` |
| validation: fixed order, first error wins, unknown fields reported alphabetically | `stages/validate.rs` |

The full contract is in `docs/contract.md`.

## The loop

```bash
make up                 # mock LLM, v1, v2, proxy
make traffic            # in another terminal: live shadow traffic
make next               # brief for the top fingerprint (outer loop)
# add a golden case that reproduces it, then:
python -m tools.record_golden tests/golden/cases/<new>.json
make test-rust          # must fail first, then pass after your fix
make check              # inner loop: every golden case through both services, <1s
make restart-v2         # rebuild + restart v2; the fingerprint should drop to 0
```

Done means: `make test` green, `make check` green, and `python -m tools.parity_gate`
passing on fresh traffic (including after `make rotate-tool-config`).
