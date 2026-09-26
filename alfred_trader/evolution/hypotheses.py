"""Hypothesis creation, duplication checks, and rejected-idea memory lookup."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from enum import Enum
from typing import Iterable

from .audit import persist_hypothesis
from .memory import EvolutionMemory
from .models import (
    AuditActor,
    CandidateArtifact,
    CandidateStatus,
    Experiment,
    ExperimentStatus,
    Hypothesis,
    HypothesisStatus,
)


DEFAULT_SIMILARITY_THRESHOLD = 0.60

_WORD_PATTERN = re.compile(r"[a-z0-9]+")
_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "as",
        "be",
        "by",
        "for",
        "from",
        "in",
        "is",
        "it",
        "may",
        "of",
        "on",
        "or",
        "the",
        "to",
        "with",
    }
)


class RetryReason(str, Enum):
    """The only material bases declared for revisiting rejected research."""

    NEW_DATA = "NEW_DATA"
    MATERIALLY_NEW_IMPLEMENTATION = "MATERIALLY_NEW_IMPLEMENTATION"
    MATERIALLY_NEW_EVIDENCE = "MATERIALLY_NEW_EVIDENCE"
    DIFFERENT_REGIME_MOTIVATION = "DIFFERENT_REGIME_MOTIVATION"
    CHANGED_UNDERLYING_MODEL_ARCHITECTURE = (
        "CHANGED_UNDERLYING_MODEL_ARCHITECTURE"
    )


def _words(statement: str) -> tuple[str, ...]:
    return tuple(
        word
        for word in _WORD_PATTERN.findall(statement.lower())
        if word not in _STOP_WORDS
    )


def hypothesis_similarity(left: str, right: str) -> float:
    """Return a deterministic lexical similarity score within ``[0, 1]``.

    This is intentionally a basic memory-search helper, not semantic proof that
    two research questions are equivalent.  Reviewers still see the matched
    records and make the final research decision.
    """

    left_words = _words(left)
    right_words = _words(right)
    if not left_words or not right_words:
        return 0.0
    if left_words == right_words:
        return 1.0
    left_set = set(left_words)
    right_set = set(right_words)
    intersection = len(left_set & right_set)
    union = len(left_set | right_set)
    jaccard = intersection / union if union else 0.0
    containment = intersection / min(len(left_set), len(right_set))
    sequence = SequenceMatcher(
        None, " ".join(left_words), " ".join(right_words), autojunk=False
    ).ratio()
    return min(1.0, max(jaccard, sequence, containment * 0.90))


def _hypotheses(
    source: EvolutionMemory | Iterable[Hypothesis],
) -> tuple[Hypothesis, ...]:
    if isinstance(source, EvolutionMemory):
        return source.list_hypotheses()
    return tuple(source)


def find_similar_hypotheses(
    source: EvolutionMemory | Iterable[Hypothesis],
    statement: str | Hypothesis,
    *,
    target_component: str | None = None,
    threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
) -> tuple[Hypothesis, ...]:
    """Find likely duplicate hypotheses, ordered most similar first."""

    if not 0 <= threshold <= 1:
        raise ValueError("threshold must be within [0, 1].")
    if isinstance(statement, Hypothesis):
        target_component = target_component or statement.target_component
        query = statement.statement
        excluded_id = statement.hypothesis_id
    else:
        query = statement
        excluded_id = None
    if not query.strip():
        raise ValueError("statement cannot be empty.")
    component = target_component.strip().casefold() if target_component else None
    scored: list[tuple[float, Hypothesis]] = []
    for candidate in _hypotheses(source):
        if excluded_id and candidate.hypothesis_id == excluded_id:
            continue
        if component and candidate.target_component.strip().casefold() != component:
            continue
        score = hypothesis_similarity(query, candidate.statement)
        if score >= threshold:
            scored.append((score, candidate))
    scored.sort(
        key=lambda item: (
            -item[0],
            item[1].created_at,
            item[1].hypothesis_id,
        )
    )
    return tuple(candidate for _, candidate in scored)


def _resolve_hypothesis(
    memory: EvolutionMemory, hypothesis: Hypothesis | str
) -> Hypothesis | None:
    if isinstance(hypothesis, Hypothesis):
        return hypothesis
    try:
        return memory.get_hypothesis(hypothesis)
    except KeyError:
        return None


def find_related_experiments(
    memory: EvolutionMemory,
    hypothesis: Hypothesis | str,
    *,
    include_similar: bool = True,
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
) -> tuple[Experiment, ...]:
    """Return experiments linked to a hypothesis or a similar remembered idea."""

    resolved = _resolve_hypothesis(memory, hypothesis)
    if resolved is None:
        hypothesis_ids = {
            item.hypothesis_id
            for item in find_similar_hypotheses(
                memory, str(hypothesis), threshold=similarity_threshold
            )
        }
    else:
        hypothesis_ids = {resolved.hypothesis_id}
        if include_similar:
            hypothesis_ids.update(
                item.hypothesis_id
                for item in find_similar_hypotheses(
                    memory,
                    resolved,
                    target_component=resolved.target_component,
                    threshold=similarity_threshold,
                )
            )
    return tuple(
        experiment
        for experiment in memory.list_experiments()
        if experiment.hypothesis_id in hypothesis_ids
    )


def find_rejected_candidates(
    memory: EvolutionMemory,
    hypothesis: Hypothesis | str | None = None,
    *,
    include_similar: bool = True,
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
) -> tuple[CandidateArtifact, ...]:
    """Return permanently remembered rejected candidates, optionally by idea."""

    rejected = tuple(
        candidate
        for candidate in memory.list_candidates()
        if candidate.status is CandidateStatus.REJECTED
    )
    if hypothesis is None:
        return rejected
    experiment_ids = {
        experiment.experiment_id
        for experiment in find_related_experiments(
            memory,
            hypothesis,
            include_similar=include_similar,
            similarity_threshold=similarity_threshold,
        )
    }
    return tuple(
        candidate
        for candidate in rejected
        if candidate.experiment_id in experiment_ids
    )


def classify_retry_reason(reason: str) -> RetryReason | None:
    """Classify free text against the five governed retry bases."""

    normalized = " ".join(_WORD_PATTERN.findall(reason.lower()))
    token_set = set(normalized.split())
    compact = normalized.replace(" ", "_").upper()
    for retry_reason in RetryReason:
        if compact == retry_reason.value:
            return retry_reason
    if "data" in token_set and token_set & {
        "new",
        "fresh",
        "additional",
        "expanded",
        "longer",
        "independent",
    }:
        return RetryReason.NEW_DATA
    if "implementation" in token_set and token_set & {
        "material",
        "materially",
        "new",
        "changed",
        "different",
        "revised",
    }:
        return RetryReason.MATERIALLY_NEW_IMPLEMENTATION
    if "evidence" in token_set and token_set & {
        "material",
        "materially",
        "new",
        "additional",
        "independent",
    }:
        return RetryReason.MATERIALLY_NEW_EVIDENCE
    if "regime" in token_set and token_set & {
        "different",
        "new",
        "changed",
        "alternative",
    }:
        return RetryReason.DIFFERENT_REGIME_MOTIVATION
    if "architecture" in token_set and token_set & {
        "changed",
        "new",
        "different",
        "revised",
        "underlying",
    }:
        return RetryReason.CHANGED_UNDERLYING_MODEL_ARCHITECTURE
    return None


def validate_retry_reason(reason: str | None) -> RetryReason:
    """Require a material retry basis and return its normalized category."""

    if not reason or not reason.strip():
        raise ValueError("A rejected idea may be retried only with a retry reason.")
    classified = classify_retry_reason(reason)
    if classified is None:
        allowed = ", ".join(item.value for item in RetryReason)
        raise ValueError(
            "Retry reason must identify a material change: " + allowed + "."
        )
    return classified


def _has_rejected_outcome(
    memory: EvolutionMemory, hypothesis: Hypothesis
) -> bool:
    if hypothesis.status is HypothesisStatus.REJECTED:
        return True
    exact_experiments = tuple(
        experiment
        for experiment in memory.list_experiments()
        if experiment.hypothesis_id == hypothesis.hypothesis_id
    )
    if any(
        experiment.status
        in {ExperimentStatus.REJECTED, ExperimentStatus.FAILED}
        for experiment in exact_experiments
    ):
        return True
    experiment_ids = {item.experiment_id for item in exact_experiments}
    return any(
        candidate.status is CandidateStatus.REJECTED
        and candidate.experiment_id in experiment_ids
        for candidate in memory.list_candidates()
    )


class HypothesisService:
    """Create linked hypotheses only after searching permanent memory."""

    def __init__(self, memory: EvolutionMemory) -> None:
        self.memory = memory

    def create(
        self,
        hypothesis: Hypothesis,
        *,
        actor: AuditActor | str = AuditActor.HUMAN,
        reason: str = "Testable hypothesis added to Evolution research memory.",
        similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    ) -> Hypothesis:
        for observation_id in hypothesis.source_observation_ids:
            self.memory.get_observation(observation_id)
        for research_id in hypothesis.source_research_ids:
            self.memory.get_research_item(research_id)

        similar = find_similar_hypotheses(
            self.memory,
            hypothesis,
            target_component=hypothesis.target_component,
            threshold=similarity_threshold,
        )

        if hypothesis.retry_reason and not hypothesis.retry_of_hypothesis_id:
            raise ValueError("retry_reason requires retry_of_hypothesis_id.")

        retry_target: Hypothesis | None = None
        retry_category: RetryReason | None = None
        if hypothesis.retry_of_hypothesis_id:
            retry_target = self.memory.get_hypothesis(
                hypothesis.retry_of_hypothesis_id
            )
            retry_category = validate_retry_reason(hypothesis.retry_reason)
            if not _has_rejected_outcome(self.memory, retry_target):
                raise ValueError(
                    "retry_of_hypothesis_id must identify rejected or failed research."
                )
            if hypothesis_similarity(
                hypothesis.statement, retry_target.statement
            ) < similarity_threshold:
                raise ValueError(
                    "A retry must remain recognizably related to the rejected hypothesis."
                )

        if similar and retry_target is None:
            identifiers = ", ".join(item.hypothesis_id for item in similar)
            raise ValueError(
                "A similar hypothesis already exists in Evolution memory "
                f"({identifiers}). Link a materially changed retry instead."
            )
        if similar and retry_target is not None and all(
            item.hypothesis_id != retry_target.hypothesis_id for item in similar
        ):
            identifiers = ", ".join(item.hypothesis_id for item in similar)
            raise ValueError(
                "The retry target does not account for similar remembered hypotheses: "
                f"{identifiers}."
            )

        audit_reason = reason
        if retry_target is not None and retry_category is not None:
            audit_reason = (
                f"{reason} Governed retry basis: {retry_category.value}; "
                f"prior hypothesis: {retry_target.hypothesis_id}."
            )
        persist_hypothesis(
            self.memory,
            hypothesis,
            actor=actor,
            reason=audit_reason,
        )
        return hypothesis


def create_hypothesis(
    memory: EvolutionMemory,
    hypothesis: Hypothesis,
    *,
    actor: AuditActor | str = AuditActor.HUMAN,
    reason: str = "Testable hypothesis added to Evolution research memory.",
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
) -> Hypothesis:
    return HypothesisService(memory).create(
        hypothesis,
        actor=actor,
        reason=reason,
        similarity_threshold=similarity_threshold,
    )


add_hypothesis = create_hypothesis


__all__ = [
    "DEFAULT_SIMILARITY_THRESHOLD",
    "HypothesisService",
    "RetryReason",
    "add_hypothesis",
    "classify_retry_reason",
    "create_hypothesis",
    "find_rejected_candidates",
    "find_related_experiments",
    "find_similar_hypotheses",
    "hypothesis_similarity",
    "validate_retry_reason",
]
