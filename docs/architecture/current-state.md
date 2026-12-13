# Execution today

Snapshot at e2e97a9. Paths below are relative to council-ai/council unless noted.

```mermaid
flowchart TD
  React -->|REST and WebSocket| FastAPI
  FastAPI --> SessionStore
  SessionStore --> Config
  CLI --> Config
  SDK --> Config
  Config --> Orchestrator
  Orchestrator <--> Memory
  Orchestrator --> Rounds
  Rounds --> Judge
  Rounds --> Synthesis
  Judge --> Synthesis
  Rounds --> Counselor
  Judge --> Counselor
  Synthesis --> Counselor
  Counselor --> Middleware
  Middleware --> Provider
```

## Compatibility boundary

The distribution declares version 1.0.0. The public Python surface in
[__init__.py](../../council-ai/council/__init__.py) includes build_quick,
load_config, build_from_dict, provider factories, packs and synthesis classes.
The council console script uses Typer. JSON configuration, optional YAML,
role packs and overrides converge on config.py. Provider keys resolve from
the environment. The package requires the OpenAI, Anthropic and Google SDKs
even for local use. Web dependencies are optional and the web application
lives outside the wheel's council package discovery pattern.

## One question

1. Orchestrator.deliberate resets counselor usage and prepends optional
   memory to the question. ConversationMemory retains exchanges and compresses
   a derived view for subsequent requests.
2. Sequential counselors see earlier replies immediately. Parallel counselors
   receive copies of the same starting list. Results are collected in roster
   order. Later rounds inherit attributed turns, so these rounds cannot be
   counted as independent votes.
3. Counselor.respond builds role instructions, calls through optional
   middleware and adds available usage. Configuration supports retry, cache,
   rate limiting and logging. BaseProvider.complete returns CompletionResult
   with text and optional usage. Adapters cover OpenAI (including custom
   endpoints), Anthropic, Google, Ollama and OpenRouter.
4. Fixed rounds or an optional judge control stopping. The judge and the
   consensus synthesis strategy share check_consensus. Single, voting,
   ranked and consensus synthesis can incur different additional calls.
5. DeliberationResult includes turns, final_response, rounds_completed,
   usage and total_cost_usd. The streaming path separately implements the loop
   and yields TurnRecord objects followed by a string. Preserve both shapes.

## Service boundary

React's App.jsx fetches provider and pack metadata, configures a session
and connects to /ws/{session_id}. The REST council routes expose configure,
ask and config read/update. Updating configuration replaces the orchestrator
while retaining memory. The socket handler accesses private usage aggregation.
The process-global store is cleared on shutdown. /health returns a constant
status without checking dependencies. See the [risk register](../audits/repository-audit.md).
