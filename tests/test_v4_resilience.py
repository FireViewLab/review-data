"""v4 분석 경계: 시간 초과, 소유권 상실, 중복 저장, 연속 장애, 시도 소진."""

import asyncio

from sqlalchemy import func, select, update

from review_data.core import v4_client
from review_data.core.db.analysis_repository import FAILURE_REASONS, AnalysisRepository
from review_data.core.db.models import AnalysisJob, ReviewAnalysisRow
from review_data.worker.analysis_worker import OutageGuard, run_once
from tests.test_analysis_pipeline import seed
from tests.v4_helpers import v4_response as _v4
from tests.v4_helpers import v4_settings


async def _job(factory):
    async with factory() as s:
        return await s.scalar(select(AnalysisJob))


async def _rows(factory):
    async with factory() as s:
        return await s.scalar(select(func.count()).select_from(ReviewAnalysisRow))


async def test_slow_response_requeues_without_saving(session_factory, monkeypatch):
    settings = v4_settings(ai_timeout_seconds=0.2)
    await seed(session_factory, settings)

    async def slow(url, token, platform, product_id, reviews, **kwargs):
        await asyncio.sleep(5)
        return _v4(reviews)

    monkeypatch.setattr(v4_client, "analyze", slow)
    assert await run_once(session_factory, "w", settings=settings)
    job = await _job(session_factory)
    assert job.status == "queued" and job.last_error == FAILURE_REASONS["timeout"]
    assert job.attempt_count == 1 and job.available_at > job.updated_at
    assert await _rows(session_factory) == 0


async def test_late_response_after_takeover_is_not_saved(session_factory, monkeypatch):
    settings = v4_settings()
    await seed(session_factory, settings)

    async def taken_over(url, token, platform, product_id, reviews, **kwargs):
        # 응답이 오기 전에 lease가 끝나 다른 워커가 같은 작업을 가져갔다.
        async with session_factory() as s:
            await s.execute(update(AnalysisJob).values(locked_by="other-worker"))
            await s.commit()
        return _v4(reviews)

    monkeypatch.setattr(v4_client, "analyze", taken_over)
    assert await run_once(session_factory, "w", settings=settings)
    job = await _job(session_factory)
    assert job.status == "running" and job.locked_by == "other-worker"
    assert await _rows(session_factory) == 0


async def test_result_is_saved_once_for_the_same_claim(session_factory, monkeypatch):
    settings = v4_settings()
    await seed(session_factory, settings)
    async with session_factory() as s:
        claim = await AnalysisRepository(s).claim("w", 60)
        await s.commit()
    response = _v4(claim["input_payload"]["reviews"])
    async with session_factory() as s:
        assert await AnalysisRepository(s).complete(claim, "w", response, settings)
        await s.commit()
    # 같은 응답이 다시 와도(재전송, 늦은 중복) 이미 끝난 작업에는 저장하지 않는다.
    async with session_factory() as s:
        assert not await AnalysisRepository(s).complete(claim, "w", response, settings)
        await s.commit()
    assert await _rows(session_factory) == len(response.results)


async def test_consecutive_outages_pause_then_recover(session_factory, monkeypatch):
    settings = v4_settings(ai_outage_failure_threshold=2, ai_outage_pause_seconds=60)
    await seed(session_factory, settings)
    clock = [0.0]
    guard = OutageGuard(settings, clock=lambda: clock[0])

    async def down(*args, **kwargs):
        raise v4_client.V4Error("down", kind="transport", retryable=True)

    monkeypatch.setattr(v4_client, "analyze", down)
    for _ in range(2):
        async with session_factory() as s:
            await s.execute(update(AnalysisJob).values(available_at=func.now()))
            await s.commit()
        assert await run_once(session_factory, "w", settings=settings, guard=guard)
    assert guard.tripped and guard.wait_seconds() == 60

    async def back(url, token, platform, product_id, reviews, **kwargs):
        return _v4(reviews)

    monkeypatch.setattr(v4_client, "analyze", back)
    clock[0] = 61
    async with session_factory() as s:
        await s.execute(update(AnalysisJob).values(available_at=func.now()))
        await s.commit()
    assert guard.wait_seconds() == 0
    assert await run_once(session_factory, "w", settings=settings, guard=guard)
    assert not guard.tripped and (await _job(session_factory)).status == "done"


async def test_exhausted_attempts_end_as_failed(session_factory, monkeypatch):
    settings = v4_settings()
    await seed(session_factory, settings)
    async with session_factory() as s:
        await s.execute(update(AnalysisJob).values(max_attempts=2))
        await s.commit()

    async def down(*args, **kwargs):
        raise v4_client.V4Error("down", kind="http", retryable=True)

    monkeypatch.setattr(v4_client, "analyze", down)
    for _ in range(2):
        async with session_factory() as s:
            await s.execute(update(AnalysisJob).values(available_at=func.now()))
            await s.commit()
        assert await run_once(session_factory, "w", settings=settings)
    job = await _job(session_factory)
    assert job.status == "failed" and job.attempt_count == 2
    assert job.last_error == FAILURE_REASONS["http"]
