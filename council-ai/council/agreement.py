"""Consensus wire contract and deterministic stopping rules. No provider dependencies."""

from __future__ import annotations

from collections import Counter
from enum import Enum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Category(str, Enum):
    FULL_AGREEMENT = "full_agreement"
    PARTIAL_AGREEMENT = "partial_agreement"
    SIGNIFICANT_DISAGREEMENT = "significant_disagreement"
    INSUFFICIENT_INFORMATION = "insufficient_information"
    INDETERMINATE = "indeterminate"


class Decision(str, Enum):
    CONTINUE = "continue"
    AGREEMENT = "stop_with_agreement"
    WITHOUT = "stop_without_agreement"
    LIMIT = "maximum_rounds"
    INSUFFICIENT = "insufficient_candidates"
    INDETERMINATE = "stop_indeterminate"


class Candidate(Frozen):
    id: str
    counselor_id: int
    model: str
    provider: str
    round: int
    content: str
    outcome: Literal["success", "failed", "missing"]
    parents: tuple[str, ...]


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1024)]
Refs = Annotated[tuple[str, ...], Field(min_length=1, max_length=128)]


class Dispute(Frozen):
    proposition: Text
    supporting: Refs
    opposing: Refs
    uncertainty: Text | None
    minority_position: Text | None
    resolution: Literal["unresolved", "resolved"]
    evidence_required: Text | None


class Verdict(Frozen):
    """Only the judge-authored fields. No authority to choose when to stop."""

    schema_version: Literal[1]
    category: Category
    candidate_ids: Refs
    shared: tuple[Text, ...] = Field(max_length=16)
    disputes: tuple[Dispute, ...] = Field(max_length=16)
    rationale: Text

    @model_validator(mode="after")
    def coherent(self) -> Verdict:
        ids = set(self.candidate_ids)
        if len(ids) != len(self.candidate_ids):
            raise ValueError("Repeated candidate")
        for dispute in self.disputes:
            refs = dispute.supporting + dispute.opposing
            if len(set(refs)) != len(refs) or not set(refs) <= ids:
                raise ValueError("Unknown, repeated or opposing reference")
            if dispute.proposition in self.shared:
                raise ValueError("Shared and disputed proposition")
        if self.category == Category.FULL_AGREEMENT and (not self.shared or self.disputes):
            raise ValueError("Full agreement requires shared conclusions without disputes")
        if self.category == Category.PARTIAL_AGREEMENT and (not self.shared or not self.disputes):
            raise ValueError("Partial agreement requires common ground and a dispute")
        if self.category == Category.SIGNIFICANT_DISAGREEMENT and not self.disputes:
            raise ValueError("Missing disputed proposition")
        return self


class Policy(Frozen):
    mode: Literal["unanimous", "simple", "qualified"] = "unanimous"
    qualified_percent: int = Field(default=67, strict=True, gt=50, le=100)
    min_valid: int = Field(default=2, strict=True, ge=2)
    max_unresolved: int = Field(default=0, strict=True, ge=0)
    stop_on_indeterminate: bool = True
    retries: int = Field(default=0, strict=True, ge=0, le=1)

    def required(self, configured: int) -> int:
        if self.mode == "simple":
            return configured // 2 + 1
        if self.mode == "qualified":
            return (configured * self.qualified_percent + 99) // 100
        return configured

    def decide(
        self,
        verdict: Verdict | None,
        configured: int,
        valid: int,
        matching: int,
        *,
        last: bool,
        fixed: bool,
    ) -> Decision:
        if valid < self.min_valid or valid < self.required(configured):
            return Decision.INSUFFICIENT
        if verdict and verdict.category in (Category.FULL_AGREEMENT, Category.PARTIAL_AGREEMENT):
            unresolved = sum(d.resolution == "unresolved" for d in verdict.disputes)
            if (
                matching >= self.required(configured)
                and unresolved <= self.max_unresolved
                and (self.mode != "unanimous" or verdict.category == Category.FULL_AGREEMENT)
            ):
                return Decision.AGREEMENT
        if fixed:
            return Decision.WITHOUT
        if last:
            return Decision.LIMIT
        if self.stop_on_indeterminate and (
            not verdict or verdict.category == Category.INDETERMINATE
        ):
            return Decision.INDETERMINATE
        return Decision.CONTINUE


ValidationStatus = Literal["valid", "invalid", "provider_error", "insufficient", "input_limit"]


class Summary(Frozen):
    """Safe for the diagnostic record. No free-form model text."""

    assessment_id: UUID
    run_id: UUID
    round: int
    schema_version: Literal[1] = 1
    category: Category
    configured: int
    eligible: int
    successful: int
    matching: int
    required: int
    judge_slot: int
    validation: ValidationStatus
    decision: Decision
    verification: Literal["not_performed"] = "not_performed"


class Assessment(Summary):
    judge_model: str
    candidate_ids: tuple[str, ...]
    shared: tuple[str, ...]
    disputes: tuple[Dispute, ...]
    rationale: str

    @property
    def unresolved(self) -> tuple[Dispute, ...]:
        return tuple(d for d in self.disputes if d.resolution == "unresolved")

    @property
    def minority_opinions(self) -> tuple[str, ...]:
        return tuple(d.minority_position for d in self.disputes if d.minority_position)


def matching_count(candidates: list[Candidate]) -> int:
    counts = Counter(c.content.strip() for c in candidates if c.outcome == "success")
    return max(counts.values(), default=0)
