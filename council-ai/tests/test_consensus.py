"""Synthetic contract fixtures. No measured model quality is implied."""

import asyncio
import json
from pathlib import Path

import pytest

from council import CompletionResult, ConversationMemory, Orchestrator, TokenUsage
from council.agreement import Category, Decision, Policy
from council.consensus import INSTRUCTIONS, MAX_RESPONSE, parse_verdict
from council.execution import Record, State
from council.synthesis import build_synthesis_engine

CASES = json.loads(
    (Path(__file__).resolve().parents[2] / "benchmarks/fixtures/consensus-v1.json").read_text()
)
IDS = ("r1c0", "r1c1")


def dispute(ids):
    return {
        "proposition": "The answer is five",
        "supporting": list(ids[:-1]),
        "opposing": [ids[-1]],
        "uncertainty": "Requires calculation",
        "minority_position": "4",
        "resolution": "unresolved",
        "evidence_required": None,
    }


def payload(ids=IDS, category="full_agreement"):
    return {
        "schema_version": 1,
        "category": category,
        "candidate_ids": list(ids),
        "shared": ["Addition"] if category in ("full_agreement", "partial_agreement") else [],
        "disputes": [dispute(ids)]
        if category in ("partial_agreement", "significant_disagreement")
        else [],
        "rationale": "Compared answers",
    }


def panel(make, answers, judge, **kwargs):
    members = [make(str(i), text or "", fail=text is None) for i, text in enumerate(answers)]
    original = members[0].provider.complete

    async def complete(messages):
        if INSTRUCTIONS in messages[-2].content:
            ids = tuple(json.loads(messages[-1].content)["candidates"])
            return CompletionResult(await judge(ids), TokenUsage(total_tokens=7))
        return await original(messages)

    members[0].provider.complete = complete
    return Orchestrator(members, **kwargs)


@pytest.mark.parametrize(
    "raw",
    [
        "YES",
        "No, I cannot say yes",
        "YES and NO",
        "{}",
        "not json",
        "[]",
        "x" * (MAX_RESPONSE + 1),
        "[" * 2000 + "]" * 2000,
        json.dumps(payload()).replace('{"schema_version"', '{"schema_version":1,"schema_version"'),
        json.dumps(payload() | {"category": "unknown"}),
        json.dumps(payload() | {"extra": 1}),
        json.dumps(payload() | {"schema_version": True}),
        json.dumps(payload() | {"shared": []}),
        json.dumps(payload(("r1c0", "r1c0"))),
        json.dumps(payload(("r1c0", "r1c9"))),
        json.dumps(payload() | {"disputes": [dispute(IDS)]}),
        json.dumps(
            payload(category="partial_agreement")
            | {"disputes": [dispute(IDS) | {"opposing": ["r1c0"]}]}
        ),
        json.dumps(
            payload(category="significant_disagreement")
            | {"disputes": [dispute(IDS) | {"supporting": ["fake"]}]}
        ),
    ],
    ids=lambda raw: raw[:30],
)
def test_invalid(raw):
    with pytest.raises((ValueError, RecursionError)):
        parse_verdict(raw, IDS)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["case"])
async def test_cases(case, make_counselor):
    async def judge(ids):
        category = case["judge"]
        if category == "contradiction":
            return json.dumps(payload(ids) | {"disputes": [dispute(ids)]})
        if category not in {c.value for c in Category}:
            return category
        return json.dumps(payload(ids, category))

    orch = panel(make_counselor, case["answers"], judge, until_consensus=True, max_rounds=1)
    result = await orch.deliberate("2+2?")
    report = result.assessments[0]
    assert report.decision.value == case["stop"]
    assert report.verification == "not_performed"
    assert report.successful == sum(a is not None for a in case["answers"])
    assert Record.model_validate_json(result.execution.model_dump_json()) == result.execution
    if case["case"] == "wrong unanimity":
        assert result.final_response != case["truth"]
        assert report.category == Category.FULL_AGREEMENT
    if case["case"] in ("correct minority", "persuasive but wrong majority"):
        assert report.minority_opinions == (case["truth"],)
        assert report.unresolved[0].opposing == ("r1c2",)
        assert "consensus.disagreement_detected" in [e.type for e in result.execution.events]
    if case["case"] in ("contradictory verdict", "ambiguous judge"):
        assert report.validation == "invalid"
    if case["case"] == "failed participants":
        assert not any(
            c.id in report.candidate_ids for c in result.candidates if c.outcome == "failed"
        )


