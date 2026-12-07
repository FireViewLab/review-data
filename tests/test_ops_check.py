"""운영 장애 점검: 판정 규칙과 백업 나이."""

import json
import os
from datetime import UTC, datetime, timedelta

from review_data.core.service.ops_check import (
    Thresholds,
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
