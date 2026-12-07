"""운영 장애 점검: 판정 규칙과 백업 나이."""

import json
import os
from datetime import UTC, datetime, timedelta

from review_data.core.service.ops_check import (
    Thresholds,
    backup_age_from_log,
    backup_age_seconds,
    evaluate,
    last_result,
    report,
)

HEALTHY = {
    "analysis_paused": False,
    "backlog_jobs": 3,
    "oldest_queued_seconds": 600,
    "seconds_since_last_done": 60,
    "recent_timeouts": 0,
    "v4_service": "ok",
}


def kinds(facts, limits=None):
    return [a["kind"] for a in evaluate(facts, limits or Thresholds())]


def test_healthy_system_has_no_alerts():
    assert kinds(HEALTHY) == []


def test_queue_stall_timeouts_and_service():
    facts = {
        **HEALTHY,
        "oldest_queued_seconds": 3 * 3600,
        "seconds_since_last_done": 45 * 60,
        "recent_timeouts": 12,
        "v4_service": "unreachable",
    }
    assert kinds(facts) == ["queue_oldest", "completion_stalled", "timeouts", "v4_service"]


def test_never_finished_counts_as_stalled_only_with_backlog():
    assert kinds({**HEALTHY, "seconds_since_last_done": None}) == ["completion_stalled"]
    idle = {**HEALTHY, "backlog_jobs": 0, "seconds_since_last_done": None}
    assert kinds(idle) == []


def test_operator_pause_replaces_queue_alerts():
    facts = {**HEALTHY, "analysis_paused": True, "oldest_queued_seconds": 99999}
    assert kinds(facts) == ["analysis_paused"]


def test_backup_age_only_checked_when_given():
    assert kinds(HEALTHY) == []
    assert kinds({**HEALTHY, "backup_age_seconds": None}) == ["backup_age"]
    assert kinds({**HEALTHY, "backup_age_seconds": 27 * 3600}) == ["backup_age"]
    assert kinds({**HEALTHY, "backup_age_seconds": 3600}) == []


def test_thresholds_are_adjustable():
    facts = {**HEALTHY, "recent_timeouts": 3}
    assert kinds(facts) == [] and kinds(facts, Thresholds(timeouts=3)) == ["timeouts"]


def test_backup_age_reads_newest_backup_name(tmp_path):
    now = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
    assert backup_age_seconds(tmp_path / "missing", now) is None
    for name in (
        "review_data-20261128T120000Z.dump",
        "review_data-20261129T060000Z.dump",
        "review_data-20261129T060000Z.dump.sha256",
        ".review_data-20261129T110000Z.dump.partial",
    ):
        (tmp_path / name).write_text("x")
    assert backup_age_seconds(tmp_path, now) == 6 * 3600


def test_backup_age_from_log_uses_last_successful_line():
    now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    lines = [
        "status=ok mode=stream name=review_data-20261207T182300Z.dump bytes=10 sha256=aa",
        "status=ok mode=stream name=review_data-20261208T062300Z.dump bytes=10 sha256=bb",
        # 다음 날 실패: 오류 출력만 남고 성공 줄은 없다.
        "pg_dump: error: connection to server failed",
        "status=failed name=review_data-20261208T110000Z.dump",
        "",
    ]
    assert backup_age_from_log(lines, now) == 5 * 3600 + 37 * 60
    assert backup_age_from_log([], now) is None
    assert backup_age_from_log(["status=ok name=other.dump", "no fields"], now) is None


def test_backup_log_age_feeds_backup_alert():
    now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    old = ["status=ok mode=stream name=review_data-20261206T182300Z.dump bytes=1 sha256=a"]
    age = backup_age_from_log(old, now)
    assert kinds({**HEALTHY, "backup_age_seconds": age}) == ["backup_age"]


async def test_collect_reads_queue_timeouts_and_pause(session_factory, tmp_path):
    from datetime import timedelta

    from review_data.core.db.analysis_repository import FAILURE_REASONS
    from review_data.core.db.models import AnalysisJob, ProductRow
    from review_data.core.db.pipeline_control import set_paused
    from review_data.core.service.ops_check import collect, report
    from tests.test_analysis_pipeline import config

    now = datetime.now(UTC)
    # v4 서비스 확인은 HTTP라 이 테스트에서는 주소를 비워 '미설정'으로 둔다.
    offline = config(ai_analysis_enabled=False, v4_analyze_url=None, v4_internal_token=None)
    async with session_factory() as s:
        for i in range(12):
            s.add(ProductRow(platform="kurly", product_id=f"p{i}", name="상품", url="https://x"))
        await s.flush()
        s.add(
            AnalysisJob(
                platform="kurly",
                product_id="p0",
                status="queued",
                input_review_count=10,
                created_at=now - timedelta(hours=3),
            )
        )
        s.add(
            AnalysisJob(
                platform="kurly",
                product_id="p1",
                status="done",
                input_review_count=10,
                completed_at=now - timedelta(hours=1),
            )
        )
        # 시간 초과로 다시 대기 중인 작업 10건
        for i in range(2, 12):
            s.add(
                AnalysisJob(
                    platform="kurly",
                    product_id=f"p{i}",
                    status="queued",
                    last_error=FAILURE_REASONS["timeout"],
                    created_at=now,
                )
            )
        await s.commit()
    (tmp_path / "review_data-20200101T000000Z.dump").write_text("x")
    async with session_factory() as s:
        facts = await collect(s, offline, backup_dir=tmp_path, now=now)
    assert facts["backlog_jobs"] == 11 and facts["recent_timeouts"] == 10
    assert facts["oldest_queued_seconds"] == 3 * 3600
    assert facts["seconds_since_last_done"] == 3600 and facts["v4_service"] == "disabled"
    result = report(facts)
    assert not result["ok"]
    assert [a["kind"] for a in result["alerts"]] == [
        "queue_oldest",
        "completion_stalled",
        "timeouts",
        "backup_age",
    ]

    async with session_factory() as s:
        await set_paused(s, "analysis", True)
        await s.commit()
    async with session_factory() as s:
        paused = report(await collect(s, offline, now=now))
    # 멈춤은 알려 주지만 장애가 아니다. 시간 초과 경고는 그대로 남는다.
    assert [a["kind"] for a in paused["alerts"]] == ["analysis_paused", "timeouts"]
    assert not paused["ok"]


