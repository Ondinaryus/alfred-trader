"""Fail-closed CI entrypoint; never fetch, encode or publish a private fixture.

A Window 2 input must be provisioned by a separately authorized mechanism.
Content identity is not a grant to expose private data to untrusted CI code.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import subprocess
import xml.etree.ElementTree as ET

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import ci_contract

WINDOW2_FIXTURE_SHA256 = "b8f4a54c2936c4d38333ae4620d67d56f934ac685491e48c5b966d8c1f0733ea"
WINDOW2_FIXTURE_BYTES = 335872
WINDOW2_FINGERPRINT = "7292201090636d632d6cc46a21bde6f70ae73b4c7f0409f45de8381c92b36d2d"


class VerificationBlocked(ValueError):
    """A required verification input or complete green result is unavailable."""


def verify_window2_fixture(path: Path) -> dict[str, str | int]:
    """Verify the exact authentic V1 snapshot without SQLite or outputting data."""
    path = path.absolute()
    if ".." in path.parts:
        raise VerificationBlocked("WINDOW2_FIXTURE_UNSAFE_PATH")
    try:
        for item in (path, *path.parents):
            if item.is_symlink() or (item.exists() and getattr(item.lstat(), "st_file_attributes", 0)
                                     & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)):
                raise VerificationBlocked("WINDOW2_FIXTURE_UNSAFE_PATH")
        if not path.is_file():
            raise VerificationBlocked("WINDOW2_FIXTURE_NOT_PROVISIONED")
        if path.stat().st_size != WINDOW2_FIXTURE_BYTES:
            raise VerificationBlocked("WINDOW2_FIXTURE_SIZE_MISMATCH")
        raw = path.read_bytes()
    except OSError as error:
        raise VerificationBlocked("WINDOW2_FIXTURE_UNREADABLE") from error
    if len(raw) != WINDOW2_FIXTURE_BYTES or hashlib.sha256(raw).hexdigest() != WINDOW2_FIXTURE_SHA256:
        raise VerificationBlocked("WINDOW2_FIXTURE_HASH_MISMATCH")
    return {"sha256": WINDOW2_FIXTURE_SHA256, "bytes": WINDOW2_FIXTURE_BYTES}


def complete_junit_summary(path: Path) -> dict[str, int]:
    """Reject empty, partial, failed, errored or skipped test reports."""
    try:
        root = ET.fromstring(path.read_bytes())
        suites = list(root.iter("testsuite"))
        cases = list(root.iter("testcase"))
        counts = {key: sum(int(suite.attrib.get(key, "0")) for suite in suites)
                  for key in ("tests", "failures", "errors", "skipped")}
    except (OSError, ValueError, ET.ParseError) as error:
        raise VerificationBlocked("CI_JUNIT_INVALID_OR_MISSING") from error
    if (not suites or not cases or counts["tests"] != len(cases) or counts["tests"] <= 0
            or any(counts[key] != 0 for key in ("failures", "errors", "skipped"))
            or any(case.find(tag) is not None for case in cases for tag in ("failure", "error", "skipped"))):
        raise VerificationBlocked("CI_COMPLETE_GREEN_SUITE_REQUIRED")
    counts["passed"] = counts["tests"]
    return counts


def run_complete_suite(root: Path, junit_path: Path, *, plugins: tuple = (), basetemp: Path | None = None) -> int:
    """Run the entire tests directory with a real, pinned input and no skips."""
    verify_window2_fixture(root / "data/phase10_shadow_evidence.sqlite3")
    if os.environ.get("PYTEST_ADDOPTS", "").strip():
        raise VerificationBlocked("CI_TEST_SELECTION_OVERRIDE_DENIED")
    import pytest

    class CompleteCollection:
        count = 0

        def pytest_deselected(self, items) -> None:
            raise pytest.UsageError("CI_TEST_DESELECTION_DENIED")

        def pytest_collection_finish(self, session) -> None:
            self.count = len(session.items)
            if not self.count:
                raise pytest.UsageError("CI_EMPTY_COLLECTION_DENIED")

    collection = CompleteCollection()
    temp = basetemp or Path(tempfile.mkdtemp(prefix="alfred-ci-"))
    temp.mkdir(parents=True, exist_ok=True)
    code = pytest.main(["-q", "--tb=short", "--rootdir", str(root), "-o", "addopts=",
                        "-o", "cache_dir=" + str(temp / "cache"), "--basetemp", str(temp / "cases"),
                        "--junitxml", str(junit_path), str(root / "tests")], plugins=[collection, *plugins])
    if code != 0:
        return int(code)
    counts = complete_junit_summary(junit_path)
    if counts["tests"] != collection.count:
        raise VerificationBlocked("CI_COLLECTED_EXECUTED_COUNT_MISMATCH")
    print("CI_TEST_SUMMARY_JSON=" + json.dumps(counts, sort_keys=True))
    print(f"{counts['passed']} passed")
    return 0


def git_identity(root: Path, expected_commit: str) -> tuple[str, str]:
    """Bind only a clean, exact committed checkout; never a source overlay."""
    ci_contract.object_id(expected_commit)
    def query(*args: str) -> str:
        result = subprocess.run(["git", "--no-optional-locks", "--no-replace-objects", "-c", "core.fsmonitor=false", *args],
            cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if result.returncode:
            raise VerificationBlocked("CI_GIT_IDENTITY_UNAVAILABLE")
        return result.stdout.decode("utf-8").strip()
    commit, tree = query("rev-parse", "HEAD"), query("rev-parse", "HEAD^{tree}")
    if commit != expected_commit or query("status", "--porcelain=v1", "--untracked-files=all"):
        raise VerificationBlocked("CI_EXACT_CLEAN_COMMIT_REQUIRED")
    return ci_contract.object_id(commit), ci_contract.object_id(tree)


class PublicPartition:
    """All tests are assigned explicitly; two are required externally, not skips."""
    def __init__(self, contract: dict) -> None:
        self.contract = contract
        self.public: list[str] = []

    def pytest_deselected(self, items) -> None:
        raise VerificationBlocked("CI_UNDECLARED_TEST_DESELECTION_DENIED")

    def pytest_collection_modifyitems(self, session, config, items) -> None:
        collected = [item.nodeid for item in items]
        if sorted(collected) != self.contract["all_nodes"]:
            expected, actual = set(self.contract["all_nodes"]), set(collected)
            print("CI_COLLECTION_DRIFT_JSON=" + json.dumps({"expected_count": len(expected), "actual_count": len(actual),
                "missing": sorted(expected - actual)[:20], "extra": sorted(actual - expected)[:20]}, sort_keys=True), flush=True)
        self.public, private = ci_contract.partition(collected, self.contract)
        by_id = {item.nodeid: item for item in items}
        items[:] = [by_id[node] for node in self.public]
        print("CI_EXPLICIT_PARTITION_JSON=" + json.dumps({"all": len(self.contract["all_nodes"]),
            "public": len(self.public), "confidential_required_externally": private,
            "confidential_state": "PENDING_AUTHENTICATED_LOCAL_VERIFICATION", "silently_skipped": 0}, sort_keys=True))


def run_public_suite(root: Path, contract_path: Path, commit: str, result_path: Path, junit_path: Path,
                     *, plugins: tuple = (), basetemp: Path | None = None) -> int:
    """Execute the complete public partition without any private input."""
    if os.environ.get("PYTEST_ADDOPTS", "").strip():
        raise VerificationBlocked("CI_TEST_SELECTION_OVERRIDE_DENIED")
    if (root / "data/phase10_shadow_evidence.sqlite3").exists():
        raise VerificationBlocked("PUBLIC_CI_PRIVATE_INPUT_PRESENT")
    identity = git_identity(root, commit)
    contract = ci_contract.load_contract(contract_path)
    partitioner = PublicPartition(contract)
    import pytest
    temp = basetemp or Path(tempfile.mkdtemp(prefix="alfred-public-ci-"))
    temp.mkdir(parents=True, exist_ok=True)
    code = pytest.main(["-q", "--tb=short", "--rootdir", str(root), "-o", "addopts=", "-o", "cache_dir=" + str(temp / "cache"),
        "--basetemp", str(temp / "cases"), "--junitxml", str(junit_path), str(root / "tests")], plugins=[partitioner, *plugins])
    if code:
        return int(code)
    counts = complete_junit_summary(junit_path)
    xml = ET.fromstring(junit_path.read_bytes())
    nodes = [case.attrib.get("classname", "").replace(".", "/") + ".py::" + case.attrib.get("name", "") for case in xml.iter("testcase")]
    if nodes != partitioner.public or counts["tests"] != len(partitioner.public):
        raise VerificationBlocked("CI_PUBLIC_COLLECTION_EXECUTION_MISMATCH")
    if git_identity(root, commit) != identity:
        raise VerificationBlocked("CI_SOURCE_CHANGED_DURING_TESTS")
    value = {"schema": "ALFRED-PUBLIC-CI-RESULT-1", "commit": identity[0], "tree": identity[1],
        "contract_sha256": ci_contract.fingerprint(contract), "version": ci_contract.CONTRACT_VERSION,
        "all_count": len(contract["all_nodes"]), "public_count": len(partitioner.public),
        "public_nodes_sha256": ci_contract.fingerprint(partitioner.public), "private_nodes": list(ci_contract.PRIVATE_NODES),
        "private_state": "PENDING_AUTHENTICATED_LOCAL_VERIFICATION", "counts": counts, "full_gate_green": False}
    ci_contract.validate_public_result(value, contract, *identity)
    with result_path.open("xb") as stream:
        stream.write(ci_contract.canonical(value))
    print("CI_PUBLIC_RESULT_JSON=" + json.dumps(value, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--preflight-only", action="store_true")
    parser.add_argument("--junit", type=Path)
    parser.add_argument("--public", action="store_true", help="Run the explicit fixture-independent partition only")
    parser.add_argument("--contract", type=Path)
    parser.add_argument("--commit")
    parser.add_argument("--result", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.public:
            if not all((args.contract, args.commit, args.result, args.junit)) or args.preflight_only:
                raise VerificationBlocked("PUBLIC_CI_EXPLICIT_CONTRACT_COMMIT_AND_OUTPUTS_REQUIRED")
            return run_public_suite(args.root, args.contract, args.commit, args.result, args.junit)
        fixture = verify_window2_fixture(args.root / "data/phase10_shadow_evidence.sqlite3")
        if args.preflight_only:
            print(json.dumps({"status": "PINNED_LOCAL_INPUT_VERIFIED", **fixture,
                              "authorization_or_privacy_clearance": False}, sort_keys=True))
            return 0
        output = args.junit or Path(tempfile.mkdtemp(prefix="alfred-ci-report-")) / "results.xml"
        return run_complete_suite(args.root, output)
    except (VerificationBlocked, ci_contract.ContractBlocked) as error:
        print(json.dumps({"status": "BLOCKED", "reason": str(error)}, sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
