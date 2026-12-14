"""Version 1 strategy protocols. No case references or scorers in this module."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from functools import partial

from ..consensus import INSTRUCTIONS
from ..counselor import Counselor
from ..orchestrator import Orchestrator
from ..providers import create_provider
from ..providers.base import BaseProvider, CompletionResult, Message, ProviderConfig
from ..providers.contracts import Rates, Recovery
from ..resources import Budget
from ..synthesis import SynthesisEngine
from ..usage import TokenUsage
from .data import Experiment, Stimulus

RATES = Rates(input_usd=1, output_usd=1)
REFLECT = "Check your initial answer for errors. Return only your corrected final answer in the original requested format."
PERSONA = "Solve the task independently when no proposals are present. Respect the requested answer format even during synthesis."


class Select(SynthesisEngine):
    def __init__(self, strategy: str):
        self.strategy = strategy

    async def synthesize(self, counselors, discussion, turns):
        if self.strategy == "reflection":
            return await counselors[0].respond([*discussion, Message("user", REFLECT)]), []
        if self.strategy.startswith("single"):
            return turns[0].content, []
        keys = [" ".join(t.content.split()).casefold() for t in turns]
        winner, n = Counter(keys).most_common(1)[0]
        if n * 2 <= len(counselors):
            return "", []
        return turns[keys.index(winner)].content, []


class Fault(Exception):
    def __init__(self, status, usage=None):
        self.status_code = status
        self.usage = usage


def verdict(tag, ids):
    if tag not in (
        "full_agreement",
        "partial_agreement",
        "significant_disagreement",
        "contradiction",
    ):
        return tag or "invalid"
    dispute = {
        "proposition": "Proposed answer",
        "supporting": ids[:-1],
        "opposing": ids[-1:],
        "uncertainty": "Check",
        "minority_position": "Other answer",
        "resolution": "unresolved",
        "evidence_required": None,
    }
    return json.dumps(
        {
            "schema_version": 1,
            "category": "full_agreement" if tag == "contradiction" else tag,
            "candidate_ids": ids,
            "shared": [] if tag == "significant_disagreement" else ["Addition"],
            "disputes": [] if tag == "full_agreement" else [dispute],
            "rationale": "Synthetic judge",
        }
    )


class Script(BaseProvider):
    def __init__(self, name, steps, *, judge=None, resource=False, rates=RATES, max_tokens=20):
        super().__init__(ProviderConfig("mock", name, rates=rates, max_tokens=max_tokens))
        self.steps = steps
        self.judge = judge
        self.resource = resource
        self.count = 0

    def estimate_input(self, messages):
        return 10 if self.resource else super().estimate_input(messages)

    async def complete(self, messages):
        i = self.count
        self.count += 1
        step = self.steps[min(i, len(self.steps) - 1)]
        if self.judge and INSTRUCTIONS in messages[-2].content:
            step = verdict(self.judge, list(json.loads(messages[-1].content)["candidates"]))
        if isinstance(step, Exception):
            raise step
        if step is None:
            raise ConnectionError()
        if isinstance(step, CompletionResult):
            return step
        return CompletionResult(
            step, TokenUsage(10, 20, 30) if self.resource else TokenUsage(1, 2, 3)
        )


def replay(stim: Stimulus, suite: str, budget: Budget):
    fault = stim.fault or ""
    if suite == "resource":
        factory = partial(Script, resource=True, rates=None if fault == "unpriced" else RATES)
        members = [Counselor(str(i), factory(str(i), ["4"])) for i in range(stim.members)]
        if fault in ("fallback", "retry", "fail"):
            members[0].provider = factory("primary", [None, "4"])
            if fault != "fail":
                members[0].recovery = Recovery(
                    max_attempts=2, initial_delay=10 if fault == "retry" else 0, jitter=0
                )
            if fault == "fallback":
                members[0].fallback = factory("backup", ["4"])
    else:
        steps = {
            "auth": [Fault(401)],
            "rate_limit": [Fault(429), "4"],
            "billed_retry": [Fault(503, TokenUsage(1, 2, 3, billed_usd=0.25)), "4"],
            "failed_fallback": [None],
            "synthesis": ["4", Fault(403)],
            "partial": ["4"],
            "judge": ["4", Fault(401), "4"],
            "unknown": [CompletionResult("opaque"), "4"],
        }.get(fault, [None, "4"])
        primary = Counselor(
            "one",
            Script("one", steps),
            recovery=Recovery(
                max_attempts=2, initial_delay=10 if fault == "cancel_recovery" else 0, jitter=0
            ),
        )
        members = [primary]
        if fault == "failed_fallback":
            primary.fallback = Script("backup", [Fault(503)])
        if fault in ("partial", "judge"):
            members.append(Counselor("two", Script("two", ["4" if fault == "judge" else None])))
    return Orchestrator(
        members,
        rounds=stim.rounds,
        parallel_within_round=stim.parallel,
        until_consensus=fault == "judge",
        budget=budget,
    )


def strategy(
    cfg: Experiment,
    stim: Stimulus,
    key: str,
    budget: Budget,
    clients: tuple[BaseProvider, ...] = (),
):
    if key in ("provider", "resource"):
        return replay(stim, key, budget)
    answers = stim.answers or ("offline", "offline")
    indices = [0, 1]
    if key in ("single_cheap", "reflection"):
        indices = [0]
    elif key == "single_strong":
        indices = [1]
    elif key == "self_consistency":
        indices = [0] * cfg.samples
    elif stim.answers:
        indices = list(range(len(answers)))
    elif key == "majority_vote":
        indices = [0, 1, 0]
    members = []
    for slot, i in enumerate(indices):
        model_idx = min(i, 1)
        provider: BaseProvider
        if clients:
            provider = clients[model_idx]
        else:
            provider = Script(
                cfg.models[model_idx],
                [answers[i]],
                judge=stim.judge,
                rates=cfg.rates[model_idx] if cfg.rates else RATES,
                max_tokens=cfg.max_tokens,
            )
        members.append(Counselor(str(slot), provider, persona=PERSONA))
    quorum = key in ("quorum_fixed", "quorum_consensus")
    return Orchestrator(
        members,
        rounds=cfg.rounds if quorum else 1,
        max_rounds=cfg.rounds,
        until_consensus=key == "quorum_consensus",
        parallel_within_round=not quorum,
        budget=budget,
        synthesis_engine=None if quorum or key == "ensemble" else Select(key),
    )


def live_clients(cfg: Experiment):
    if not cfg.live:
        return ()
    assert cfg.rates
    return tuple(
        create_provider(
            ProviderConfig(
                "openai",
                name,
                base_url="https://api.openai.com/v1",
                rates=rate,
                temperature=cfg.temperature,
                max_tokens=cfg.max_tokens,
            )
        )
        for name, rate in zip(cfg.models, cfg.rates)
    )


async def collect(run, cancel_recovery: bool):
    if not cancel_recovery:
        await run.collect()
        return
    task = run.schedule()
    try:
        while not task.done() and not any(
            e.type == "provider.retry.scheduled" for e in run._journal.events
        ):
            await asyncio.sleep(0)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