async def test_collect_uses_backup_log_when_given(session_factory):
    from review_data.core.service.ops_check import collect
    from tests.test_analysis_pipeline import config

    now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    offline = config(ai_analysis_enabled=False, v4_analyze_url=None, v4_internal_token=None)
    line = "status=ok mode=stream name=review_data-20261208T062300Z.dump bytes=1 sha256=a"
    async with session_factory() as s:
        facts = await collect(s, offline, backup_log=[line], now=now)
        empty = await collect(s, offline, backup_log=[], now=now)
        unchecked = await collect(s, offline, now=now)
    assert facts["backup_age_seconds"] == 5 * 3600 + 37 * 60
    # 로그가 비었으면 '백업 없음'으로 경고하고, 옵션이 없으면 백업을 보지 않는다.
    assert "backup_age_seconds" in empty and empty["backup_age_seconds"] is None
    assert "backup_age_seconds" not in unchecked


def test_cli_reads_backup_log_from_file_or_stdin(monkeypatch, tmp_path):
    from typer.testing import CliRunner

    from review_data import cli

    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://x/y")
    seen = []

    async def fake(backup_dir, limits, backup_log=None):
        seen.append(backup_log)
        return report(HEALTHY, limits)

    monkeypatch.setattr(cli, "_run_ops_check", fake)
    runner = CliRunner()
    log = tmp_path / "db-backup.log"
    log.write_text("x\nstatus=ok name=review_data-20261208T062300Z.dump\n", encoding="utf-8")
    assert runner.invoke(cli.app, ["ops-check", "--backup-log", str(log)]).exit_code == 0
    piped = runner.invoke(cli.app, ["ops-check", "--backup-log", "-"], input="a\nb\n")
    assert piped.exit_code == 0
    missing = runner.invoke(cli.app, ["ops-check", "--backup-log", str(tmp_path / "none")])
    assert missing.exit_code == 0
    assert seen == [
        ["x", "status=ok name=review_data-20261208T062300Z.dump"],
        ["a", "b"],
        [],
    ]
    both = runner.invoke(
        cli.app, ["ops-check", "--backup-dir", str(tmp_path), "--backup-log", str(log)]
    )
    assert both.exit_code != 0 and len(seen) == 3


def test_cli_exit_code_follows_report(monkeypatch):
    import json

    from typer.testing import CliRunner

    from review_data import cli
    from review_data.core.service.ops_check import report

    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://x/y")
    facts = {**HEALTHY}

    async def fake(backup_dir, limits, backup_log=None):
        return report(facts, limits)

    monkeypatch.setattr(cli, "_run_ops_check", fake)
    runner = CliRunner()
    healthy = runner.invoke(cli.app, ["ops-check"])
    assert healthy.exit_code == 0 and json.loads(healthy.stdout)["ok"] is True
    facts["recent_timeouts"] = 5
    broken = runner.invoke(cli.app, ["ops-check", "--timeouts", "5"])
    assert broken.exit_code == 1
    assert [a["kind"] for a in json.loads(broken.stdout)["alerts"]] == ["timeouts"]


def _write_result(path, body, checked):
    path.write_text(body, encoding="utf-8")
    os.utime(path, (checked.timestamp(), checked.timestamp()))


def test_last_result_shows_failures_but_not_operator_pause(tmp_path):
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    path = tmp_path / "ops-check.last"
    result = report({**HEALTHY, "analysis_paused": True, "backup_age_seconds": None})
    # cron 출력 앞에 경고 문구가 섞여도 마지막 결과 줄을 읽는다.
    _write_result(path, "warning: something\n" + json.dumps(result) + "\n", now)
    shown = last_result(path, now + timedelta(minutes=5))
    assert shown["state"] == "alerts"
    assert shown["checked_at"] == now.isoformat()
    assert [a["kind"] for a in shown["alerts"]] == ["backup_age"]
    # 화면에는 판정 근거 값(facts, value)을 싣지 않는다.
    assert set(shown["alerts"][0]) == {"kind", "message"}


def test_last_result_ok_missing_stale_and_unreadable(tmp_path):
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    path = tmp_path / "ops-check.last"
    assert last_result(path, now)["state"] == "missing"

    _write_result(path, json.dumps(report(HEALTHY)), now)
    assert last_result(path, now + timedelta(minutes=10))["state"] == "ok"
    # 10분마다 도는 cron이 30분 넘게 결과를 바꾸지 않았으면 점검이 멈춘 것이다.
    assert last_result(path, now + timedelta(minutes=31))["state"] == "stale"

    _write_result(path, "Error: database is not reachable\n", now)
    unreadable = last_result(path, now)
    assert unreadable["state"] == "unreadable" and unreadable["alerts"] == []
