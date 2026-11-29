"""scripts/db-backup.sh: 보관 위치 필수, 검증 실패 시 파일 미보존, 회전, 스트림 업로드.

실제 docker 대신 같은 인자를 받는 가짜 compose 명령으로 돌린다.
"""

import hashlib
import os
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "db-backup.sh"
DUMP = b"PGDMP fake archive body"

FAKE_COMPOSE = """#!/usr/bin/env bash
# exec -T db pg_dump ... / exec -T db pg_restore --list
case "$*" in
  *pg_dump*)
    [[ -n "${FAKE_DUMP_FAIL:-}" ]] && { printf 'PGDMP partial'; exit 1; }
    printf '%s' "${FAKE_DUMP:-PGDMP fake archive body}" ;;
  *"pg_restore --list"*)
    head -c 5 | grep -q PGDMP ;;
  *) echo "unexpected: $*" >&2; exit 9 ;;
esac
"""


@pytest.fixture
def run(tmp_path):
    fake = tmp_path / "fake-compose"
    fake.write_text(FAKE_COMPOSE)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)

    def _run(**env):
        full = {"PATH": os.environ["PATH"], "COMPOSE_CMD": str(fake), **env}
        return subprocess.run(
            ["bash", str(SCRIPT)], env=full, capture_output=True, text=True, timeout=30
        )

    return _run


def summary(result) -> dict:
    return dict(part.split("=", 1) for part in result.stdout.strip().splitlines()[-1].split())


def test_requires_exactly_one_destination(run, tmp_path):
    none = run()
    assert none.returncode == 2 and "보관 위치" in none.stderr
    both = run(BACKUP_DIR=str(tmp_path / "b"), BACKUP_STREAM_CMD="cat >/dev/null")
    assert both.returncode == 2
    assert run(BACKUP_DIR=str(tmp_path / "b"), BACKUP_KEEP="0").returncode == 2
    assert run(BACKUP_DIR=str(tmp_path / "b"), BACKUP_STAMP="today").returncode == 2


def test_dir_mode_writes_verified_dump_and_checksum(run, tmp_path):
    out = tmp_path / "backups"
    result = run(BACKUP_DIR=str(out), BACKUP_STAMP="20261129T010203Z")
    assert result.returncode == 0, result.stderr
    dump = out / "review_data-20261129T010203Z.dump"
    digest = hashlib.sha256(DUMP).hexdigest()
    assert dump.read_bytes() == DUMP
    assert (out / f"{dump.name}.sha256").read_text().split()[0] == digest
    assert stat.S_IMODE(dump.stat().st_mode) == 0o600
    assert summary(result) == {
        "status": "ok",
        "mode": "dir",
        "name": dump.name,
        "bytes": str(len(DUMP)),
        "sha256": digest,
    }


def test_failed_or_unreadable_dump_leaves_nothing(run, tmp_path):
    out = tmp_path / "backups"
    assert run(BACKUP_DIR=str(out), FAKE_DUMP_FAIL="1").returncode != 0
    assert run(BACKUP_DIR=str(out), FAKE_DUMP="not an archive").returncode != 0
    assert list(out.iterdir()) == []


def test_keeps_only_latest_backups(run, tmp_path):
    out = tmp_path / "backups"
    for day in ("27", "28", "29"):
        result = run(BACKUP_DIR=str(out), BACKUP_KEEP="2", BACKUP_STAMP=f"202611{day}T000000Z")
        assert result.returncode == 0, result.stderr
    (out / "unrelated.txt").write_text("keep")
    names = sorted(p.name for p in out.iterdir())
    assert names == [
        "review_data-20261128T000000Z.dump",
        "review_data-20261128T000000Z.dump.sha256",
        "review_data-20261129T000000Z.dump",
        "review_data-20261129T000000Z.dump.sha256",
        "unrelated.txt",
    ]


def test_stream_mode_uploads_without_local_file(run, tmp_path):
    target = tmp_path / "remote"
    target.mkdir()
    result = run(BACKUP_STREAM_CMD=f"cat > {target}/{{name}}", BACKUP_STAMP="20261129T010203Z")
    assert result.returncode == 0, result.stderr
    uploaded = target / "review_data-20261129T010203Z.dump"
    assert uploaded.read_bytes() == DUMP
    info = summary(result)
    assert info["mode"] == "stream" and info["bytes"] == str(len(DUMP))
    assert info["sha256"] == hashlib.sha256(DUMP).hexdigest()


def test_stream_mode_fails_when_upload_fails(run):
    assert run(BACKUP_STREAM_CMD="cat >/dev/null; exit 3").returncode != 0
