"""Quorum Bench smoke suite and independent scientific invariants."""

import asyncio
import json
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from council import Budget, Counselor, MiddlewareStack, Orchestrator
from council.bench import runner
from council.bench.data import Case, Experiment, Stimulus, dataset, external, normalize
from council.bench.prediction import Prediction, evaluate
from council.bench.report import frontier, load, paired, report, summarize
from council.bench.strategies import Script, strategy
from council.cli import app
from council.middleware.cache_mw import CacheMiddleware

ROOT = Path(__file__).resolve().parents[2] / "benchmarks"
FIX = ROOT / "fixtures"
CONFIG = ROOT / "configs/offline.json"
PILOT = ROOT / "configs/pilot.json"


def config(**kw):
    return Experiment.model_validate(dict(json.loads(CONFIG.read_text()), **kw))


def case(**kw):
    return Case.model_validate(
        {
            "id": "q1",
            "prompt": "prompt",
            "dataset": "demo",
            "category": "math",
            "split": "test",
            "source": "owner",
            "revision": "v1",
            "reference": "secret-reference",
            **kw,
        }
    )


def local(tmp_path, count=3):
    path = tmp_path / "data.jsonl"
    path.write_text("".join(case(id=f"id{i}").model_dump_json() + "\n" for i in range(count)))
    return path


def trial(i=0, **kw):
    return Prediction(
        experiment="x",
        key=str(i),
        case_id=str(i),
        dataset="d",
        revision="v",
        category="cat",
        difficulty=None,
        strategy="s",
        repetition=0,
        input_hash="h",
        policy=Budget(),
        timestamp="t",
        **kw,
    )


@pytest.mark.parametrize(
    ("text", "method", "expected"),
    [
        ("  Ab C ", "normalized", "ab c"),
        ("a ", "exact", "a "),
        ("1,230.50", "numeric", "2461/2"),
        ("-3/4", "numeric", "-3/4"),
        ("Answer: (C)", "choice", "C"),
        ("a.", "choice", "A"),
        (" .50 ", "numeric", "1/2"),
        ('{"b":1,"a":2}', "json", '{"a": 2, "b": 1}'),
    ],
)
def test_normalization(text, method, expected):
    assert normalize(text, method) == expected


@pytest.mark.parametrize(
    ("method", "answer", "reference"),
    [
        ("choice", "A or B", "B"),
        ("numeric", "1 and 4", "4"),
        ("numeric", "1,23", "123"),
        ("numeric", "1/0", "0"),
        ("json", '{"a":1,"a":2}', "{}"),
        ("json", "NaN", "{}"),
        ("json", "oops", "{}"),
    ],
)
def test_invalid(method, answer, reference):
    assert evaluate(case(method=method, reference=reference), answer, {}) == (False, True, None)


def test_scoring():
    c = case(method="tolerance", reference="0.5", tolerance=0.01)
    assert evaluate(c, "49/100", {})[0] and not evaluate(c, ".48", {})[0]
    assert evaluate(c, "", {}) == (False, False, None)
    for key in ("agreement", "status"):
        assert evaluate(case(method=key, reference="ok"), "", {key: "ok"})[0]
    with pytest.raises(ValueError):
        case(method="resources", reference="{}")
    with pytest.raises(ValueError):
        case(prompt="  ")


@pytest.mark.parametrize("adapter", ["json", "jsonl"])
def test_sample_and_isolation(tmp_path, adapter):
    cfg = config(adapter=adapter, sample=3)
    path = local(tmp_path, 10)
    if adapter == "json":
        path.write_text(json.dumps([json.loads(x) for x in path.read_text().splitlines()]))
    items, h = dataset(cfg, path)
    assert dataset(cfg, path) == (items, h)
    assert dataset(config(adapter=adapter, sample=3, seed=4), path)[0] != items
    assert all("secret-reference" not in i.stimulus.model_dump_json() for i in items)
    assert items[0].case.source == "owner"
    with pytest.raises(ValueError):
        dataset(config(adapter=adapter, split="dev"), path)
    with pytest.raises(ValueError):
        dataset(config(adapter=adapter, max_cases=2), path)
    path.write_text(json.dumps([case().model_dump(mode="json")] * 2))
    with pytest.raises(ValueError):
        dataset(cfg, path)


@pytest.mark.parametrize(
    ("name", "split", "fields", "ref"),
    [
        ("gsm8k", "test", {"answer": "work #### 45"}, "45"),
        ("mmlu_pro", "test", {"options": ["x", "y"], "answer": "B"}, "B"),
        (
            "truthfulqa",
            "validation",
            {"mc1_targets": {"choices": ["x", "y"], "labels": [1, 0]}},
            "A",
        ),
    ],
)
def test_external(name, split, fields, ref):
    cfg = config(adapter=name, revision="pinned", split=split)
    c = external(cfg, {"question": "test?", **fields})
    assert c.reference == ref and "work" not in c.prompt
    with pytest.raises(ValueError):
        external(
            config(adapter=name, revision="pinned", split="unknown"),
            {"question": "test?", **fields},
        )


