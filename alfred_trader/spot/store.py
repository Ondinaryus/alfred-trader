"""Explicit external SQLite append-only observation store. No network or datasets."""
from __future__ import annotations

from contextlib import contextmanager, closing, nullcontext
from dataclasses import asdict, replace
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
from typing import Callable, Iterator

from alfred_trader.evolution.authorization_contracts import canonical, fingerprint, require
from alfred_trader.evolution.models import utc_now
from alfred_trader.evolution.outcome_contracts import utc
from .contracts import (CaptureContext, RawSpotMessage, RawStorageReceipt, SpotObservation, Provenance, byte_hash,
    decode_context, decode_candle, decode_observation)
from .parser import parse_spot_kline


TABLES = {"raw_messages", "candle_versions", "observation_links", "gaps", "revisions",
          "collector_checkpoints", "archive_manifests", "seals", "raw_storage_receipts"}


def external_path(path: str | Path) -> Path:
    if not str(path).strip() or not Path(path).is_absolute() or ".." in Path(path).parts:
        raise ValueError("Explicit absolute external spot database path required.")
    from .validation import check_path
    value = Path(path)
    check_path(value)
    repository = Path(__file__).resolve().parents[2]
    if repository == value or repository in value.resolve().parents:
        raise ValueError("Spot evidence cannot use a repository database.")
    return value


