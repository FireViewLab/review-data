"""운영 장애 점검: 판정 규칙과 백업 나이."""

from datetime import UTC, datetime

from review_data.core.service.ops_check import Thresholds, backup_age_seconds, evaluate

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