@pytest.mark.parametrize(
    ("mode", "valid", "matches", "expected"),
    [
        ("simple", 4, 2, False),
        ("simple", 4, 3, True),
        ("qualified", 4, 3, True),
        ("qualified", 4, 2, False),
        ("qualified", 2, 2, False),
        ("unanimous", 3, 3, False),
        ("unanimous", 4, 4, True),
    ],
)
def test_thresholds(mode, valid, matches, expected):
    policy = Policy(mode=mode, qualified_percent=75)
    decision = policy.decide(
        parse_verdict(json.dumps(payload()), IDS), 4, valid, matches, last=True, fixed=False
    )
    assert (decision == Decision.AGREEMENT) == expected


@pytest.mark.parametrize("strategy", ["single", "consensus", "ranked", "voting"])
@pytest.mark.parametrize("parallel", [True, False])
async def test_minority_and_parity(make_counselor, strategy, parallel):
    async def judge(ids):
        return json.dumps(payload(ids, "partial_agreement"))

    orch = panel(
        make_counselor,
        ["5", "5", "4"],
        judge,
        rounds=1,
        parallel_within_round=parallel,
        consensus_policy=Policy(mode="simple", max_unresolved=1),
        synthesis_engine=build_synthesis_engine(strategy),
    )
    result = await orch.deliberate("q")
    assert result.stopping_decision == Decision.AGREEMENT
    assert result.assessments[0].minority_opinions == ("4",)
    assert len(result.execution.assessments) == 1
    assert result.candidates[1].parents == (() if parallel else ("r1c0",))
    assert [x async for x in orch.deliberate_stream("q")] == [*result.turns, result.final_response]


async def test_retry_order_and_accounting(make_counselor):
    replies = iter(["No, I cannot say yes", json.dumps(payload())])

    async def judge(ids):
        return next(replies)

    orch = panel(
        make_counselor, ["4", "4"], judge, until_consensus=True, consensus_policy=Policy(retries=1)
    )
    result = await orch.deliberate("q")
    record = result.execution
    assert result.stopping_decision == Decision.AGREEMENT
    assert sum(u.usage.total_tokens for u in result.usage) == 3 * 30 + 14
    assert [e.type for e in record.events if e.type.startswith("consensus.")] == [
        "consensus.started",
        "consensus.invalid",
        "consensus.assessed",
        "consensus.stopping_decision",
    ]
    assert [e.sequence for e in record.events] == list(range(1, record.sequence + 1))
    assert sum(e.type == "run.completed" for e in record.events) == 1
    with pytest.raises(ValueError):
        Policy(retries=2)


async def test_cancel_judge(make_counselor):
    started = asyncio.Event()

    async def judge(ids):
        started.set()
        await asyncio.Event().wait()

    memory = ConversationMemory()
    run = panel(make_counselor, ["4", "4"], judge, until_consensus=True, memory=memory).prepare("q")
    task = run.schedule()
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert run.record.state == State.CANCELLED
    assert run.record.events[-1].type == "run.cancelled"
    assert not run.record.assessments and not memory.revision


async def test_failed_judge(make_counselor, caplog):
    async def judge(ids):
        raise RuntimeError("secret-value")

    result = await panel(make_counselor, ["4", "4"], judge, until_consensus=True).deliberate("q")
    assert result.assessments[0].validation == "provider_error"
    assert result.stopping_decision == Decision.INDETERMINATE
    assert "secret-value" not in result.execution.model_dump_json() + caplog.text


async def test_concurrent_judges(make_counselor):
    both = asyncio.Event()
    calls = 0

    async def judge(ids):
        nonlocal calls
        calls += 1
        if calls == 2:
            both.set()
        await both.wait()
        return json.dumps(payload(ids))

    orch = panel(make_counselor, ["4", "4"], judge, until_consensus=True)
    a, b = await asyncio.gather(orch.deliberate("a"), orch.deliberate("b"))
    assert a.assessments[0].assessment_id != b.assessments[0].assessment_id
    assert a.execution.run_id != b.execution.run_id
    for result in (a, b):
        assert result.assessments[0].run_id == result.execution.run_id
        assert all(e.run_id == result.execution.run_id for e in result.execution.events)
        assert sum(u.usage.total_tokens for u in result.usage) == 97


