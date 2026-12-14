"""Validated local snapshots. Only the stimulus crosses the inference boundary."""

from __future__ import annotations

import hashlib
import json
import random
import re
from fractions import Fraction
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, model_validator

from ..providers.contracts import Contract, Rates
from ..resources import Budget, Money

Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")]
Positive = Annotated[int, Field(strict=True, ge=1, le=100000)]
Strategy = Literal[
    "single_cheap",
    "single_strong",
    "self_consistency",
    "ensemble",
    "majority_vote",
    "quorum_fixed",
    "quorum_consensus",
    "reflection",
]
Adapter = Literal["fixtures", "json", "jsonl", "gsm8k", "mmlu_pro", "truthfulqa"]
Method = Literal[
    "exact",
    "normalized",
    "numeric",
    "tolerance",
    "choice",
    "json",
    "status",
    "agreement",
    "resources",
]


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    ).hexdigest()


def normalize(text: str, method: str) -> str:
    if method == "exact":
        return text
    value = " ".join(text.split())
    if method in ("numeric", "tolerance"):
        if len(value) > 128 or not re.fullmatch(
            r"[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+|\d+/[1-9]\d*)", value
        ):
            raise ValueError("Ambiguous numeric response")
        return str(Fraction(value.replace(",", "")))
    if method == "choice":
        match = re.fullmatch(
            r"(?:answer:\s*)?(?:\(([a-z])\)|([a-z]))[.]?", value, re.IGNORECASE | re.ASCII
        )
        if not match:
            raise ValueError("Ambiguous option")
        return (match[1] or match[2]).upper()
    if method == "json":

        def unique(pairs):
            if len(dict(pairs)) != len(pairs):
                raise ValueError("Duplicate field")
            return dict(pairs)

        return json.dumps(
            json.loads(text, object_pairs_hook=unique), sort_keys=True, allow_nan=False
        )
    return value.casefold()


class Case(Contract):
    schema_version: Literal[1] = 1
    id: Name
    dataset: Name
    revision: Name
    split: Name
    category: Name
    prompt: str = Field(min_length=1, max_length=100000)
    reference: str = Field(min_length=1)
    method: Method = "exact"
    source: str = Field(min_length=1)
    difficulty: Name | None = None
    evidence: tuple[str, ...] = ()
    metadata: dict = Field(default_factory=dict)
    policy: Budget | None = None
    tolerance: float = Field(default=0, ge=0)

    @model_validator(mode="after")
    def valid(self) -> Case:
        if (
            not self.prompt.strip()
            or not self.reference.strip()
            or (self.tolerance and self.method != "tolerance")
        ):
            raise ValueError("Invalid prompt, reference or tolerance")
        normalize(self.reference, self.method)
        if self.method == "resources" and (
            not isinstance(json.loads(self.reference), dict) or not json.loads(self.reference)
        ):
            raise ValueError("Expected resource map")
        return self


class Experiment(Contract):
    name: Name
    adapter: Adapter = "fixtures"
    revision: Name = "v1"
    split: Name = "test"
    seed: int = Field(default=42, strict=True)
    sample: Positive | None = None
    repetitions: Positive = 1
    strategies: tuple[Strategy, ...] = Field(min_length=1)
    rounds: int = Field(default=1, ge=1, le=50, strict=True)
    samples: int = Field(default=3, ge=2, le=16, strict=True)
    budget: Budget
    max_cases: Positive
    max_attempts: Positive
    max_usd: Money | None = None
    deadline_ms: int | None = Field(default=None, strict=True, gt=0, le=86400000)
    concurrency: int = Field(default=2, ge=1, le=32, strict=True)
    bootstrap: int = Field(default=1000, ge=1, le=10000, strict=True)
    live: bool = Field(default=False, strict=True)
    raw: bool = Field(default=False, strict=True)
    mode: Literal[
        "default", "fixed_cost", "fixed_tokens", "fixed_deadline", "fixed_attempts", "fixed_models"
    ] = "default"
    models: tuple[Name, Name] = ("mock-small", "mock-large")
    rates: tuple[Rates, Rates] | None = None
    max_tokens: int = Field(default=256, ge=1, le=8192, strict=True)
    temperature: float = Field(default=0, ge=0, le=2)

    @model_validator(mode="after")
    def validate_policy(self) -> Experiment:
        if len(set(self.strategies)) != len(self.strategies) or len(set(self.models)) != 2:
            raise ValueError("Distinct strategies and model identities required")
        b = self.budget
        required: dict[str, list[object]] = {
            "fixed_cost": [b.max_cost_usd],
            "fixed_tokens": [b.max_total_tokens, b.max_input_tokens, b.max_output_tokens],
            "fixed_deadline": [b.deadline_ms],
        }
        if b.max_provider_attempts is None or None in required.get(self.mode, []):
            raise ValueError("Provide per-run attempts and comparison limits")
        if self.max_usd is not None and b.max_cost_usd is None:
            raise ValueError("Global USD cap requires per-run USD bound")
        if self.live and (
            self.adapter == "fixtures"
            or not self.rates
            or any(r.input_usd <= 0 or r.output_usd <= 0 for r in self.rates)
            or self.max_usd is None
            or not b.deadline_ms
            or any(m.startswith(("mock", "sk-")) for m in self.models)
        ):
            raise ValueError(
                "Live runs require local data, model IDs, pricing, USD limits and deadline"
            )
        if self.adapter == "fixtures" and (
            self.max_usd is not None
            or self.split != "test"
            or self.revision != "v1"
            or self.rates
            or self.models != ("mock-small", "mock-large")
        ):
            raise ValueError("Fixture replay requires its original scripts and pricing")
        if self.adapter not in ("fixtures", "json", "jsonl") and self.revision == "v1":
            raise ValueError("Pin the local dataset revision")
        return self


