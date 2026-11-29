"""운영 장애 점검. 문제를 판정만 하고 알림은 호출한 쪽(cron, 웹훅)이 보낸다.

판정 규칙은 순수 함수(evaluate)로 두고, DB·HTTP·파일에서 값을 모으는 일(collect)과 나눈다.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass(frozen=True)
class Thresholds:
    oldest_queued_minutes: int = 120
    stall_minutes: int = 30
    timeouts: int = 10
    backup_hours: int = 26


DEFAULT_THRESHOLDS = Thresholds()


def evaluate(facts: dict, limits: Thresholds = DEFAULT_THRESHOLDS) -> list[dict]:
    """facts에서 경고 목록을 만든다. 경고마다 kind, message, value를 둔다."""
    alerts = []

    def add(kind, message, value):
        alerts.append({"kind": kind, "message": message, "value": value})

    if facts.get("analysis_paused"):
        # 운영자가 멈춘 동안 대기열이 쌓이는 것은 장애가 아니다.
        add("analysis_paused", "분석 요청이 운영자 지시로 멈춰 있습니다.", None)
    else:
        oldest = facts.get("oldest_queued_seconds")
        if oldest is not None and oldest > limits.oldest_queued_minutes * 60:
            add("queue_oldest", f"{oldest // 60}분 넘게 기다린 분석 작업이 있습니다.", oldest)
        since_done = facts.get("seconds_since_last_done")
        if facts.get("backlog_jobs", 0) > 0 and (
            since_done is None or since_done > limits.stall_minutes * 60
        ):
            add("completion_stalled", "남은 분석 작업이 있는데 최근 완료가 없습니다.", since_done)
    timeouts = facts.get("recent_timeouts", 0)
    if timeouts >= limits.timeouts:
        add("timeouts", f"최근 AI 응답 시간 초과가 {timeouts}건입니다.", timeouts)
    if facts.get("v4_service") not in (None, "ok", "disabled"):
        add("v4_service", "v4 분석 서비스가 응답하지 않습니다.", facts["v4_service"])
    if "backup_age_seconds" in facts:
        age = facts["backup_age_seconds"]
        if age is None or age > limits.backup_hours * 3600:
            add("backup_age", "최근 백업이 없거나 오래됐습니다.", age)
    return alerts


_BACKUP_NAME = re.compile(r"^review_data-(\d{8}T\d{6}Z)\.dump$")


def backup_age_seconds(directory: Path, now: datetime | None = None) -> int | None:
    """백업 폴더에서 가장 최근 백업 파일 이름의 UTC 시각으로 나이를 잰다. 없으면 None."""
    now = now or datetime.now(UTC)
    stamps = [
        datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        for p in (directory.iterdir() if directory.is_dir() else [])
        if (m := _BACKUP_NAME.match(p.name))
    ]
    return round((now - max(stamps)).total_seconds()) if stamps else None