@pytest.mark.parametrize("strategy", ["ranked", "voting"])
async def test_failed_voter_excluded(make_counselor, strategy):
    bad = make_counselor("Bad", fail=True)
    other = make_counselor("Other", "Bad")
    orch = Orchestrator(
        [make_counselor("A", "Bad"), bad, other],
        rounds=1,
        synthesis_engine=build_synthesis_engine(strategy),
        consensus_policy=Policy(),
    )
    result = await orch.deliberate("q")
    assert bad.provider.call_count == 1
    assert result.stopping_decision == Decision.INSUFFICIENT
    assert result.candidates[1].content == ""
    assert result.final_response == "Bad"
    assert all("unable to respond" not in m.content for m in other.provider.last_messages)


async def test_empty_and_input_limit(make_counselor):
    async def never(ids):
        raise AssertionError("Judge must be skipped")

    for answers, status in [(["", "4"], "insufficient"), (["4" * 65537, "4"], "input_limit")]:
        result = await panel(make_counselor, answers, never, until_consensus=True).deliberate("q")
        assert result.assessments[0].validation == status
        if not answers[0]:
            assert result.candidates[0].outcome == "failed"
            assert result.execution.state == State.ABSTAINED
            assert len(result.execution.outcomes) == 2
            assert result.final_response == ""
        else:
            assert len(result.execution.outcomes) == 3


async def test_disagreement_limit_and_redaction(make_counselor):
    async def judge(ids):
        return json.dumps(payload(ids, "partial_agreement") | {"rationale": "sensitive"})

    result = await panel(
        make_counselor, ["5", "5", "4"], judge, rounds=1, consensus_policy=Policy(mode="simple")
    ).deliberate("q")
    assert result.stopping_decision == Decision.WITHOUT
    assert "sensitive" not in result.execution.model_dump_json()
    assert result.assessments[0].unresolved


async def test_bounded_invalid_retries(make_counselor):
    async def judge(ids):
        return "YES"

    result = await panel(
        make_counselor,
        ["4", "4"],
        judge,
        until_consensus=True,
        max_rounds=2,
        consensus_policy=Policy(retries=1, stop_on_indeterminate=False),
    ).deliberate("q")
    assert [r.decision for r in result.assessments] == [Decision.CONTINUE, Decision.LIMIT]
    assert len(result.execution.outcomes) == 9
    assert len({c.id for c in result.candidates}) == 4
    assert result.candidates[2].parents == IDS


async def test_configured_minimum_and_policy(make_counselor):
    async def judge(ids):
        return json.dumps(payload(ids))

    result = await panel(
        make_counselor,
        ["4", "4"],
        judge,
        until_consensus=True,
        consensus_policy=Policy(min_valid=3),
    ).deliberate("q")
    assert result.stopping_decision == Decision.INSUFFICIENT
    assert len(result.execution.outcomes) == 2
    assert result.execution.state == State.ABSTAINED
    assert not result.final_response


@pytest.mark.parametrize(("strategy", "ballot"), [("voting", "Beta"), ("ranked", "Beta, Alpha")])
async def test_selection_is_separate_from_consensus(make_counselor, strategy, ballot):
    def voter(name, answer):
        member = make_counselor(name)

        async def respond(messages):
            prompt = messages[-1].content
            if "Rank the following" in prompt or "ONLY the name" in prompt:
                return CompletionResult(ballot)
            return CompletionResult(answer)

        member.provider.complete = respond
        return member

    result = await Orchestrator(
        [voter("Alpha", "first"), voter("Beta", "second")],
        rounds=1,
        synthesis_engine=build_synthesis_engine(strategy),
    ).deliberate("q")
    assert result.final_response == "second"
    assert not result.assessments and result.stopping_decision is None
    assert len(result.execution.outcomes) == 4


@pytest.mark.parametrize("category", ["partial_agreement", "significant_disagreement"])
def test_disagreement_requires_real_dispute(category):
    with pytest.raises(ValueError):
        parse_verdict(json.dumps(payload(category=category) | {"disputes": []}), IDS)
    with pytest.raises(ValueError):
        parse_verdict(
            json.dumps(payload(category=category) | {"shared": ["The answer is five"]}), IDS
        )


@pytest.mark.parametrize("strategy", ["voting", "ranked"])
async def test_only_survivor_cannot_authorize_consensus(make_counselor, strategy):
    result = await Orchestrator(
        [make_counselor("a"), make_counselor("b", fail=True)],
        rounds=1,
        consensus_policy=Policy(),
        synthesis_engine=build_synthesis_engine(strategy),
    ).deliberate("q")
    assert result.stopping_decision == Decision.INSUFFICIENT
    assert result.final_response == "Mock."
    assert len(result.execution.outcomes) == 3