class SpotEvidenceStore:
    def __init__(self, path: str | Path, *, read_only: bool = False,
                 clock: Callable[[], datetime] = utc_now) -> None:
        self.path, self.read_only, self.clock = external_path(path), read_only, clock
        if read_only and not self.path.is_file():
            raise FileNotFoundError(self.path)
        if self.path.exists():
            with closing(sqlite3.connect(self.path.as_uri()+"?mode=ro", uri=True)) as db:
                names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if names - TABLES:
                    raise ValueError("Dedicated spot evidence store required.")
        if not read_only:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.transaction() as db:
                for table in sorted(TABLES):
                    db.execute(f"CREATE TABLE IF NOT EXISTS {table} (record_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, payload_json TEXT NOT NULL)")
                    db.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_update BEFORE UPDATE ON {table} BEGIN SELECT RAISE(ABORT,'append-only evidence'); END")
                    db.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_delete BEFORE DELETE ON {table} BEGIN SELECT RAISE(ABORT,'append-only evidence'); END")

    @contextmanager
    def transaction(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        if write and self.read_only:
            raise ValueError("Read-only spot adapter cannot mutate evidence.")
        db = sqlite3.connect(self.path.as_uri()+"?mode=ro", uri=True) if not write else sqlite3.connect(self.path, timeout=30)
        try:
            if write:
                db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        finally:
            db.close()  # Includes rollback of uncommitted exceptional paths.

    def _insert(self, db, table: str, identity: str, payload: dict) -> bool:
        text, proof = canonical(payload), fingerprint(payload)
        old = db.execute(f"SELECT fingerprint,payload_json FROM {table} WHERE record_id=?", (identity,)).fetchone()
        if old:
            if old != (proof,text):
                raise ValueError("Immutable spot identity conflict.")
            return False
        db.execute(f"INSERT INTO {table} VALUES (?,?,?)", (identity,proof,text))
        return True

    def _records(self, db, table: str) -> list[tuple[str, dict]]:
        values = []
        for identity, proof, text in db.execute(f"SELECT record_id,fingerprint,payload_json FROM {table} ORDER BY rowid"):
            data = json.loads(text)
            if fingerprint(data) != proof:
                raise ValueError("Spot evidence tampering detected.")
            values.append((identity,data))
        return values

    def records(self, table: str) -> tuple[tuple[str, dict], ...]:
        if table not in TABLES:
            raise ValueError("Unknown spot evidence table.")
        with self.transaction(write=False) as db:
            return tuple(self._records(db,table))

    def capture(self, payload: bytes, context: CaptureContext, *, after_raw: Callable[[], None] | None = None) -> SpotObservation:
        if type(payload) is not bytes or not payload:
            raise ValueError("Exact nonempty received bytes required.")
        slot = fingerprint([context.source,context.endpoint,context.session_id,context.local_sequence])
        identity = fingerprint([slot,byte_hash(payload)])
        raw = RawSpotMessage(identity,context,payload.hex(),byte_hash(payload))
        # Raw commit MUST precede decoding/parsing, including malformed messages.
        with self.transaction() as db:
            existing_raw=dict(self._records(db,"raw_messages")).get(identity)
            if existing_raw is not None:
                original=decode_context(existing_raw["context"])
                if asdict(replace(context,received_at=original.received_at)) != asdict(original):
                    raise ValueError("Existing raw acquisition metadata cannot be relabelled.")
                context=original  # Repeated delivery never changes first receipt or provenance.
                raw=RawSpotMessage(identity,original,payload.hex(),byte_hash(payload))
            collisions=[key for key,data in self._records(db,"raw_messages")
                        if fingerprint([data["context"]["source"],data["context"]["endpoint"],
                                        data["context"]["session_id"],data["context"]["local_sequence"]]) == slot and key != identity]
            self._insert(db,"raw_messages",identity,asdict(raw))
            for previous in collisions:
                conflict_id=fingerprint(sorted([previous,identity]))
                if any(key == conflict_id for key,_ in self._records(db,"revisions")):
                    continue
                self._insert(db,"revisions",conflict_id,
                    {"kind":"LOCAL_SEQUENCE_CONFLICT","previous_message":previous,"current_message":identity,
                     "observed_at":utc(self.clock())})
        durable = utc(self.clock())  # Observed only after synchronous raw commit completes.
        with self.transaction() as db:
            acknowledged=dict(self._records(db,"raw_storage_receipts")).get(identity)
            if acknowledged is None:
                acknowledgement=RawStorageReceipt(identity,raw.fingerprint,durable,durable >= context.received_at)
                self._insert(db,"raw_storage_receipts",identity,asdict(acknowledgement))
            else:
                durable=datetime.fromisoformat(acknowledged["durable_storage_at"])
        if after_raw:
            after_raw()
        candle = parse_spot_kline(payload)
        from urllib.parse import urlparse
        endpoint=urlparse(context.endpoint)
        if (context.exchange != "BINANCE" or context.source != "binance_public_spot" or context.transport != "WEBSOCKET"
            or endpoint.scheme != "wss" or endpoint.hostname != "stream.binance.com"
            or endpoint.username is not None or endpoint.password is not None
            or endpoint.path != "/ws/" + candle.symbol.lower() + "@kline_15m" or endpoint.query or endpoint.fragment):
            raise ValueError("This parser requires explicit Binance spot WebSocket identity.")
        validated = utc(self.clock())
        if durable < context.received_at or validated < durable:
            raise ValueError("Clock reversal; raw evidence preserved, availability unavailable.")
        available = None
        if context.clock_health == "HEALTHY" and context.uncertainty_seconds is not None:
            available = validated + timedelta(seconds=context.uncertainty_seconds)
            if context.received_at - timedelta(seconds=context.uncertainty_seconds) < candle.close_at:
                available = None  # Finality cannot backdate a prematurely observed final.
        version_id = fingerprint([context.source,context.exchange,"SPOT",candle.fingerprint])
        with self.transaction() as db:
            existing = next((value for key,value in self._records(db,"observation_links") if key == identity),None)
            if existing:
                return decode_observation(existing)
            prior = [(key,data) for key,data in self._records(db,"candle_versions")
                     if data["candle_key"] == candle.candle_key and data["source"] == context.source]
            previous = prior[-1][0] if prior else None
            record = {"source":context.source,"market_type":"SPOT","candle_key":candle.candle_key,
                      "parsed":asdict(candle),"parsed_hash":candle.fingerprint}
            self._insert(db,"candle_versions",version_id,record)
            if previous is not None and previous != version_id:
                old = decode_candle(prior[-1][1]["parsed"])
                revision = {"candle_key":candle.candle_key,"previous":previous,"current":version_id,
                            "message_id":identity,"observed_at":validated,
                            "conflict":old.provider_final and candle.provider_final}
                self._insert(db,"revisions",identity,revision)
            observation = SpotObservation(identity,identity,version_id,candle.fingerprint,durable,validated,
                                          available,context.provenance,previous)
            self._insert(db,"observation_links",identity,asdict(observation))
            if candle.provider_final and context.provenance is Provenance.OBSERVED_LIVE:
                live_versions={data["candle_version_id"] for _,data in self._records(db,"observation_links")
                               if data["provenance"] == Provenance.OBSERVED_LIVE.value}
                finals = [decode_candle(data["parsed"]) for key,data in self._records(db,"candle_versions")
                          if key in live_versions and data["source"] == context.source
                          and data["parsed"]["symbol"] == candle.symbol and data["parsed"]["provider_final"]
                          and decode_candle(data["parsed"]).open_at < candle.open_at]
                if finals:
                    last = max(finals,key=lambda c:c.open_at)
                    if candle.open_at > last.open_at + timedelta(minutes=15):
                        self._gap(db,context.session_id,candle.symbol,last.open_at+timedelta(minutes=15),candle.open_at,"CANDLE_GRID_MISSING_FINAL")
        return observation

    def _gap(self, db, session: str, symbol: str, start: datetime, end: datetime, reason: str) -> str:
        require(session,symbol,reason)
        start,end = utc(start),utc(end)
        if start > end:
            raise ValueError("Invalid gap range.")
        data={"session":session,"symbol":symbol,"start":start,"end":end,"reason":reason,"resolved":False}
        identity=fingerprint(data)
        if not any(key == identity for key,_ in self._records(db,"gaps")):
            self._insert(db,"gaps",identity,{**data,"recorded_at":utc(self.clock())})
        return identity

    def record_gap(self, session: str, symbol: str, start: datetime, end: datetime, *, reason: str) -> str:
        with self.transaction() as db:
            return self._gap(db,session,symbol,start,end,reason)

    def checkpoint(self, session: str, message_id: str) -> str:
        with self.transaction() as db:
            observations=dict(self._records(db,"observation_links"))
            if message_id not in observations:
                raise ValueError("Checkpoint requires a committed parsed observation.")
            raw=dict(self._records(db,"raw_messages"))[message_id]
            if raw["context"]["session_id"] != session:
                raise ValueError("Checkpoint session conflict.")
            data={"session":session,"message_id":message_id,"local_sequence":raw["context"]["local_sequence"]}
            existing=[value for _,value in self._records(db,"collector_checkpoints") if value["session"] == session]
            if existing and data["local_sequence"] < max(v["local_sequence"] for v in existing):
                raise ValueError("Checkpoint cannot move backwards.")
            identity=fingerprint(data); self._insert(db,"collector_checkpoints",identity,data)
            return identity

    def restart(self, previous_session: str, new_session: str, symbol: str, restarted_at: datetime) -> str:
        """Explicit outage evidence; no recovery connection or automatic backfill."""
        require(previous_session,new_session,symbol)
        with self.transaction() as db:
            checkpoints=[data for _,data in self._records(db,"collector_checkpoints") if data["session"] == previous_session]
            if not checkpoints:
                raise ValueError("Restart requires the previous durable checkpoint.")
            last=max(checkpoints,key=lambda data:data["local_sequence"])
            observation=decode_observation(dict(self._records(db,"observation_links"))[last["message_id"]])
            return self._gap(db,new_session,symbol,observation.validated_at,restarted_at,"RESTART_OUTAGE")

    def audit_grid(self, symbol: str, start: datetime, end: datetime, *, session: str) -> tuple[str, ...]:
        """Explicit completed-bar coverage request; missing tail finals are gaps too."""
        start,end=utc(start),utc(end)
        if start >= end or end > utc(self.clock()) or int(start.timestamp()*1000)%900000 or int(end.timestamp()*1000)%900000:
            raise ValueError("Expected coverage must use ordered 15m boundaries.")
        identities=[]
        with self.transaction() as db:
            live_versions={data["candle_version_id"] for _,data in self._records(db,"observation_links")
                           if data["provenance"] == Provenance.OBSERVED_LIVE.value}
            present={decode_candle(data["parsed"]).open_at for key,data in self._records(db,"candle_versions")
                     if key in live_versions and data["parsed"]["symbol"] == symbol and data["parsed"]["provider_final"]}
            point=start
            while point < end:
                following=point+timedelta(minutes=15)
                if point not in present:
                    identities.append(self._gap(db,session,symbol,point,following,"EXPECTED_FINAL_MISSING"))
                point=following
        return tuple(identities)

    def seal(self) -> str:
        """Complete deterministic store inventory; no dataset, feature or label generation."""
        with self.transaction() as db:
            self.verify(db=db)
            members={table:[[key,fingerprint(data)] for key,data in sorted(self._records(db,table))]
                     for table in sorted(TABLES-{"archive_manifests","seals"})}
            candles=[decode_candle(data["parsed"]) for _,data in self._records(db,"candle_versions")]
            manifest={"version":"spot-archive-manifest-v1","members":members,
                      "symbols":sorted({c.symbol for c in candles}),
                      "parser_versions":sorted({c.parser_version for c in candles}),
                      "collector_versions":sorted({data["context"]["collector_version"] for _,data in self._records(db,"raw_messages")}),
                      "start":min((c.open_at for c in candles),default=None),
                      "end":max((c.close_at for c in candles),default=None),
                      "coverage":{"parsed_versions":len(candles),"final_versions":sum(c.provider_final for c in candles),
                                  "gaps":len(members["gaps"]),"revisions":len(members["revisions"])}}
            identity=fingerprint(manifest)
            self._insert(db,"archive_manifests",identity,manifest)
            self._insert(db,"seals",identity,{"manifest_id":identity,"manifest_fingerprint":identity,"version":"spot-seal-v1"})
            return identity

    def verify(self, *, db: sqlite3.Connection | None = None) -> None:
        with (nullcontext(db) if db is not None else self.transaction(write=False)) as db:
            records={table:dict(self._records(db,table)) for table in TABLES}
            for identity,raw in records["raw_messages"].items():
                context=decode_context(raw["context"])
                slot=fingerprint([context.source,context.endpoint,context.session_id,context.local_sequence])
                if (identity != fingerprint([slot,raw["payload_hash"]])
                    or byte_hash(bytes.fromhex(raw["payload_hex"])) != raw["payload_hash"]):
                    raise ValueError("Raw identity/bytes hash conflict.")
            for identity,ack in records["raw_storage_receipts"].items():
                raw=records["raw_messages"][identity]
                receipt=decode_context(raw["context"]).received_at
                durable=utc(datetime.fromisoformat(ack["durable_storage_at"]))
                if (ack["message_id"] != identity or ack["message_fingerprint"] != fingerprint(raw)
                    or ack["clock_order_verified"] != (durable >= receipt)):
                    raise ValueError("Durable raw storage receipt conflict.")
            for _,record in records["candle_versions"].items():
                candle=decode_candle(record["parsed"])
                if candle.fingerprint != record["parsed_hash"] or candle.candle_key != record["candle_key"]:
                    raise ValueError("Parsed candle hash conflict.")
            for _,data in records["observation_links"].items():
                observation=decode_observation(data)
                raw=records["raw_messages"][observation.message_id]
                parsed=parse_spot_kline(bytes.fromhex(raw["payload_hex"]))
                context=decode_context(raw["context"])
                ack=records["raw_storage_receipts"][observation.message_id]
                expected=None
                if context.clock_health == "HEALTHY" and context.uncertainty_seconds is not None:
                    if context.received_at-timedelta(seconds=context.uncertainty_seconds) >= parsed.close_at:
                        expected=observation.validated_at+timedelta(seconds=context.uncertainty_seconds)
                if (parsed.fingerprint != observation.candle_fingerprint
                    or records["candle_versions"][observation.candle_version_id]["parsed_hash"] != parsed.fingerprint
                    or observation.durable_storage_at < context.received_at
                    or observation.durable_storage_at != datetime.fromisoformat(ack["durable_storage_at"])
                    or observation.validated_at < observation.durable_storage_at
                    or observation.available_at != expected or observation.provenance != context.provenance):
                    raise ValueError("Raw/parsed observation binding conflict.")
            for identity,seal in records["seals"].items():
                manifest=records["archive_manifests"][seal["manifest_id"]]
                if fingerprint(manifest) != identity or seal["manifest_fingerprint"] != identity:
                    raise ValueError("Seal conflict.")
                for table,members in manifest["members"].items():
                    for key,proof in members:
                        if fingerprint(records[table][key]) != proof:
                            raise ValueError("Sealed membership conflict.")
