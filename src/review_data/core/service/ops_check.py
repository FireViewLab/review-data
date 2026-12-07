"""운영 장애 점검. 문제를 판정만 하고 알림은 호출한 쪽(cron, 웹훅)이 보낸다.

판정 규칙은 순수 함수(evaluate)로 두고, DB·HTTP·파일에서 값을 모으는 일(collect)과 나눈다.
"""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import text

from review_data.core.db.analysis_repository import FAILURE_REASONS
from review_data.core.db.pipeline_control import analysis_stopped
from review_data.core.service.analysis_backlog import backlog_status
from review_data.core.service.v4_status import service_health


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
_STAMP_FORMAT = "%Y%m%dT%H%M%SZ"


def backup_age_seconds(directory: Path, now: datetime | None = None) -> int | None:
    """백업 폴더에서 가장 최근 백업 파일 이름의 UTC 시각으로 나이를 잰다. 없으면 None."""
    now = now or datetime.now(UTC)
    stamps = [
        datetime.strptime(m.group(1), _STAMP_FORMAT).replace(tzinfo=UTC)
        for p in (directory.iterdir() if directory.is_dir() else [])
        if (m := _BACKUP_NAME.match(p.name))
    ]
    return round((now - max(stamps)).total_seconds()) if stamps else None


def backup_age_from_log(lines, now: datetime | None = None) -> int | None:
    """db-backup.sh 결과 로그의 마지막 성공 줄에서 백업 파일 이름의 UTC 시각으로 나이를 잰다.

    스트림 방식은 서버에 파일이 남지 않아 폴더로는 잴 수 없다. 실패 줄이나 오류 출력이 섞여도
    `status=ok`이고 이름이 백업 형식인 줄만 본다. 성공 줄이 없으면 None.
    """
    now = now or datetime.now(UTC)
    for line in reversed(list(lines)):
        fields = dict(part.split("=", 1) for part in line.split() if "=" in part)
        if fields.get("status") != "ok":
            continue
        if m := _BACKUP_NAME.match(fields.get("name", "")):
            stamp = datetime.strptime(m.group(1), _STAMP_FORMAT).replace(tzinfo=UTC)
            return round((now - stamp).total_seconds())
    return None


TIMEOUT_WINDOW_MINUTES = 30
# 운영자가 멈춘 상태는 알려 주기만 하고 장애로 세지 않는다.
INFO_KINDS = frozenset({"analysis_paused"})


async def collect(
    session,
    settings,
    *,
    backup_dir: Path | None = None,
    backup_log: list[str] | None = None,
    now: datetime | None = None,
    client=None,
) -> dict:
    """DB·v4 서비스·백업 폴더나 백업 로그에서 판정에 쓸 값을 모은다. input_payload는 읽지 않는다."""
    now = now or datetime.now(UTC)
    backlog = await backlog_status(session, now=now)
    row = (
        (
            await session.execute(
                text(
                    """
            SELECT max(completed_at) FILTER (WHERE status = 'done') AS last_done_at,
                   count(*) FILTER (WHERE last_error = :timeout AND updated_at >= :since)
                     AS recent_timeouts
            FROM analysis_jobs
            WHERE completed_at >= :day OR updated_at >= :since
            """
                ),
                {
                    "timeout": FAILURE_REASONS["timeout"],
                    "since": now - timedelta(minutes=TIMEOUT_WINDOW_MINUTES),
                    "day": now - timedelta(days=1),
                },
            )
        )
        .mappings()
        .one()
    )
    last_done = row["last_done_at"]
    facts = {
        "analysis_paused": await analysis_stopped(session),
        "backlog_jobs": backlog["backlog_jobs"],
        "oldest_queued_seconds": backlog["oldest_queued_seconds"],
        "seconds_since_last_done": round((now - last_done).total_seconds()) if last_done else None,
        "recent_timeouts": int(row["recent_timeouts"]),
        "v4_service": (await service_health(settings, client))["state"],
    }
    if backup_dir is not None:
        facts["backup_age_seconds"] = backup_age_seconds(backup_dir, now)
    elif backup_log is not None:
        facts["backup_age_seconds"] = backup_age_from_log(backup_log, now)
    return facts


def report(facts: dict, limits: Thresholds = DEFAULT_THRESHOLDS) -> dict:
    alerts = evaluate(facts, limits)
    return {
        "ok": all(a["kind"] in INFO_KINDS for a in alerts),
        "alerts": alerts,
        "facts": facts,
    }


# 서버 cron은 10분마다 돈다. 두 번 넘게 빠지면 점검이 멈춘 것으로 본다.
RESULT_STALE_SECONDS = 30 * 60


def last_result(path: Path, now: datetime | None = None) -> dict:
    """cron이 남긴 마지막 점검 결과를 화면용으로 줄인다. 경고의 kind와 message만 싣는다.

    state: missing(파일 없음), unreadable(결과 줄 없음), stale(오래됨), alerts, ok.
    파일 시각을 점검 시각으로 쓴다. 출력 앞뒤에 다른 줄이 섞여도 마지막 결과 줄만 읽는다.
    """
    now = now or datetime.now(UTC)
    try:
        checked = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return {"state": "missing", "checked_at": None, "alerts": []}
    except OSError:
        return {"state": "unreadable", "checked_at": None, "alerts": []}
    result = None
    for line in reversed(lines):
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict) and isinstance(parsed.get("alerts"), list):
            result = parsed
            break
    if result is None:
        return {"state": "unreadable", "checked_at": checked.isoformat(), "alerts": []}
    alerts = [
        {"kind": str(a.get("kind")), "message": str(a.get("message"))}
        for a in result["alerts"]
        if isinstance(a, dict) and a.get("kind") not in INFO_KINDS
    ]
    if (now - checked).total_seconds() > RESULT_STALE_SECONDS:
        state = "stale"
    else:
        state = "alerts" if alerts else "ok"
    return {"state": state, "checked_at": checked.isoformat(), "alerts": alerts}
