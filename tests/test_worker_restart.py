"""분석 워커가 처리 중에 죽었다가 다시 뜰 때: 소유권 회수, 결과 1회 저장, 기존 결과 유지."""

import asyncio
import contextlib

from sqlalchemy import func, select

from review_data.core.db.analysis_repository import AnalysisRepository
from review_data.core.db.models import AnalysisJob, ReviewAnalysisRow, ReviewRow
from review_data.worker.analysis_worker import run_once
from tests.test_analysis_pipeline import Client, config, results, seed


async def test_crashed_worker_job_is_recovered_and_previous_result_stays_visible(session_factory):
    settings = config()
    first = await seed(session_factory, settings)
    assert await run_once(session_factory, "w0", settings=settings, client=Client())
    async with session_factory() as s:
        # 리뷰가 바뀌어 같은 상품의 재분석 작업이 생긴다.
        s.add(ReviewRow(platform="kurly", product_id="p", review_id="r9", content="새 리뷰"))
        await s.flush()
        second = await AnalysisRepository(s).enqueue("kurly", "p", settings)
        await s.commit()
    assert second != first

    started = asyncio.Event()

    async def hang(kwargs):
        started.set()
        await asyncio.sleep(3600)

    crashed = asyncio.create_task(
        run_once(session_factory, "w1", settings=settings, lease_seconds=0.3, client=Client(hang))
    )
    await asyncio.wait_for(started.wait(), 5)
    crashed.cancel()  # 프로세스가 죽은 것처럼 요청과 lease 연장을 함께 끊는다.
    with contextlib.suppress(asyncio.CancelledError):
        await crashed

    async with session_factory() as s:
        job = await s.get(AnalysisJob, second)
        assert job.status == "running" and job.locked_by == "w1"
        # 재분석이 끝나기 전에는 이전 완료 결과가 계속 보인다.
        status = await AnalysisRepository(s).status("kurly", "p", settings)
        assert status["job"]["id"] == first and len(status["results"]) == 2

    await asyncio.sleep(0.4)  # lease 만료
    assert await run_once(session_factory, "w2", settings=settings, client=Client())
    async with session_factory() as s:
        job = await s.get(AnalysisJob, second)
        assert job.status == "done" and job.attempt_count == 2
        rows = await s.scalar(
            select(func.count())
            .select_from(ReviewAnalysisRow)
            .where(ReviewAnalysisRow.analysis_job_id == second)
        )
        assert rows == 3  # 결과는 한 번만 저장된다.
        status = await AnalysisRepository(s).status("kurly", "p", settings)
        assert status["job"]["id"] == second and status["is_current"]
    # 죽었던 워커가 늦게 같은 결과를 내도 저장하지 않는다.
    async with session_factory() as s:
        late = {"id": second, "platform": "kurly", "product_id": "p"}
        response = results((await s.get(AnalysisJob, second)).input_payload["reviews"])
        assert not await AnalysisRepository(s).complete(late, "w1", response, settings)
