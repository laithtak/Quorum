"""Single-process experiment ownership and durable conservative preallocation."""

from __future__ import annotations

import asyncio
import json
import os
import platform
import subprocess
import sys
import time
import warnings
from datetime import datetime
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

from ..execution import utcnow
from ..resources import Budget
from .data import Experiment, Item, dataset, digest
from .prediction import Prediction, blank, measure
from .strategies import collect, live_clients, strategy


def atomic(path: Path, content: str):
    tmp = path.with_name(uuid4().hex + ".tmp")
    with tmp.open("x", encoding="utf-8") as f:
        os.chmod(tmp, 0o600)
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def dump(path: Path, obj):
    atomic(path, json.dumps(obj, indent=2, sort_keys=True, default=str, allow_nan=False) + "\n")


def git(*args) -> str:
    try:
        return subprocess.check_output(
            ["git", *args], cwd=Path(__file__).parent, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def policy(cfg: Experiment, item: Item) -> Budget:
    # Dataset policies may tighten numerical limits, never relax execution settings.
    base = cfg.budget if item.suite == "quality" else Budget(max_provider_attempts=8)
    extra = item.case.policy
    if not extra:
        return base
    fields = base.model_dump()
    for k, v in extra.model_dump(exclude_unset=True).items():
        if v is None:
            continue
        if k.startswith("max_") or k in ("deadline_ms", "context_window", "queue_timeout_ms"):
            fields[k] = v if fields[k] is None else min(v, fields[k])
        elif item.suite != "quality" or fields[k] == v:
            fields[k] = v
        else:
            raise ValueError("Dataset cannot override protocol")
    return Budget.model_validate(fields)


def plan(cfg: Experiment, data: Path):
    items, checksum = dataset(cfg, data)
    jobs = []
    for item in items:
        for rep in range(cfg.repetitions):
            for key in cfg.strategies if item.suite == "quality" else (item.suite,):
                jobs.append((item, key, rep, policy(cfg, item)))
                if len(jobs) > 100000:
                    raise ValueError("Experiment too large")
    return jobs, checksum


def estimate(cfg: Experiment, n: int):
    attempts = min(cfg.max_attempts, n * (cfg.budget.max_provider_attempts or 0))
    ceiling = (
        None
        if cfg.max_usd is None
        else min(cfg.max_usd, n * (cfg.budget.max_cost_usd or Decimal(0)))
    )
    return {
        "trials": n,
        "attempt_cap": attempts if cfg.adapter != "fixtures" else cfg.max_attempts,
        "usd_cap": str(ceiling) if ceiling is not None else None,
    }


def manifest(cfg: Experiment, jobs, checksum):
    root = Path(__file__).resolve().parents[1]
    source = digest([(str(p.relative_to(root)), p.read_text()) for p in sorted(root.rglob("*.py"))])
    status = git("status", "--porcelain", "--untracked-files=normal")
    if status:
        warnings.warn("Git state dirty or unavailable. See source digest.", stacklevel=2)
    body = {
        "config": cfg.model_dump(mode="json"),
        "dataset_sha256": checksum,
        "source_sha256": source,
        "datasets": sorted({i.case.dataset for i, *_ in jobs}),
        "cases": list(dict.fromkeys(i.case.id for i, *_ in jobs)),
        "commit": git("rev-parse", "HEAD"),
        "dirty": status != "unknown" and bool(status),
        "python": sys.version,
        "system": platform.platform(),
        "hardware": [platform.machine(), platform.processor(), os.cpu_count()],
        "packages": {k: version(k) for k in ("council-ai", "pydantic", "typer", "openai", "httpx")},
        "strategy_version": 1,
        "prompt_version": 1,
        "evaluator_version": 1,
        "format_version": 1,
        "provider": "openai" if cfg.live else "mock",
        "synthetic_rates_usd_per_million": None if cfg.live or cfg.rates else [1, 1],
        "protocols": list(dict.fromkeys(key for _, key, *_ in jobs)),
        "cache": "disabled",
        "sampling_seed": cfg.seed,
        "provider_seed": None,
        "label": "live"
        if cfg.live
        else "synthetic replay"
        if cfg.adapter == "fixtures"
        else "synthetic constant control",
        "nondeterminism": ["scheduling", "latency"]
        + (["network", "provider revisions", "sampling"] if cfg.live else []),
        "limits": estimate(cfg, len(jobs)),
    }
    return dict(body, experiment=digest(body))


def allocate(cfg, jobs, experiment):
    attempts = cfg.max_attempts
    usd = cfg.max_usd
    stopped = False
    for item, key, rep, b in jobs:
        base = blank(experiment, item, key, rep, b)
        if b.max_provider_attempts > attempts or (usd is not None and b.max_cost_usd > usd):
            stopped = True
        if not stopped:
            attempts -= b.max_provider_attempts
            if usd is not None:
                usd -= b.max_cost_usd
        yield item, base, stopped


async def execute(
    cfg: Experiment, data: Path, out: Path, *, resume=False, authorize=None, progress=None
):
    jobs, checksum = plan(cfg, data)
    info = manifest(cfg, jobs, checksum)
    experiment = info["experiment"]
    if cfg.live and authorize != experiment:
        raise ValueError("Live execution requires explicit authorization for this manifest")
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    # An OS lock survives concurrency and is released on process exit.
    import fcntl

    with (out / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = out / "manifest.json"
        if path.exists():
            previous = json.loads(path.read_text())
            if not resume or any(previous.get(k) != v for k, v in info.items()):
                raise ValueError("Incompatible manifest or missing --resume")
            info = previous
        else:
            if resume or any(p.name != ".lock" for p in out.iterdir()):
                raise ValueError("New experiment requires an empty directory")
            info["started"] = utcnow().isoformat()
            dump(path, info)
        clients = live_clients(cfg)
        await run_jobs(cfg, clients, jobs, out, info, progress)
        return info


async def run_jobs(cfg, clients, jobs, out, info, progress):
    from .report import report

    checkpoints = out / "checkpoints"
    checkpoints.mkdir(exist_ok=True, mode=0o700)
    plan_rows = list(allocate(cfg, jobs, info["experiment"]))
    expected = {b.key for _, b, _ in plan_rows}
    if any(p.stem not in expected for p in checkpoints.glob("*.json")):
        raise ValueError("Foreign checkpoint")
    stream = out / "predictions.jsonl"
    completed = {}
    for _, base, _ in plan_rows:
        path = checkpoints / (base.key + ".json")
        if not path.exists():
            continue
        blob = json.loads(path.read_text())
        row = Prediction.model_validate(blob["row"])
        if (
            blob["digest"] != digest(blob["row"])
            or row.key != base.key
            or row.experiment != base.experiment
        ):
            raise ValueError("Corrupt checkpoint")
        if row.status == "pending":
            row = row.model_copy(
                update={
                    "status": "interrupted",
                    "complete": False,
                    "reason": "interrupted",
                    "uncertain": row.policy.max_cost_usd or Decimal(0),
                }
            )
            save(path, row)
        completed[row.key] = row
    if info.get("complete") and len(completed) != len(plan_rows):
        raise ValueError("Missing completed checkpoint")
    if stream.exists():
        for line in stream.read_bytes().splitlines(keepends=True):
            if line.endswith(b"\n") and Prediction.model_validate_json(line).key not in completed:
                raise ValueError("Missing checkpoint for recorded prediction")
    if info.get("complete"):
        report(out)
        return
    atomic(stream, "".join(r.model_dump_json() + "\n" for r in completed.values()))
    queue = iter(plan_rows)
    start = time.monotonic()
    spent = info.get("wall_seconds", 0.0)
    elapsed = (utcnow() - datetime.fromisoformat(info["started"])).total_seconds()
    deadline = (
        None if cfg.deadline_ms is None else start + cfg.deadline_ms / 1000 - max(spent, elapsed)
    )

    def over_cap(row):
        return (
            row.policy.max_cost_usd is not None
            and row.known + row.uncertain > row.policy.max_cost_usd
        )

    stopped = any(over_cap(row) for row in completed.values())

    async def worker():
        nonlocal stopped
        for item, base, blocked in queue:
            if base.key in completed:
                continue
            path = checkpoints / (base.key + ".json")
            cancel = False
            if stopped or blocked or (deadline is not None and time.monotonic() >= deadline):
                row = base.model_copy(
                    update={
                        "status": "skipped",
                        "reason": "experiment_cap" if blocked or stopped else "experiment_deadline",
                    }
                )
            else:
                save(path, base)
                run = None
                tick = time.monotonic()
                error = None
                try:
                    panel = strategy(cfg, item.stimulus, base.strategy, base.policy, clients)
                    run = panel.prepare(item.stimulus.prompt)
                    if deadline is not None:
                        book = run._journal.ledger
                        book.end = min(deadline, book.end) if book.end is not None else deadline
                    await collect(run, item.stimulus.fault == "cancel_recovery")
                except asyncio.CancelledError:
                    cancel = True
                except Exception as exc:  # noqa: BLE001 - isolate cases without persisting exception messages
                    error = type(exc).__name__
                if run and run.record:
                    row = measure(base, item.case, run, tick, cfg.raw, error)
                else:
                    row = base.model_copy(
                        update={
                            "status": "cancelled" if cancel else "failed",
                            "error": error,
                            "complete": False,
                            "latency_ms": (time.monotonic() - tick) * 1000,
                        }
                    )
            stopped = stopped or over_cap(row)
            save(path, row)
            completed[row.key] = row
            with stream.open("a") as file:
                file.write(row.model_dump_json() + "\n")
            if progress:
                progress(len(completed), len(jobs))
            if cancel:
                raise asyncio.CancelledError
            await asyncio.sleep(0)

    tasks = [asyncio.create_task(worker()) for _ in range(min(cfg.concurrency, len(jobs)))]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if len(completed) == len(jobs):
            info["prediction_digest"] = digest(
                [completed[b.key].model_dump(mode="json") for _, b, _ in plan_rows]
            )
            atomic(
                stream, "".join(completed[b.key].model_dump_json() + "\n" for _, b, _ in plan_rows)
            )
        info.update(
            wall_seconds=spent + time.monotonic() - start,
            updated=utcnow().isoformat(),
            complete=len(completed) == len(jobs),
        )
        dump(out / "manifest.json", info)
    report(out)


def save(path: Path, row: Prediction):
    data = row.model_dump(mode="json")
    dump(path, {"row": data, "digest": digest(data)})
