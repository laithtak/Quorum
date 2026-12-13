"""Tests for until-consensus deliberation mode."""

import json
from unittest.mock import patch

import pytest

from council import CompletionResult
from council.agreement import Decision
from council.consensus import check_consensus
from council.models import TurnRecord
from council.orchestrator import Orchestrator


def scripted_judge(member, agree_on):
    async def complete(messages):
        if "Compare agreement only" not in messages[-2].content:
            return CompletionResult("Point B.")
        ids = list(json.loads(messages[-1].content)["candidates"])
        agree = ids[0] == f"r{agree_on}c0"
        return CompletionResult(
            json.dumps(
                {
                    "schema_version": 1,
                    "candidate_ids": ids,
                    "category": "full_agreement" if agree else "insufficient_information",
                    "shared": ["Point B."] if agree else [],
                    "disputes": [],
                    "rationale": "Compared replies.",
                }
            )
        )

    member.provider.complete = complete


@pytest.mark.asyncio
async def test_stops_early_when_consensus_reached(make_counselor):
    c1 = make_counselor(name="A", response="Point A.")
    c2 = make_counselor(name="B", response="Point B.")
    orch = Orchestrator(
        counselors=[c1, c2],
        until_consensus=True,
        max_rounds=10,
        synthesizer_index=0,
    )

    scripted_judge(c1, 2)
    result = await orch.deliberate("Consensus early stop")
    assert result.stopping_decision == Decision.AGREEMENT
    assert result.rounds_completed == 2
    assert len([t for t in result.turns if t.content.startswith("Consensus check:")]) == 2
    assert result.final_response


@pytest.mark.asyncio
async def test_stops_at_max_rounds_without_consensus(make_counselor):
    c1 = make_counselor(name="A", response="Point A.")
    c2 = make_counselor(name="B", response="Point B.")
    orch = Orchestrator(
        counselors=[c1, c2],
        until_consensus=True,
        max_rounds=3,
        synthesizer_index=0,
    )

    scripted_judge(c1, 4)
    result = await orch.deliberate("Max rounds cap")
    assert result.stopping_decision == Decision.LIMIT
    assert result.rounds_completed == 3
    assert len(result.assessments) == 3
    assert result.final_response


@pytest.mark.asyncio
async def test_fixed_rounds_unchanged(make_counselor):
    c1 = make_counselor(name="A", response="Point A.")
    c2 = make_counselor(name="B", response="Point B.")
    orch = Orchestrator(counselors=[c1, c2], rounds=3)

    with patch("council.orchestrator.assess") as mock_check:
        result = await orch.deliberate("Fixed rounds")

    mock_check.assert_not_called()
    assert result.rounds_completed == 3
    assert len(result.turns) == 6


@pytest.mark.asyncio
async def test_streaming_yields_consensus_checks(make_counselor):
    c1 = make_counselor(name="A", response="Point A.")
    c2 = make_counselor(name="B", response="Point B.")
    orch = Orchestrator(
        counselors=[c1, c2],
        until_consensus=True,
        max_rounds=5,
        synthesizer_index=0,
    )

    scripted_judge(c1, 2)
    items = [item async for item in orch.deliberate_stream("Stream consensus")]

    consensus_items = [
        i for i in items if isinstance(i, TurnRecord) and i.content.startswith("Consensus check:")
    ]
    assert len(consensus_items) == 2


@pytest.mark.asyncio
async def test_check_consensus_rejects_free_text_yes(make_counselor):
    judge = make_counselor(name="Judge", response="YES, they agree.")
    agreed, verdict, turn = await check_consensus(judge, [], round_num=1)
    assert agreed is False
    assert "YES" in verdict
    assert turn.content.startswith("Consensus check:")


@pytest.mark.asyncio
async def test_build_from_dict_until_consensus_settings():
    from council.config import build_from_dict

    data = {
        "settings": {
            "until_consensus": True,
            "max_rounds": 12,
            "rounds": 99,
        },
        "counselors": [{"provider": "ollama", "model": "llama3.1"}],
    }
    orch = build_from_dict(data)
    assert orch.until_consensus is True
    assert orch.max_rounds == 12
