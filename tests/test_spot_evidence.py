"""Synthetic captured bytes, external temp SQLite only. Never connect or collect."""
from dataclasses import replace
from datetime import datetime,timedelta,timezone
import json
from pathlib import Path
import sqlite3

import pytest

from alfred_trader.spot.contracts import CaptureContext,Provenance
from alfred_trader.spot.store import SpotEvidenceStore
from alfred_trader.evolution.spot_provenance import SpotProvenanceAdapter


OPEN=datetime(2026,1,1,tzinfo=timezone.utc)


def payload(*, index=0, final=True, close="101", event=True):
    opened=OPEN+timedelta(minutes=15*index)
    start=int(opened.timestamp()*1000)
    data={"e":"kline","s":"BTCUSDT","k":{"s":"BTCUSDT","i":"15m","t":start,"T":start+899999,
          "o":"100","h":"105","l":"95","c":close,"v":"10","x":final,"f":1,"L":5,"n":5}}
    if event:data["E"]=start+900100
    return json.dumps(data).encode()


@pytest.fixture
def evidence(tmp_path,monkeypatch):
    import socket
    monkeypatch.setattr(socket,"create_connection",lambda *a,**k:pytest.fail("Network forbidden"))
    now=[OPEN+timedelta(minutes=15,seconds=3)]
    store=SpotEvidenceStore(tmp_path/"spot.db",clock=lambda:now[0])
    context=CaptureContext("binance_public_spot","BINANCE","wss://stream.binance.com:9443/ws/btcusdt@kline_15m",
        "WEBSOCKET","session",1,OPEN+timedelta(minutes=15,seconds=1),"offline-test-v1",Provenance.OBSERVED_LIVE,"HEALTHY",0.1)
    return store,context,now


def test_raw_committed_before_parse_and_malformed_preserved(evidence):
    store,context,_=evidence
    def check():
        assert len(store.records("raw_messages"))==1
        assert not store.records("candle_versions")
    observation=store.capture(payload(),context,after_raw=check)
    assert bytes.fromhex(store.records("raw_messages")[0][1]["payload_hex"])==payload()
    assert observation.available_at>context.received_at
    with pytest.raises(ValueError):store.capture(b"not json",replace(context,local_sequence=2))
    assert len(store.records("raw_messages"))==2
    assert len(store.records("observation_links"))==1
    assert len(store.records("raw_storage_receipts"))==2


def test_final_partial_delayed_receipt_and_idempotence(evidence):
    store,context,now=evidence
    partial=store.capture(payload(final=False),context)
    adapter=SpotProvenanceAdapter(store.path)
    assert not adapter.as_of("BTCUSDT",OPEN,now[0]+timedelta(seconds=1)).eligible
    now[0]+=timedelta(minutes=5)
    final=store.capture(payload(),replace(context,local_sequence=2,received_at=now[0]-timedelta(seconds=1)))
    assert final.available_at>partial.validated_at
    assert adapter.as_of("BTCUSDT",OPEN,final.available_at).eligible
    assert store.capture(payload(),replace(context,local_sequence=2,received_at=now[0]-timedelta(seconds=1)))==final
    assert len(store.records("raw_messages"))==2


def test_revision_history_and_as_of_no_future_rewrite(evidence):
    store,context,now=evidence
    first=store.capture(payload(),context)
    now[0]+=timedelta(minutes=1)
    second=store.capture(payload(close="102"),replace(context,local_sequence=2,received_at=now[0]-timedelta(seconds=1)))
    assert second.prior_version_id==first.candle_version_id
    assert len(store.records("candle_versions"))==2
    adapter=SpotProvenanceAdapter(store.path)
    assert adapter.as_of("BTCUSDT",OPEN,first.available_at).eligible
    assert "CONFLICTING_FINAL_REVISION" in adapter.as_of("BTCUSDT",OPEN,second.available_at).reasons


@pytest.mark.parametrize("changes",[{"clock_health":"UNKNOWN"},{"uncertainty_seconds":None},{"clock_health":"UNHEALTHY"}])
def test_unverified_clocks_fail_closed(evidence,changes):
    store,context,now=evidence
    observation=store.capture(payload(),replace(context,**changes))
    assert observation.available_at is None
    assert not SpotProvenanceAdapter(store.path).as_of("BTCUSDT",OPEN,now[0]+timedelta(seconds=10)).eligible


def test_uncertainty_delays_availability_and_clock_reversal(evidence):
    store,context,now=evidence
    observation=store.capture(payload(),context)
    adapter=SpotProvenanceAdapter(store.path)
    assert not adapter.as_of("BTCUSDT",OPEN,observation.validated_at).eligible
    assert adapter.as_of("BTCUSDT",OPEN,observation.available_at).eligible
    with pytest.raises(ValueError):replace(context,received_at=datetime(2026,1,1))
    with pytest.raises(ValueError):replace(context,uncertainty_seconds=-1)
    now[0]=OPEN
    with pytest.raises(ValueError,match="Clock reversal"):
        store.capture(payload(),replace(context,local_sequence=2))
    assert len(store.records("raw_messages"))==2


@pytest.mark.parametrize("field,value",[("x",None),("x","true"),("t",None),("T",0),("i","1m"),("c","NaN")])
def test_invalid_provider_metadata_preserves_raw(evidence,field,value):
    store,context,_=evidence
    data=json.loads(payload());data["k"][field]=value
    with pytest.raises(ValueError):store.capture(json.dumps(data).encode(),context)
    assert len(store.records("raw_messages"))==1
    assert not store.records("observation_links")


