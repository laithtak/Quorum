# Changelog

All notable changes to Council AI (Quorum) are documented here.

## Unreleased

- Added Quorum Bench with eight protocols, local dataset adapters, resumable
  execution, resource controls and paired statistical reports. See the
  [CLI guide](benchmarks/README.md). No live inference by default.
- Cache identity includes history eligibility. Hits now recheck the deadline.

- Added [opt-in run budgets](docs/architecture/resource-management.md)
  with atomic attempt admission, context checks, deadline cleanup and an
  immutable spending summary. Budget exhaustion skips the session write.
  Ollama now receives the configured max_tokens just like other adapters.
  Judge recovery propagates local resource stops.

- Added [provider recovery](docs/architecture/provider-resilience.md),
  per-attempt cost and usage, optional circuit breakers and explicit fallback.
  Retry middleware now uses the same bounded transport policy.
- Empty panels fail before synthesis. Refusal-only and insufficient
  until-consensus runs can abstain. Errors no longer echo provider text.
  Treat numeric cost as a subtotal when pricing is incomplete.

- Structured consensus replaces free-text YES checks. See the [migration notes](docs/architecture/consensus.md) for stopping decisions and strict ballot handling.

- Added request-scoped execution records and cancellation for the shared
  collection and turn-streaming pipeline. Cached replies no longer add usage.
- Concurrent stale memory writes now raise StaleHistory (HTTP 409). Inspect
  result.usage instead of reading counters on configured counselors.

## [1.0.0] — 2025-06-25

### Added
- **CI/CD**: GitHub Actions for test matrix (Python 3.10–3.12), release pipeline, Docker image
- **Web UI**: FastAPI backend with WebSocket streaming, React + Tailwind frontend
- **Persona packs**: `debate`, `code_review`, `research`, `product`, `brainstorm` with `council packs` CLI
- **Synthesis strategies**: `single`, `voting`, `consensus`, `ranked` engines
- **Middleware**: logging, retry, cache, rate limiting via config
- **OpenRouter provider**: unified multi-model API support
- **Token tracking**: per-counselor usage and cost estimation in CLI and API
- **Conversation memory**: rolling summary for `council chat` sessions

### Changed
- `BaseProvider.complete()` now returns `CompletionResult` with usage metadata
- `SynthesisStrategy` enum retained for backward compatibility; delegates to synthesis engines
- Canonical package root: `council-ai/`

## [0.5.0] — Web UI preview

- FastAPI + React web interface with docker-compose

## [0.4.0] — Synthesis & packs

- Synthesis engine classes and persona packs

## [0.3.0] — Middleware & OpenRouter

- Middleware stack and OpenRouter provider

## [0.2.0] — Memory & usage

- Conversation memory and token/cost tracking

## [0.1.0] — Initial release

- Multi-round orchestrator, OpenAI/Anthropic/Google/Ollama providers, CLI