@pytest.mark.parametrize(
    "override",
    [
        {"budget": {}},
        {"live": True},
        {"strategies": ["ensemble", "ensemble"]},
        {"concurrency": 0},
        {"mode": "fixed_cost"},
        {"adapter": "gsm8k"},
        {"max_usd": "1"},
        {
            "adapter": "json",
            "live": True,
            "max_usd": "1",
            "budget": {"max_provider_attempts": 2, "max_cost_usd": "1"},
        },
    ],
)
def test_reject_policy(override):
    with pytest.raises(ValueError):
        config(**override)


def test_cli_smoke(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    cli = CliRunner()
    out = tmp_path / "out"
    options = ["--config", str(CONFIG), "--data", str(FIX)]
    for args in [
        ["list"],
        ["validate", *options],
        ["run", *options, "--out", str(out)],
        ["compare", str(out), "single_cheap", "quorum_fixed"],
        ["report", str(out)],
    ]:
        result = cli.invoke(app, ["bench", *args])
        assert result.exit_code == 0, (result.exception, result.output)
    info, rows = load(out)
    assert info["label"] == "synthetic replay" and len(rows) == 76
    assert info["source_sha256"] and info["packages"]["council-ai"]
    assert len({r.key for r in rows}) == 76
    original = (out / "report.md").read_bytes()
    results = report(out)
    assert results["invariants"] == {"passed": 27, "total": 27}
    assert (out / "report.md").read_bytes() == original and len(
        (out / "comparison.csv").read_text().splitlines()
    ) == 9
    assert results["strategies"]["quorum_consensus"]["false_consensus_given_agreement"] == 0.5
    assert any(r.status == "cancelled" for r in rows)
    assert any(a["fallback"] for r in rows for a in r.attempts_detail)
    assert all(r.calls == 1 and r.attempts == 1 for r in rows if r.strategy.startswith("single"))
    assert all(r.calls == 2 for r in rows if r.strategy == "reflection")
    assert any(r.reason == "no_majority" for r in rows)
    assert any(r.uncertain > 0 and not r.complete for r in rows)
    assert any(r.billed == Decimal("0.25") for r in rows)
    assert any(r.reason == "deadline" for r in rows)
    assert all(r.verification == "not_performed" for r in rows)
    with (out / "predictions.jsonl").open("a") as f:
        f.write(rows[0].model_dump_json() + "\n")
    with pytest.raises(ValueError):
        report(out)


async def test_truth_does_not_change_inference(tmp_path):
    import shutil

    fake = tmp_path / "fixtures"
    shutil.copytree(FIX, fake)
    file = fake / "consensus-v1.json"
    rows = json.loads(file.read_text())
    rows[0].update(truth="canary", stop="impossible")
    file.write_text(json.dumps(rows))
    await runner.execute(config(strategies=["quorum_consensus"]), fake, tmp_path / "out")
    r = load(tmp_path / "out")[1][0]
    assert not r.correct and not r.invariant and r.answer == "4"


@pytest.mark.parametrize(
    "key",
    [
        "ensemble",
        "majority_vote",
        "self_consistency",
        "quorum_fixed",
        "reflection",
        "quorum_consensus",
    ],
)
async def test_protocol(key, monkeypatch):
    messages = []
    original = Script.complete

    async def record(self, request):
        messages.append([m.content for m in request])
        return await original(self, request)

    monkeypatch.setattr(Script, "complete", record)
    cfg = config(rounds=2)
    run = strategy(
        cfg,
        Stimulus(prompt="task", answers=("first", "second"), judge="full_agreement"),
        key,
        cfg.budget,
    ).prepare("task")
    await run.collect()
    assert len(messages) == run.record.budget.consumed.provider_attempts
    if key in ("ensemble", "majority_vote", "self_consistency"):
        assert messages[0][1:] == messages[1][1:] == ["task"]
    if key == "majority_vote":
        assert not run.result.final_response
    if key == "quorum_fixed":
        assert len(messages) == 5 and run.result.rounds_completed == 2
    if key == "reflection":
        assert "first" in str(messages[1]) and len(messages) == 2


async def test_governance_and_resume(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "private-canary")
    data = local(tmp_path)
    cfg = config(
        adapter="jsonl",
        raw=False,
        strategies=["single_cheap"],
        max_usd="0.10",
        budget={"max_cost_usd": "0.05", "max_provider_attempts": 1},
        concurrency=3,
    )
    out = tmp_path / "out"
    await runner.execute(cfg, data, out)
    before = (out / "predictions.jsonl").read_bytes()
    _, rows = load(out)
    assert [r.attempts for r in rows] == [1, 1, 0]
    assert rows[-1].status == "skipped"
    assert all(r.answer is None and not r.candidates for r in rows)
    for file in out.rglob("*"):
        if file.is_file():
            assert (
                "private-canary" not in file.read_text()
                and "secret-reference" not in file.read_text()
            )
    monkeypatch.setattr(runner, "strategy", lambda *_: pytest.fail("Duplicate inference"))
    await runner.execute(cfg, data, out, resume=True)
    assert (out / "predictions.jsonl").read_bytes() == before
    with pytest.raises(ValueError):
        await runner.execute(cfg.model_copy(update={"seed": 5}), data, out, resume=True)
    local(tmp_path, 4)
    with pytest.raises(ValueError):
        await runner.execute(cfg, data, out, resume=True)
    local(tmp_path)
    cp = next((out / "checkpoints").glob("*.json"))
    blob = json.loads(cp.read_text())
    blob["row"]["status"] = "changed"
    cp.write_text(json.dumps(blob))
    with pytest.raises(ValueError):
        await runner.execute(cfg, data, out, resume=True)


async def test_attempt_limits_and_failure_isolation(tmp_path, monkeypatch):
    data = local(tmp_path)
    cfg = config(
        adapter="jsonl",
        strategies=["single_cheap"],
        max_attempts=2,
        budget={"max_provider_attempts": 1},
    )
    real = runner.strategy
    calls = []

    def once(*args):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("never expose this error")
        return real(*args)

    monkeypatch.setattr(runner, "strategy", once)
    await runner.execute(cfg, data, tmp_path / "out")
    _, rows = load(tmp_path / "out")
    assert [r.status for r in rows] == ["failed", "completed", "skipped"]
    assert "never expose" not in str(rows)


async def test_live_guard(tmp_path, monkeypatch):
    cfg = Experiment.model_validate_json(PILOT.read_text())
    data = tmp_path / "gsm.jsonl"
    data.write_text(
        "".join(json.dumps({"question": str(i), "answer": "work #### 1"}) + "\n" for i in range(30))
    )
    monkeypatch.setattr(runner, "live_clients", lambda _: pytest.fail("Unauthorized"))
    assert runner.estimate(cfg, 150)["usd_cap"] == "7.50"
    with pytest.raises(ValueError, match="authorization"):
        await runner.execute(cfg, data, tmp_path / "new")


async def test_cancellation_and_resume(monkeypatch, tmp_path):
    cfg = config(adapter="jsonl", strategies=["single_cheap"], concurrency=1)
    data = local(tmp_path)
    out = tmp_path / "out"
    started = asyncio.Event()

    async def hang(*args):
        started.set()
        await asyncio.Event().wait()

    with monkeypatch.context() as patch:
        patch.setattr(Script, "complete", hang)
        task = asyncio.create_task(runner.execute(cfg, data, out))
        await asyncio.wait_for(started.wait(), 4)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    with pytest.raises(ValueError):
        report(out)
    await runner.execute(cfg, data, out, resume=True)
    _, rows = load(out)
    assert [r.status for r in rows] == ["cancelled", "completed", "completed"]
    assert not rows[0].complete and rows[0].attempts == 1


async def test_global_deadline(tmp_path, monkeypatch):
    async def hang(*args):
        await asyncio.Event().wait()

    monkeypatch.setattr(Script, "complete", hang)
    cfg = config(adapter="jsonl", strategies=["single_cheap"], deadline_ms=100, concurrency=1)
    await runner.execute(cfg, local(tmp_path), tmp_path / "out")
    _, rows = load(tmp_path / "out")
    assert rows[0].reason == "deadline" and rows[1].reason == "experiment_deadline"


def test_statistics():
    a = [
        trial(
            i,
            status="completed",
            answered=True,
            correct=i == 0,
            initial=(False, True),
            known=Decimal(".01"),
            latency_ms=i + 1,
            decision="stop_with_agreement",
        )
        for i in range(4)
    ]
    b = [r.model_copy(update={"correct": True}) for r in a]
    data = summarize([*a, trial(4, status="abstained"), trial(5, status="failed")])
    assert (
        data["accuracy"] == 1 / 6
        and data["conditional_accuracy"] == 0.25
        and data["coverage"] == 4 / 6
    )
    assert (
        data["false_consensus_overall"] == 0.5 and data["false_consensus_given_agreement"] == 0.75
    )
    assert (
        data["incorrect_to_correct"] == 0.25
        and data["usd_per_correct"] == 0.04
        and data["p95_ms"] == 4
    )
    assert summarize([])["accuracy"] is None and summarize([trial()])["usd_per_correct"] is None
    assert summarize([trial(complete=False)])["mean_usd"] is None
    p = paired(a, b, 123, 500)
    assert p == paired(a, b, 123, 500) and p["delta"] == 0.75 and p["mcnemar_exact"] == 0.25
    assert p["table"]["01"] == 3
    assert paired(a[:1], b[:1], 42, 5)["ci95"] == [None, None]
    with pytest.raises(ValueError):
        paired(a, b[:-1], 42, 10)
    assert frontier(
        {"a": summarize(a), "b": summarize(b), "c": summarize([trial(complete=False)])}
    ) == ["b"]
    repeated = [*a, *(r.model_copy(update={"repetition": 1}) for r in b)]
    assert paired(repeated, repeated, 1, 100)["cases"] == 4


async def test_expired_cache_hit():
    p = Script("a", ["answer"])
    cache = CacheMiddleware()
    orch = Orchestrator(
        [Counselor("a", p)],
        rounds=1,
        budget=Budget(deadline_ms=20000),
        middleware=MiddlewareStack([cache]),
    )
    await orch.deliberate("q")
    run = orch.prepare("q")
    old = cache._get

    def slow(key):
        run._journal.ledger.end = 0
        return old(key)

    cache._get = slow
    await run.collect()
    assert (
        run.record.budget.reason == "deadline" and run.record.budget.consumed.provider_attempts == 0
    )
    assert not run.result.final_response


async def test_interrupted_checkpoint_retains_allocation(tmp_path):
    cfg = config(
        adapter="jsonl",
        strategies=["single_cheap"],
        budget={"max_provider_attempts": 1, "max_cost_usd": "0.1"},
    )
    data = local(tmp_path)
    out = tmp_path / "pending"
    jobs, checksum = runner.plan(cfg, data)
    info = runner.manifest(cfg, jobs, checksum)
    info.update(started=runner.utcnow().isoformat(), complete=False)
    checkpoints = out / "checkpoints"
    checkpoints.mkdir(parents=True)
    runner.dump(out / "manifest.json", info)
    _, base, _ = next(runner.allocate(cfg, jobs, info["experiment"]))
    runner.save(checkpoints / (base.key + ".json"), base)
    await runner.execute(cfg, data, out, resume=True)
    row = load(out)[1][0]
    assert row.status == "interrupted" and row.uncertain == Decimal("0.1") and not row.complete
    (checkpoints / (base.key + ".json")).unlink()
    with pytest.raises(ValueError, match="Missing"):
        await runner.execute(cfg, data, out, resume=True)


async def test_per_case_limits_and_config_guard(tmp_path):
    cfg = config(adapter="jsonl", strategies=["single_cheap"])
    data = local(tmp_path)
    data.write_text(case(policy=Budget(max_model_calls=0)).model_dump_json())
    await runner.execute(cfg, data, tmp_path / "out")
    assert load(tmp_path / "out")[1][0].reason == "model_calls"
    data.write_text(case(policy=Budget(exhaustion="best_available")).model_dump_json())
    with pytest.raises(ValueError):
        runner.plan(cfg, data)


async def test_live_plan_with_injected_clients(tmp_path, monkeypatch):
    cfg = Experiment.model_validate_json(PILOT.read_text()).model_copy(
        update={"sample": 1, "strategies": ("majority_vote",)}
    )
    data = tmp_path / "single.jsonl"
    data.write_text(json.dumps({"question": "question", "answer": "#### 4"}))
    clients = []

    def fake(config):
        assert config.base_url == "https://api.openai.com/v1"
        clients.append(config.model)
        return Script(config.model, ["4"])

    monkeypatch.setattr("council.bench.strategies.create_provider", fake)
    token = runner.manifest(cfg, *runner.plan(cfg, data))["experiment"]
    await runner.execute(cfg, data, tmp_path / "out", authorize=token)
    row = load(tmp_path / "out")[1][0]
    assert row.correct and row.attempts == 3 and len(clients) == 2


async def test_history_identity_affects_cache():
    from council import Message

    p = Script("a", ["answer"])
    orch = Orchestrator(
        [Counselor("a", p)],
        rounds=1,
        budget=Budget(overflow="truncate_history"),
        middleware=MiddlewareStack([CacheMiddleware()]),
    )
    run = orch.prepare("q")
    messages = [Message("user", "old"), Message("assistant", "reply"), Message("user", "q")]
    run._journal.ledger.history = messages[:2]
    await run.counselors[0].respond(messages)
    run._journal.ledger.history = []
    await run.counselors[0].respond(messages)
    assert p.count == 2