def test_absent_source_event_not_invented(evidence):
    store,context,_=evidence
    store.capture(payload(event=False),context)
    assert store.records("candle_versions")[0][1]["parsed"]["source_event_at"] is None
    assert store.records("candle_versions")[0][1]["parsed"]["provider_sequence_guarantee"]=="NOT_SUPPLIED"


def test_crash_checkpoint_restart_and_tail_gap(evidence):
    store,context,now=evidence
    def crash():raise RuntimeError("crash after raw")
    with pytest.raises(RuntimeError):store.capture(payload(),context,after_raw=crash)
    with pytest.raises(ValueError):store.checkpoint("session",store.records("raw_messages")[0][0])
    observation=store.capture(payload(),context)
    identity=store.checkpoint("session",observation.message_id)
    assert store.checkpoint("session",observation.message_id)==identity
    now[0]+=timedelta(hours=1)
    store.restart("session","restarted","BTCUSDT",now[0])
    assert len(store.audit_grid("BTCUSDT",OPEN,OPEN+timedelta(minutes=45),session="session"))==2
    assert len(store.records("gaps"))==3


def test_grid_gap_and_backfill_do_not_erase_outage(evidence):
    store,context,now=evidence
    store.capture(payload(),context)
    now[0]+=timedelta(minutes=30)
    store.capture(payload(index=2),replace(context,local_sequence=2,received_at=now[0]-timedelta(seconds=1)))
    assert len(store.records("gaps"))==1
    now[0]+=timedelta(minutes=1)
    observation=store.capture(payload(index=1),replace(context,local_sequence=3,received_at=now[0]-timedelta(seconds=1),
        provenance=Provenance.RETROSPECTIVE_UNATTESTED))
    assert len(store.records("gaps"))==1
    result=SpotProvenanceAdapter(store.path).as_of("BTCUSDT",OPEN+timedelta(minutes=15),observation.available_at)
    assert not result.eligible and "RETROSPECTIVE_RESEARCH_ONLY" in result.reasons and "UNRESOLVED_GAP" in result.reasons


def test_sequence_collision_preserves_both_bytes(evidence):
    store,context,now=evidence
    store.capture(payload(),context)
    now[0]+=timedelta(seconds=1)
    observation=store.capture(payload(close="102"),context)
    assert len(store.records("raw_messages"))==2
    assert "LOCAL_SEQUENCE_CONFLICT" in SpotProvenanceAdapter(store.path).as_of("BTCUSDT",OPEN,observation.available_at).reasons


def test_duplicate_observation_keeps_first_availability(evidence):
    store,context,now=evidence
    first=store.capture(payload(),context)
    now[0]+=timedelta(minutes=1)
    assert store.capture(payload(),replace(context,received_at=now[0]-timedelta(seconds=1)))==first
    store.capture(payload(),replace(context,local_sequence=2,received_at=now[0]-timedelta(seconds=1)))
    result=SpotProvenanceAdapter(store.path).as_of("BTCUSDT",OPEN,now[0]+timedelta(seconds=1))
    assert result.available_at==first.available_at and result.eligible


def test_existing_provenance_cannot_be_relabelled(evidence):
    store,context,_=evidence
    historical=replace(context,provenance=Provenance.RETROSPECTIVE_UNATTESTED)
    store.capture(payload(),historical)
    with pytest.raises(ValueError,match="relabelled"):
        store.capture(payload(),context)


def test_seals_deterministic_append_only_and_tampering(evidence):
    store,context,now=evidence
    store.capture(payload(),context)
    seal=store.seal(); assert store.seal()==seal;store.verify()
    now[0]+=timedelta(minutes=15)
    store.capture(payload(index=1),replace(context,local_sequence=2,received_at=now[0]-timedelta(seconds=1)))
    assert store.seal()!=seal and len(store.records("seals"))==2
    with sqlite3.connect(store.path) as db:
        with pytest.raises(sqlite3.IntegrityError):db.execute("DELETE FROM raw_messages")
        db.execute("DROP TRIGGER raw_messages_no_update")
        db.execute("UPDATE raw_messages SET fingerprint='tampered'")
    with pytest.raises(ValueError,match="tampering"):store.verify()


def test_explicit_external_read_only_and_legacy_non_upgrade(evidence):
    store,context,_=evidence
    repository = Path(__file__).resolve().parents[1]
    for path in ("", "relative.db", repository/"data"/"alfred_historical.sqlite3"):
        with pytest.raises(ValueError):SpotEvidenceStore(path)
    adapter=SpotProvenanceAdapter(store.path)
    with pytest.raises(ValueError):adapter.store.capture(payload(),context)
    with pytest.raises(ValueError):SpotProvenanceAdapter(repository/"data"/"alfred_historical.sqlite3")
    with pytest.raises(ValueError):store.capture(payload(),replace(context,endpoint="wss://fstream.binance.com/ws/btcusdt@kline_15m"))


def test_no_network_training_or_feature_generation_imports():
    import ast
    repository = Path(__file__).resolve().parents[1]
    for path in [*(repository/"alfred_trader/spot").glob("*.py"),repository/"alfred_trader/evolution/spot_provenance.py"]:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node,ast.Attribute):
                assert node.attr not in {"urlopen", "fit", "create_connection", "register", "promote"}
                if node.attr == "connect":
                    assert isinstance(node.value,ast.Name) and node.value.id == "sqlite3"
