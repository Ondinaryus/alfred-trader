from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from alfred_trader.derivatives.operations import ArchiveOperationsStore
from alfred_trader.phase9.store import ShadowStore


APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


@pytest.fixture(autouse=True)
def isolate_streamlit_stores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AppTest may render default pages before selecting a test workspace."""
    databases = {
        "ALFRED_PAPER_DB": "paper.sqlite3",
        "ALFRED_EVOLUTION_DB": "evolution.db",
        "ALFRED_DERIVATIVES_INTELLIGENCE_DB": "derivatives-intelligence.sqlite3",
        "ALFRED_DERIVATIVES_OPERATIONS_DB": "operations.sqlite3",
        "ALFRED_DERIVATIVES_DB": "derivatives.sqlite3",
        "ALFRED_DERIVATIVES_FEATURE_DB": "derivatives-features.sqlite3",
        "ALFRED_HISTORICAL_DB": "historical.sqlite3",
        "ALFRED_HISTORY_DB": "historical.sqlite3",
        "ALFRED_NEWS_MACRO_DB": "news.sqlite3",
        "ALFRED_NEWS_DB": "news.sqlite3",
        "ALFRED_PHASE6_DB": "phase6.sqlite3",
        "ALFRED_PHASE7_DB": "phase7.sqlite3",
        "ALFRED_PHASE8_DB": "phase8.sqlite3",
        "ALFRED_PHASE9_DB": "phase9.sqlite3",
        "ALFRED_PHASE10_DB": "phase10.sqlite3",
    }
    for name, filename in databases.items():
        monkeypatch.setenv(name, str(tmp_path / filename))
    monkeypatch.setenv("ALFRED_DERIVATIVES_RAW_ROOT", str(tmp_path / "raw"))


@pytest.mark.parametrize(
    "workspace",
    ("Market & Paper", "Historical Backtest", "Derivatives", "Evolution Lab"),
)
def test_every_streamlit_workspace_smokes_without_exceptions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workspace: str
) -> None:
    app = AppTest.from_file(APP_PATH, default_timeout=30).run()
    if workspace != "Market & Paper":
        app.sidebar.radio[0].set_value(workspace).run()
    assert not app.exception
    assert app.sidebar.radio[0].value == workspace


def test_evolution_lab_is_explicitly_manual_and_non_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = AppTest.from_file(APP_PATH, default_timeout=30).run()
    app.sidebar.radio[0].set_value("Evolution Lab").run()
    rendered = "\n".join(
        element.value
        for element in (*app.caption, *app.info, *app.warning)
        if isinstance(element.value, str)
    )
    assert "does not make LONG/SHORT decisions" in rendered
    assert "autonomous switches are OFF" in rendered
    assert "DEMONSTRATION_ONLY" in rendered
    assert (tmp_path / "evolution.db").exists()


def test_derivatives_workspace_is_research_only_and_missing_is_not_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = AppTest.from_file(APP_PATH, default_timeout=30).run()
    app.sidebar.radio[0].set_value("Derivatives").run()

    rendered = "\n".join(
        str(element.value)
        for element in (*app.caption, *app.info, *app.warning, *app.metric)
    )
    assert not app.exception
    assert "RESEARCH ONLY" in rendered
    assert "UNAVAILABLE" in rendered
    assert "cannot place or authorize trades" in rendered


def test_phase10_workspace_never_creates_or_migrates_phase9_store(tmp_path: Path) -> None:
    phase9 = tmp_path / "phase9.sqlite3"
    app = AppTest.from_file(APP_PATH, default_timeout=30).run()
    app.sidebar.radio[0].set_value("Shadow Evidence Lab").run()
    assert not app.exception
    assert not phase9.exists()
    assert any("Phase 9 decision store is unavailable" in str(item.value) for item in app.warning)

    ShadowStore(phase9)
    before = phase9.read_bytes()
    app.sidebar.radio[0].set_value("Shadow Evidence Lab").run()
    assert not app.exception
    assert phase9.read_bytes() == before


def test_phase4c_archive_health_ui_is_fail_closed_and_starts_no_collector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = tmp_path / "raw"
    operations = raw / "operations.sqlite3"
    monkeypatch.setenv("ALFRED_PAPER_DB", str(tmp_path / "paper.sqlite3"))
    monkeypatch.setenv("ALFRED_EVOLUTION_DB", str(tmp_path / "evolution.db"))
    monkeypatch.setenv("ALFRED_DERIVATIVES_INTELLIGENCE_DB", str(tmp_path / "low.sqlite3"))
    monkeypatch.setenv("ALFRED_DERIVATIVES_RAW_ROOT", str(raw))
    monkeypatch.setenv("ALFRED_DERIVATIVES_OPERATIONS_DB", str(operations))
    app = AppTest.from_file(APP_PATH, default_timeout=30).run()
    app.sidebar.radio[0].set_value("Derivatives").run()
    rendered = "\n".join(str(item.value) for item in (*app.subheader, *app.info, *app.warning))
    assert "ARCHIVE HEALTH" in rendered
    assert "DERIVATIVES DATA READINESS" in rendered
    assert "DATA ACCUMULATING" in rendered
    assert ArchiveOperationsStore(operations).current_lease("alfred-derivatives-public-v1") is None


def test_evolution_lab_shows_phase4c_accumulation_without_training(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ALFRED_PAPER_DB", str(tmp_path / "paper.sqlite3"))
    monkeypatch.setenv("ALFRED_EVOLUTION_DB", str(tmp_path / "evolution.db"))
    monkeypatch.setenv("ALFRED_DERIVATIVES_RAW_ROOT", str(tmp_path / "raw"))
    monkeypatch.setenv("ALFRED_DERIVATIVES_OPERATIONS_DB", str(tmp_path / "ops.sqlite3"))
    app = AppTest.from_file(APP_PATH, default_timeout=30).run()
    app.sidebar.radio[0].set_value("Evolution Lab").run()
    rendered = "\n".join(str(item.value) for item in (*app.subheader, *app.info, *app.caption))
    assert "Derivatives archive readiness" in rendered
    assert "DATA ACCUMULATING" in rendered
    assert "training and promotion remain disabled" in rendered
