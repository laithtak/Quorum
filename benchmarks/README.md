# Quorum Bench

Evaluate inference strategies on identical task inputs. The default experiment
replays scripts and failure injections. It cannot establish model quality.

## Keyless quickstart

From the repository root on Linux or macOS with Python 3.10–3.12, install
the SDK once. Fixtures and example configs live in this repository. No
dataset downloader, plotting package, model weights or API keys are needed.

```bash
python -m pip install -e ./council-ai
council bench list
council bench validate --config benchmarks/configs/offline.json
council bench run --config benchmarks/configs/offline.json --out benchmarks/results/demo
council bench report benchmarks/results/demo
council bench compare benchmarks/results/demo single_cheap quorum_consensus
```

Use a new directory per experiment. Repeat the run command with --resume
after interruption. The runner validates inputs, source digest, environment
and checkpoints. Keep outputs under the ignored results directory.
The initial run produces 56 synthetic quality trials across eight strategies,
ten provider replays and ten resource replays. Seven consensus decisions
are checked alongside their independent reference scores.

| Output | Use |
|---|---|
| manifest.json | Versions, runtime, configuration, selected IDs, hashes, timing and bounds |
| predictions.jsonl | Trial records including failures, held spend, initial correctness, model slots, attempt references and opt-in text |
| checkpoints/ | Private per-trial recovery files. Retain for resume |
| metrics.json | Per-strategy and subgroup measures, paired intervals, contingency tests, fronts and invariant checks |
| comparison.csv | One summary row per quality strategy |
| report.md | Reviewable comparison and caveats |

Publish compact reports together with the manifest only after checking
dataset rights and identifiers. Raw text can contain private data. Never
commit credentials, private snapshots or live predictions. The checked-in
synthetic config explicitly enables raw answers. Local files default to
masked text. Names, categories, difficulty labels, model IDs and case IDs
must be public-safe pseudonyms. Hashes are identifiers, not anonymization.

## Local snapshots

Supply --data FILE for local adapters. Set adapter to json (array) or jsonl
(one object per line), revision and split in the experiment JSON. Each file
represents a single dataset revision and split. Example case:

```json
{"schema_version":1,"id":"example-01","dataset":"arithmetic","revision":"demo1","split":"test","category":"math","prompt":"Return only the result of 2 + 2.","reference":"4","method":"numeric","source":"original demonstration"}
```

Optional fields include difficulty, metadata, evidence, policy and tolerance.
Evidence is evaluator-only. Put authorized passages explicitly in the prompt
for grounded tasks. Methods are exact, normalized, numeric, tolerance,
choice, json, status, agreement and resources. The last three are execution
checks and must be in their own dataset. JSON references are strings.
Per-case policies can tighten numerical limits. Case IDs must be unique.
Without live authorization a non-fixture dataset runs a constant control
that answers "offline". This tests plumbing only.

### Established adapters and provenance

Provide authorized local JSON arrays or JSONL exports. The adapters expect
one split per file. Pin the revision to the export's upstream commit or a
local snapshot ID and archive its provenance. The manifest adds a parsed
dataset digest. No third-party dataset is bundled or downloaded.

| Adapter | Public source and license metadata | Required fields |
|---|---|---|
| gsm8k | [openai/gsm8k](https://huggingface.co/datasets/openai/gsm8k), MIT, main train or test | question, answer with final #### delimiter |
| mmlu_pro | [TIGER-Lab/MMLU-Pro](https://huggingface.co/datasets/TIGER-Lab/MMLU-Pro), MIT, test or validation | question, options, answer letter, optional category |
| truthfulqa | [truthfulqa/truthful_qa](https://huggingface.co/datasets/truthfulqa/truthful_qa/blob/main/README.md), Apache-2.0, multiple_choice validation | question, mc1_targets.choices and labels with a single positive |

These are generated-answer evaluations. Original option order is retained.
Audit position bias, especially in MC1. Avoid equating these scores with
official likelihood-based benchmarks. Verify upstream terms for your use.
[GPQA](https://huggingface.co/datasets/Idavidrein/gpqa) requires accepting
access conditions and restricts publishing examples. It is deferred.
[HumanEval](https://huggingface.co/datasets/openai/openai_humaneval) is MIT
and exposes test tasks. No execution sandbox is supplied. Generated code
must never be run on the host. Enterprise evidence scoring remains future work.

## Live pilot preparation

The [pilot](configs/pilot.json) samples 30 cases without replacement from a
local GSM8K main test export. Set its revision to your immutable snapshot.
Five strategies × 30 inputs × $0.05 per trial gives a conservative **$7.50**
admission ceiling across 150 trials and 1,050 allocated attempts. These
bounds include headroom. Expected expenditure requires measured token lengths.
At 256 output tokens per attempt an oversized judge or synthesis can fail.
Record that outcome. Review pricing, privacy, model availability and endpoint
access before any live run.

Version 1 standard text rates per million input/output tokens use
[GPT-4.1 mini](https://developers.openai.com/api/docs/models/gpt-4.1-mini)
at $0.40/$1.60 and [GPT-4.1](https://developers.openai.com/api/docs/models/gpt-4.1)
at $2/$8. The config uses the 2025-04-14 snapshots. No cache discount assumed.
Replace stale rates and increment their version before revalidating.

```bash
council bench validate --config benchmarks/configs/pilot.json --data /path/to/test.jsonl
```

Validation displays the effective experiment, bounds and experiment digest
without constructing provider clients. Only an authorized operator should
set OPENAI_API_KEY and run with the same configuration, data, a fresh --out
directory and --authorize-live followed by that exact digest. Treat every
new directory as a separate potential charge. The digest confirms intent,
not organizational access control. No paid workflow runs in CI.

See [architecture](../docs/architecture/benchmarking.md) and
[methodology and decision gate](../docs/benchmark-methodology.md).
