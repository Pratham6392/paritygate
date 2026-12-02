# ParityGate

A small project for practicing a risky kind of change: rewriting a live service in
another language without changing what it does.

There's an LLM gateway API written in Python, and a port of it in Rust. To check the
port, every request goes to the Python service as normal, and a copy is replayed
against the Rust service in the background. The two results are compared step by
step, and a dashboard shows where they disagree.

It's based on Anthropic's write-up on
[migrating an API to Rust](https://www.anthropic.com/research/migrating-api-to-rust),
scaled down so the whole thing runs on a laptop.

## How it works

```
client ──▶ proxy :8000 ──▶ Python v1 :8001 ──▶ mock LLM :8003
              │              (real answer, billed)
              │
              └── in the background ──▶ Rust v2 :8002
                  same request + the same LLM reply
                  (no LLM call, no billing)
                              │
                  compare both results ──▶ SQLite ──▶ dashboard
```

1. The proxy forwards the request to the Python service and returns its answer to
   the client straight away.
2. Python calls the LLM once. The proxy keeps a copy of that reply.
3. The proxy replays the original request bytes, plus the recorded LLM reply, against
   Rust. Rust never calls the LLM, so the model's randomness can't cause false
   differences. It also never writes to the billing table, so nobody is charged twice.
4. Both services report what they produced at each of four steps: validate input,
   resolve settings, build the prompt, parse the LLM output. The proxy finds the
   first step where they differ.
5. Only the location of a difference gets stored (step, field path, character index,
   length change), along with a few yes/no tags such as "has emoji" or "uses tools".
   Request text never reaches the database.

Each distinct location gets an ID, so a thousand failures caused by one bug show up
as a single row on the dashboard.

## The API

`POST /v1/messages` takes a chat request (messages, an optional system prompt, tools,
thinking mode, prompt caching, max_tokens) and returns the reply, any tool calls and
the cost. The full contract, including the order of validation checks and every error
code, is in [docs/contract.md](docs/contract.md).

The Python service has five quirks on purpose. They're the kind of behaviour that's
easy to miss when porting:

- `json.dumps` escapes non-ASCII characters, so an emoji in tool arguments comes out
  as `\u` escape codes rather than the raw character.
- With thinking mode on, a `max_tokens` below 100 is silently raised to 150.
- Trailing whitespace is stripped from the system prompt, but only when prompt
  caching is on.
- The `web_search` tool description is fetched from a config endpoint on every
  request.
- Cost uses Python's `round()`, which rounds half to even (2.5 becomes 2).

## What happened during the port

The first Rust version passed 21 of 25 tests. All four failures were the rounding
quirk, so that was fixed and the tests went green. Under live traffic, though, it
matched Python on only 76% of requests: the other quirks only show up with certain
combinations of input, which the tests didn't cover. Rotating the tool config then
exposed the hardcoded description.

Every difference was fixed the same way: add a test case that reproduces it, watch it
fail, fix the Rust code, restart. After four fixes the match rate was 100% on fresh
traffic. Each step is its own commit, and the first draft is tagged `v2-naive` if you
want to watch it fail.

Rust used about 9x less CPU per request on the replay path and about 26x less on the
live path (`make bench`). Raw throughput isn't a fair comparison here, since both are
limited by the single-process mock LLM.

## Running it

You need Python 3.10+ and a Rust toolchain.

```bash
make setup     # virtualenv, Python deps, release build of the Rust service
make up        # start all four services in the background
make traffic   # send 20 requests/second of generated traffic (Ctrl-C to stop)
```

Then open http://localhost:8000/dashboard, and run `make down` when you're done.

The dashboard shows the overall match rate, a live feed of requests with their result,
the list of differences found, and match rates broken down by request type. There's
also a form for sending a single request and seeing Python's answer next to Rust's
verdict.

Other commands:

```
make check               run every test case through both services, print the diffs
make next                describe the most common difference, ready for a coding agent
make restart-v2          rebuild and restart only the Rust service
make test                Python and Rust test suites
make bench               compare CPU use and latency of the two services
make rotate-tool-config  change the web_search description
make help                everything else
```

## Test cases and CI

`tests/golden/cases/` holds pairs of requests and LLM replies, together with the
output Python produced for them. Both implementations have to reproduce these exactly.
New cases are recorded from the Python service with
`python -m tools.record_golden <file>`.

Two checks run on pull requests:

- Existing test cases can't be edited or deleted, only added. Otherwise the easiest
  way to make a failing port pass would be to change the expected output.
- A change under `v1_python/` has to come with a change under `v2_rust/src/`.

Each check can be overridden with a PR label when a person decides it's fine. The main
CI workflow also starts both services, sends traffic, and fails if the match rate is
below 100%.

`CLAUDE.md` has the rules for coding agents working on the port.

## Layout

```
v1_python/      Python service (FastAPI)
v2_rust/        Rust service (axum, serde), one file per step like the Python side
proxy/          proxy, comparison logic, SQLite storage
dashboard/      single-page dashboard served by the proxy
mock_upstream/  fake LLM and tool-config endpoint
traffic/        traffic generator
tools/          process manager and helper scripts
tests/          Python tests and the golden test cases
ci/             scripts used by the GitHub workflows
docs/           API contract
```

Everything listens on 127.0.0.1. The `/internal` routes are meant for the proxy only
and shouldn't be exposed.
