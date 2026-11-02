"""Read-only SPOT availability queries; no Entry features, labels or training rows."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from alfred_trader.spot.store import SpotEvidenceStore
from alfred_trader.spot.contracts import Provenance, decode_context, decode_candle, decode_observation
from .outcome_contracts import utc


@dataclass(frozen=True)
class SpotAsOfEvidence:
    observation_id: str
    candle_version_id: str
    provenance: Provenance
    available_at: datetime | None
    eligible: bool
    reasons: tuple[str, ...]


class SpotProvenanceAdapter:
    def __init__(self, path: str | Path) -> None:
        self.store=SpotEvidenceStore(path,read_only=True)

    def as_of(self, symbol: str, open_at: datetime, decision_at: datetime) -> SpotAsOfEvidence | None:
        with self.store.transaction(write=False) as db:
            self.store.verify(db=db)
            records={table:tuple(self.store._records(db,table)) for table in
                     ("candle_versions","raw_messages","observation_links","gaps","revisions")}
        opened,decision=utc(open_at),utc(decision_at)
        candles=dict(records["candle_versions"])
        raw=dict(records["raw_messages"])
        observations=[]
        for _,data in records["observation_links"]:
            observation=decode_observation(data)
            candle=decode_candle(candles[observation.candle_version_id]["parsed"])
            if (candle.symbol == symbol.upper() and candle.open_at == opened
                and observation.validated_at <= decision):
                observations.append((observation,candle))
        if not observations:
            return None
        versions={}
        for pair in sorted(observations,key=lambda pair:(pair[0].validated_at,pair[0].observation_id)):
            key=pair[0].candle_version_id
            if key not in versions or (versions[key][0].provenance is Provenance.RETROSPECTIVE_UNATTESTED
                                       and pair[0].provenance is Provenance.OBSERVED_LIVE):
                versions[key]=pair  # Duplicate observations never move first verified live availability.
        observation,candle=max(versions.values(),key=lambda pair:(pair[0].validated_at,pair[0].observation_id))
        reasons=set()
        context=decode_context(raw[observation.message_id]["context"])
        if observation.provenance is not Provenance.OBSERVED_LIVE:
            reasons.add("RETROSPECTIVE_RESEARCH_ONLY")
        if not candle.provider_final:
            reasons.add("PROVIDER_FINALITY_UNAVAILABLE")
        if observation.available_at is None or observation.available_at > decision:
            reasons.add("VERIFIED_AVAILABILITY_UNAVAILABLE")
        if context.clock_health != "HEALTHY":
            reasons.add("CLOCK_UNVERIFIED")
        for _,gap in records["gaps"]:
            if (datetime.fromisoformat(gap["recorded_at"]) <= decision and gap["symbol"] == candle.symbol
                and datetime.fromisoformat(gap["start"]) <= candle.close_at and datetime.fromisoformat(gap["end"]) > candle.open_at):
                reasons.add("UNRESOLVED_GAP")
        for _,revision in records["revisions"]:
            if revision.get("kind") == "LOCAL_SEQUENCE_CONFLICT":
                if (datetime.fromisoformat(revision["observed_at"]) <= decision
                    and observation.message_id in {revision["previous_message"],revision["current_message"]}):
                    reasons.add("LOCAL_SEQUENCE_CONFLICT")
                continue
            if (revision["candle_key"] == candle.candle_key and revision["conflict"]
                and datetime.fromisoformat(revision["observed_at"]) <= decision):
                reasons.add("CONFLICTING_FINAL_REVISION")
        return SpotAsOfEvidence(observation.observation_id,observation.candle_version_id,
            observation.provenance,observation.available_at,not reasons,tuple(sorted(reasons)))