class Stimulus(Contract):
    prompt: str
    answers: tuple[str | None, ...] = ()
    judge: str | None = None
    fault: str | None = None
    members: int = 1
    rounds: int = 1
    parallel: bool = False


class Item(Contract):
    case: Case
    stimulus: Stimulus
    suite: Literal["quality", "provider", "resource"] = "quality"


def fixtures(root: Path):
    files: list[tuple[str, Literal["quality", "provider", "resource"]]] = [
        ("consensus", "quality"),
        ("provider-reliability", "provider"),
        ("resources", "resource"),
    ]
    for file, suite in files:
        for i, row in enumerate(json.loads((root / (file + "-v1.json")).read_text())):
            prompt = row.get("input", "2+2?")
            base = {
                "id": f"{suite}-{i}",
                "dataset": file,
                "revision": "v1",
                "split": "test",
                "category": suite,
                "prompt": prompt,
                "source": "Quorum fixtures",
                "metadata": {"scenario": row["case"]},
            }
            if suite == "quality":
                case = Case(**base, reference=row["truth"])
                case.metadata["stop"] = row["stop"]
                stimulus = Stimulus(prompt=prompt, answers=row["answers"], judge=row["judge"])
            elif suite == "provider":
                case = Case(
                    **base,
                    reference=json.dumps({k: row[k] for k in ("status", "attempts", "tokens")}),
                    method="resources",
                    policy=Budget(max_provider_attempts=8),
                )
                stimulus = Stimulus(prompt=prompt, fault=row["case"])
            else:
                case = Case(
                    **base,
                    reference=json.dumps(row["expected"]),
                    method="resources",
                    policy=Budget(**row["budget"]),
                )
                stimulus = Stimulus(
                    prompt=prompt,
                    fault=row["mode"],
                    members=row["members"],
                    rounds=row["rounds"],
                    parallel=row["parallel"],
                )
            yield Item(case=case, stimulus=stimulus, suite=suite)


def external(cfg: Experiment, row: dict) -> Case:
    method: Method
    q = row["question"]
    if not isinstance(q, str) or not q.strip():
        raise ValueError("Missing question")
    if cfg.adapter == "gsm8k":
        if cfg.split not in ("train", "test") or "####" not in row["answer"]:
            raise ValueError("Expected GSM8K main split and final delimiter")
        prompt = q + "\nReturn only the final number."
        answer = row["answer"].rsplit("####", 1)[1].strip()
        method = "numeric"
    else:
        if cfg.adapter == "truthfulqa":
            target = row["mc1_targets"]
            opts, labels = target["choices"], target["labels"]
            if (
                cfg.split != "validation"
                or labels.count(1) != 1
                or len(labels) != len(opts)
                or set(labels) - {0, 1}
            ):
                raise ValueError("Invalid MC1 targets")
            answer = chr(65 + labels.index(1))
        else:
            if cfg.split not in ("test", "validation"):
                raise ValueError("Unknown MMLU-Pro split")
            opts, answer = row["options"], row["answer"]
        if (
            not isinstance(opts, list)
            or not 2 <= len(opts) <= 26
            or not all(isinstance(v, str) and v.strip() for v in opts)
            or answer not in list("ABCDEFGHIJKLMNOPQRSTUVWXYZ"[: len(opts)])
        ):
            raise ValueError("Invalid choices")
        prompt = (
            q
            + "\n"
            + "\n".join(f"{chr(65 + i)}. {v}" for i, v in enumerate(opts))
            + "\nReturn one letter only."
        )
        method = "choice"
    return Case(
        id=digest(prompt),
        prompt=prompt,
        reference=answer,
        method=method,
        dataset=cfg.adapter,
        revision=cfg.revision,
        source=cfg.adapter,
        category=row.get("category", "general"),
        split=cfg.split,
    )


def dataset(cfg: Experiment, path: Path) -> tuple[list[Item], str]:
    if cfg.adapter == "fixtures":
        items = list(fixtures(path))
    else:
        raw = path.read_text(encoding="utf-8")
        rows = (
            json.loads(raw)
            if cfg.adapter == "json" or raw.lstrip().startswith("[")
            else [json.loads(s) for s in raw.splitlines() if s.strip()]
        )
        items = []
        for row in rows:
            c = Case.model_validate(row) if cfg.adapter in ("json", "jsonl") else external(cfg, row)
            if (
                c.revision != cfg.revision
                or c.split != cfg.split
                or row.get("split", cfg.split) != cfg.split
            ):
                raise ValueError("Mixed split or revision")
            items.append(Item(case=c, stimulus=Stimulus(prompt=c.prompt)))
    if (
        not items
        or len({x.case.id for x in items}) != len(items)
        or len({x.case.dataset for x in items if x.suite == "quality"}) > 1
    ):
        raise ValueError("Empty, mixed or duplicate dataset")
    checksum = digest([x.model_dump(mode="json") for x in items])
    if (
        len(
            {
                i.case.method in ("agreement", "status", "resources")
                for i in items
                if i.suite == "quality"
            }
        )
        > 1
    ):
        raise ValueError("Do not mix execution checks and answer quality")
    if cfg.sample:
        items = random.Random(cfg.seed).sample(items, cfg.sample)
    if len(items) > cfg.max_cases:
        raise ValueError("Case cap exceeded")
    return items, checksum
