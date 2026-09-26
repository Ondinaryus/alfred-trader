"""Safe interfaces for future research and coding agents.

External content crosses this boundary as inert evidence.  It is never executed
and it cannot mutate the Protected Constitution, model registry, or trading
runtime.  The current repository intentionally ships without an internet
research provider.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Mapping, Protocol, Sequence


RESEARCH_PROVIDER_NOT_CONFIGURED = "research_provider_not_configured"


@dataclass(frozen=True)
class ResearchQuery:
    topic: str
    questions: tuple[str, ...] = ()
    requested_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        if not self.topic.strip():
            raise ValueError("Research topic cannot be empty.")
        if self.requested_at.tzinfo is None or self.requested_at.utcoffset() is None:
            raise ValueError("requested_at must be timezone-aware.")


@dataclass(frozen=True)
class ExternalEvidence:
    """Untrusted, inert source material extracted by a configured provider."""

    source_reference: str
    claim: str
    evidence: str
    publisher: str = ""
    retrieved_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.source_reference.strip() or not self.claim.strip():
            raise ValueError("External evidence requires a source reference and claim.")
        if self.retrieved_at.tzinfo is None or self.retrieved_at.utcoffset() is None:
            raise ValueError("retrieved_at must be timezone-aware.")


@dataclass(frozen=True)
class ResearchProviderResult:
    status: str
    evidence: tuple[ExternalEvidence, ...] = ()
    message: str = ""


class ResearchProvider(Protocol):
    def retrieve(self, query: ResearchQuery) -> ResearchProviderResult: ...


class ResearchIngestionService(Protocol):
    def ingest(self, evidence: Sequence[ExternalEvidence]) -> tuple[str, ...]: ...


class ResearchAgent(Protocol):
    def investigate(self, query: ResearchQuery) -> ResearchProviderResult: ...


class UnconfiguredResearchProvider:
    """Explicit safe default: do not browse and never fabricate a source."""

    def retrieve(self, query: ResearchQuery) -> ResearchProviderResult:
        return ResearchProviderResult(
            status=RESEARCH_PROVIDER_NOT_CONFIGURED,
            message=(
                "No research provider is configured. No external source was "
                "invented or substituted."
            ),
        )


@dataclass(frozen=True)
class CodingTask:
    """Future isolated coding-agent handoff; it grants no merge authority."""

    task_id: str
    experiment_id: str
    title: str
    objective: str
    acceptance_tests: tuple[str, ...]
    suggested_branch: str
    metadata: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not all(
            value.strip()
            for value in (
                self.task_id,
                self.experiment_id,
                self.title,
                self.objective,
                self.suggested_branch,
            )
        ):
            raise ValueError("Coding tasks require non-empty identity and objective fields.")
        if not self.suggested_branch.startswith("experiment/"):
            raise ValueError("Experiment coding branches must use the experiment/ prefix.")


class CodingAgent(Protocol):
    def build_candidate(self, task: CodingTask) -> Mapping[str, object]: ...

