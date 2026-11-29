"""scripts/db-restore-check.sh: 임시 컨테이너 복원, 결과 확인, 항상 정리."""

import os
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "db-restore-check.sh"

FAKE_DOCKER = """#!/usr/bin/env bash
echo "$*" >> "$FAKE_LOG"
case "$1" in
  run) echo container-id ;;
  rm) ;;
  exec)
    case "$*" in
      *pg_isready*) ;;
      *pg_restore*) head -c 5 | grep -q PGDMP || { echo "pg_restore: error" >&2; exit 1; } ;;
      *alembic_version*) echo a9c4e2f7b513 ;;
      *"count(*) FROM products"*) echo 3 ;;
      *"count(*) FROM reviews"*) echo 10 ;;
      *"count(*) FROM analysis_jobs"*) echo 4 ;;
      *"count(*) FROM review_analyses"*) echo 9 ;;
      *) echo "unexpected exec: $*" >&2; exit 9 ;;
    esac ;;
  *) echo "unexpected: $*" >&2; exit 9 ;;
esac
"""


@pytest.fixture
def run(tmp_path):
    fake = tmp_path / "fake-docker"
    fake.write_text(FAKE_DOCKER)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "calls.log"

    def _run(*args, **env):
        full = {"PATH": os.environ["PATH"], "DOCKER_CMD": str(fake), "FAKE_LOG": str(log), **env}
        result = subprocess.run(
            ["bash", str(SCRIPT), *args], env=full, capture_output=True, text=True, timeout=30
        )
        return result, log.read_text().splitlines() if log.exists() else []

    return _run


def test_requires_readable_dump(run, tmp_path):
    result, calls = run(str(tmp_path / "missing.dump"))
    assert result.returncode == 2 and calls == []


def test_restores_reports_counts_and_removes_container(run, tmp_path):
    dump = tmp_path / "review_data.dump"
    dump.write_bytes(b"PGDMP archive")
    result, calls = run(str(dump), EXPECT_REVISION="a9c4e2f7b513")
    assert result.returncode == 0, result.stderr
    last = dict(p.split("=", 1) for p in result.stdout.strip().splitlines()[-1].split())
    assert last["status"] == "ok" and last["revision"] == "a9c4e2f7b513"
    assert (last["products"], last["reviews"], last["analysis_jobs"]) == ("3", "10", "4")
    assert any("--exit-on-error" in c for c in calls)
    assert calls[-1].startswith("rm -f review-restore-check-")


def test_failed_restore_or_wrong_revision_still_cleans_up(run, tmp_path):
    broken = tmp_path / "broken.dump"
    broken.write_bytes(b"garbage")
    result, calls = run(str(broken))
    assert result.returncode != 0 and calls[-1].startswith("rm -f ")
    good = tmp_path / "good.dump"
    good.write_bytes(b"PGDMP archive")
    result, calls = run(str(good), EXPECT_REVISION="other")
    assert result.returncode == 1 and "마이그레이션 버전" in result.stderr
    assert calls[-1].startswith("rm -f ")
