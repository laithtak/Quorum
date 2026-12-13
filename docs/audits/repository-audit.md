# Quorum baseline · 13 December 2026

Reviewed main at e2e97a9eef361528faa126c53fac70d64f5b3cf3.
GitHub returned no open issues or PRs at inspection. The only other fetched
branch, docs/quorum-source-install, was merged via [#1](https://github.com/laithtak/Quorum/pull/1).
That work corrected installation guidance and Ruff violations. Earlier key
handling changes favor environment credentials. No unmerged remote tip found.

## Reproduction

Python 3.12.16. From council-ai install editable .[dev] plus build and
coverage. The initial pytest run had 54 passes and nine failures during
client construction in this SOCKS proxy environment. Installing socksio
locally resolved them without repository changes.

| Check | Measured result |
|---|---|
| python -m coverage run --source=council -m pytest -q | 63 passed, one warning, 12.09 seconds |
| python -m coverage report | 71% statement coverage across council, 305 of 1,070 missed. orchestrator.py alone 93% |
| ruff check council tests | Passed |
| ruff format --check council tests | Failed, 15 would change and 27 unchanged |
| python -m build --no-isolation | Built 1.0.0 sdist and wheel |
| npm install --ignore-scripts then npm run build in web/frontend | Vite 5.4.21 built 31 modules in 5.64 seconds |
| python -m compileall -q council-ai web/api from root | Passed syntax compilation |
| [Main CI](https://github.com/laithtak/Quorum/actions/runs/49097560567) | Successful push workflow |

No Docker CLI available. No configured type check, frontend lint/test script
or dedicated API suite found. Compilation and bundling do not exercise HTTP,
WebSocket or container behavior. No paid calls, load trials, security probes
or quality benchmarks performed. No frontend lockfile tracked. Dependency
resolution may change results.

## Prioritized technical debt

Paths below use SDK module names or repository paths. Impact reflects
potential consequences in a shared deployment. Effort is relative to one
scoped change. Value reflects risk reduced or downstream work enabled.
These are source review findings, not a penetration test.

| Priority and severity | Evidence and consequence | Effort / value | Action and roadmap ID |
|---|---|---|---|
| P0 critical if public | web/api/routes/council.py accepts config. config.py pairs server credentials with configurable base URLs used by multiple adapters. Untrusted destinations could receive sensitive requests. | M / high | Restrict destinations server-side and enforce outbound policy before exposure (16) |
| P0 high | web/api/main.py enables wildcard origins. REST and WS handlers show no ownership checks. Config reads return stored input including any ignored inline fields. | L / high | Authenticate both transports, scope reads and writes, redact responses and validate origins (16) |
| P0 high before release | pyproject.toml and release.yml still target council-ai. [PyPI metadata](https://pypi.org/pypi/council-ai/json) reported 0.0.29 with source chain-ml/council. README warns users. | M / high | Keep source install, verify ownership and test a distinct distribution before publishing (19) |
| P1 high | consensus.py searches for a case-insensitive whole word. “No, I cannot say yes” qualifies. Both stopping and ConsensusChecker depend on it. | S / high | Validate structured verdict and preserve uncertainty (03) |
| P1 high | web/api/session.py stores UUID keys in a process dictionary without expiry. Restart loses memory and replicas diverge. | L / high | Bound retention and persist session revisions (11) |
| P1 high | orchestrator.py resets counselor counters and shares session memory. Overlapping calls can misattribute charges or reorder exchanges. | M / high | Interleave requests in tests and isolate state (02, 04) |
| P1 high | memory.py limits a history view only while more than two messages remain. Current turns accumulate across rounds. A round cap cannot bound total context. | M / high | Check history, instructions, proposals and reserved output before each call (05) |
| P1 high | Both round methods log exceptions and insert generic failure text as normal replies. Raw exception strings are not the candidate text. | M / high | Separate errors from votes and sanitize logs (04) |
| P1 high | usage.py uses substring pricing and fallback rates of 1 and 3 USD per million tokens. Completion usage is optional. | M / high | Distinguish unknown prices from estimates and billed costs (05) |
| P1 high | middleware/cache_mw.py hashes model and messages without tenant, endpoint or sampling settings. Shared cache entries may cross policy boundaries. | M / high | Scope keys and test isolation before sharing caches (16) |
| P1 high | .github/workflows/ci.yml runs Ruff and pytest on Python 3.10–3.12 only. Release builds are separate. | M / high | Add API contracts, frontend tests and builds, package and container smoke checks (13, 15, 18, 19) |
| P1 high | Tests cover orchestration behavior but no tracked paired quality evaluation or raw predictions establish gains. | M / high | Start deterministic Bench fixtures, then compare blinded held-out cases under equal constraints (06) |
| P2 medium | providers/base.py returns a completed result. deliberate_stream yields completed turns and final text. WS cannot establish time to first provider token. | L / high | Introduce provider deltas and parity tests (13) |
| P2 medium | Both Compose variants run Vite separately. vite.config.js proxies to localhost inside the frontend container. The web image copies dist but main.py does not mount it. | S / high | Test service DNS and browser delivery end to end (19) |

See [current architecture](../architecture/current-state.md) and
[implementation dependencies](../roadmap.md). The most urgent operating
constraint is to keep the service restricted to trusted users and networks.
