"""CI must never turn absent private evidence or a skipped suite into PASS."""
from pathlib import Path

import pytest

from scripts import ci_verify


def test_authentic_fixture_pin_is_the_verified_raw_snapshot():
    assert ci_verify.WINDOW2_FIXTURE_BYTES == 335872
    assert ci_verify.WINDOW2_FIXTURE_SHA256 == "b8f4a54c2936c4d38333ae4620d67d56f934ac685491e48c5b966d8c1f0733ea"
    assert ci_verify.WINDOW2_FINGERPRINT == "7292201090636d632d6cc46a21bde6f70ae73b4c7f0409f45de8381c92b36d2d"


def test_clean_checkout_preflight_is_blocked_not_skipped(tmp_path, capsys):
    assert ci_verify.main(["--root", str(tmp_path), "--preflight-only"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "WINDOW2_FIXTURE_NOT_PROVISIONED" in captured.err
    assert str(tmp_path) not in captured.err
    assert not (tmp_path / "data").exists()


def test_wrong_size_cannot_substitute_for_archival_evidence(tmp_path):
    path = tmp_path / "not-an-authentic-fixture.sqlite3"
    path.write_bytes(b"not the authentic snapshot")
    with pytest.raises(ci_verify.VerificationBlocked, match="SIZE_MISMATCH"):
        ci_verify.verify_window2_fixture(path)


def test_same_size_wrong_bytes_are_rejected(tmp_path):
    path = tmp_path / "not-an-authentic-fixture.sqlite3"
    path.write_bytes(b"x" * ci_verify.WINDOW2_FIXTURE_BYTES)
    with pytest.raises(ci_verify.VerificationBlocked, match="HASH_MISMATCH"):
        ci_verify.verify_window2_fixture(path)


def test_fixture_link_is_rejected(tmp_path, monkeypatch):
    path = tmp_path / "linked.sqlite3"
    monkeypatch.setattr(Path, "is_symlink", lambda value: value == path)
    with pytest.raises(ci_verify.VerificationBlocked, match="UNSAFE_PATH"):
        ci_verify.verify_window2_fixture(path)


def test_fixture_traversal_is_rejected(tmp_path):
    with pytest.raises(ci_verify.VerificationBlocked, match="UNSAFE_PATH"):
        ci_verify.verify_window2_fixture(tmp_path / ".." / "private.sqlite3")


@pytest.mark.parametrize("body", [
    "<testsuites/>",
    '<testsuites><testsuite tests="1" failures="0" errors="0" skipped="1"><testcase><skipped/></testcase></testsuite></testsuites>',
    '<testsuites><testsuite tests="1" failures="1" errors="0" skipped="0"><testcase><failure/></testcase></testsuite></testsuites>',
    '<testsuites><testsuite tests="1" failures="0" errors="1" skipped="0"><testcase><error/></testcase></testsuite></testsuites>',
    '<testsuites><testsuite tests="2" failures="0" errors="0" skipped="0"><testcase/></testsuite></testsuites>',
    '<testsuites><testsuite tests="1" failures="0" errors="0" skipped="0"><testcase><skipped/></testcase></testsuite></testsuites>',
])
def test_incomplete_or_skipped_junit_is_not_green(tmp_path, body):
    path = tmp_path / "unit-report.xml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ci_verify.VerificationBlocked, match="COMPLETE_GREEN"):
        ci_verify.complete_junit_summary(path)


@pytest.mark.parametrize("body", ["broken XML", "<testsuites><testsuite tests='bad'/></testsuites>"])
def test_invalid_junit_fails_closed(tmp_path, body):
    path = tmp_path / "unit-report.xml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ci_verify.VerificationBlocked, match="INVALID_OR_MISSING"):
        ci_verify.complete_junit_summary(path)


def test_complete_junit_counts_are_reported_without_inventing_passes(tmp_path):
    path = tmp_path / "unit-report.xml"
    path.write_text('<testsuites><testsuite tests="1" failures="0" errors="0" skipped="0"><testcase name="unit_case"/></testsuite></testsuites>', encoding="utf-8")
    assert ci_verify.complete_junit_summary(path) == {"tests": 1, "passed": 1, "failures": 0, "errors": 0, "skipped": 0}


def test_ci_runs_explicit_public_partition_before_authenticated_full_gate():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert workflow.index("python scripts/ci_verify.py --public") < workflow.index("python scripts/ci_full_gate.py")
    assert "--contract docs/CI_TEST_CONTRACT_V1.json" in workflow
    assert "needs: verify" in workflow and "--wait-seconds 1200" in workflow
    assert "python -m pytest -q |" not in workflow


def test_normal_ci_does_not_receive_secrets_or_write_permissions():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "contents: read" in workflow and "contents: write" not in workflow
    assert "pull_request_target" not in workflow and "secrets." not in workflow
    assert "persist-credentials: false" in workflow


def test_ci_does_not_invent_a_private_data_download_or_runner():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "runs-on: ubuntu-latest" in workflow
    assert "self-hosted" not in workflow
    assert "public-test-result-${{ github.run_id }}" in workflow
    assert "public-ci-result.json" in workflow and "public-ci-junit.xml" in workflow
    assert "statuses: read" in workflow and "statuses: write" not in workflow


def test_ci_creates_the_runtime_parent_before_pytest(tmp_path, monkeypatch):
    runtime = tmp_path / "not-created" / "runtime"
    report = tmp_path / "unit-ci-report.xml"
    monkeypatch.setattr(ci_verify, "verify_window2_fixture", lambda path: {"unit_fixture_identity_stub": True})

    def unit_pytest_main(arguments, plugins):
        assert runtime.is_dir()
        assert str(runtime / "cases") in arguments
        plugins[0].count = 1
        report.write_text('<testsuites><testsuite tests="1" failures="0" errors="0" skipped="0"><testcase name="unit_stub"/></testsuite></testsuites>', encoding="utf-8")
        return 0

    monkeypatch.setattr(pytest, "main", unit_pytest_main)
    assert ci_verify.run_complete_suite(tmp_path, report, basetemp=runtime) == 0
