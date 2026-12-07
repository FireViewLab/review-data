"""실 DB에서 재분석 재개·큐 상한·결과 유지·실패 복구를 검증한다."""

import asyncio
import contextlib

from sqlalchemy import func, select, update

from review_data.core import v4_client
from review_data.core.analysis_errors import AnalysisError
from review_data.core.db.analysis_repository import AnalysisRepository
from review_data.core.db.models import AnalysisJob, AnalysisRefreshControl, ProductRow, ReviewRow
from review_data.core.service.analysis_refresh import (
    AnalysisRefreshService,
    campaign_status,
    collection_paused,
)
from review_data.core.service.catalog import catalog_page
from review_data.core.service.scheduling import SchedulingService
from review_data.core.settings import Settings
from review_data.worker.analysis_worker import run_once


def config(version="v2", **kwargs):
    return Settings(
        _env_file=None,
        ai_analysis_enabled=True,
        v4_analyze_url="http://v4.invalid/v4/analyze",
        v4_internal_token="secret",
        ai_model_version=version,
        ai_policy_version="p1",
        analysis_refresh_enabled=True,
        analysis_refresh_max_pending=2,
        analysis_refresh_batch_size=1,
        **kwargs,
    )


class Client:
    def __init__(self, version="v2", fail=False):
        self.version, self.fail, self.ids = version, fail, []

    async def analyze(self, **kwargs):
        self.ids.append(kwargs["job_id"])
        if self.fail:
            raise AnalysisError("private-token", retryable=False)
        # 버전마다 다른 지수를 돌려 어느 결과가 보이는지 구분한다(v2 → 80, 그 외 → 50).
        index = 80.0 if self.version == "v2" else 50.0
        level = "SAFE" if self.version == "v2" else "WARN"
        return v4_client.V4Response(
            self.version,
            "p1",
            [
                v4_client.V4Result(r["review_id"], 0.2, 80, index, level)
                for r in kwargs["reviews"]
                if r.get("content")
            ],
        )


async def seed(factory, count=3, version="v1", done=True):
    settings = config(version)
    async with factory() as s:
        for i in range(count):
            s.add(ProductRow(platform="kurly", product_id=str(i), name="상품", url="https://x"))
        s.add(ProductRow(platform="kurly", product_id="empty", name="빈 상품", url="https://x"))
        await s.flush()
        for i in range(count):
            s.add(
                ReviewRow(
                    platform="kurly", product_id=str(i), review_id="r", content="리뷰", rating=5
                )
            )
        await s.flush()
        for i in range(count):
            await AnalysisRepository(s).enqueue("kurly", str(i), settings)
        await s.commit()
    if done:
        for _ in range(count):
            assert await run_once(factory, "initial", settings=settings, client=Client(version))


async def tick(factory, settings, **kwargs):
    async with factory() as s:
        result = await AnalysisRefreshService(s, settings).run_once(**kwargs)
        await s.commit()
        return result


async def test_dashboard_target_shared_by_worker_enqueue_and_reads_after_restart(session_factory):
    factory = session_factory
    await seed(factory, count=1)
    original = config("v1").model_copy(update={"analysis_refresh_enabled": False})
    async with factory() as s:
        s.add(AnalysisRefreshControl(id=1, model_version="v2", policy_version="p1", enabled=True))
        await s.commit()
    first = await tick(factory, original)
    assert first["reserved"] == 1
    client = Client("v2")
    assert await run_once(factory, "new-process", settings=original, client=client)
    assert len(client.ids) == 1
    async with factory() as s:
        body = await AnalysisRepository(s).status("kurly", "0", original)
        assert body["is_current"] and body["model_version"] == "v2"
        assert body["target_model_version"] == "v2"
        items, _ = await catalog_page(s, original, 100)
        assert items[0][1]["is_current"] and items[0][1]["avg_policy_index_v4"] == 80
        s.add(ProductRow(platform="kurly", product_id="new", name="새 상품", url="https://x"))
        await s.flush()
        s.add(ReviewRow(platform="kurly", product_id="new", review_id="r", content="신규 리뷰"))
        await s.flush()
        job_id = await AnalysisRepository(s).enqueue("kurly", "new", original)
        job = await s.get(AnalysisJob, job_id)
        assert job.input_payload["model_version"] == "v2"
        control = await s.get(AnalysisRefreshControl, 1)
        control.enabled = False
        await s.commit()
    assert (await tick(factory, original))["enabled"] is False
    async with factory() as s:
        control = await s.get(AnalysisRefreshControl, 1)
        control.enabled = True
        await s.commit()
    assert (await tick(factory, original))["campaign_id"] == first["campaign_id"]


async def test_bounded_resume_keeps_target_snapshot_and_completes(session_factory):
    factory = session_factory
    await seed(factory)
    settings = config()
    first = await tick(factory, settings)
    # New service instances/processes continue the same persisted campaign.
    second = await tick(factory, settings)
    third = await tick(factory, settings)
    assert first["campaign_id"] == second["campaign_id"] == third["campaign_id"]
    assert [first["reserved"], second["reserved"], third["reserved"]] == [1, 1, 0]
    async with factory() as s:
        report = (await campaign_status(s))[0]
        assert report["total"] == 3 and report["queued"] == 2 and report["waiting"] == 1
        assert await collection_paused(s, settings)
        assert (await SchedulingService(s, settings).run_once()).created == 0
    for _ in range(3):
        assert await run_once(factory, "new", settings=settings, client=Client())
        await tick(factory, settings)
    async with factory() as s:
        report = (await campaign_status(s))[0]
        assert report["done"] == 3 and report["total"] == 3 and report["failed"] == 0
        assert report["status"] == "completed"
        assert not await collection_paused(s, settings)
    assert (await tick(factory, settings))["reserved"] == 0


async def test_concurrent_reservation_respects_queue_capacity(session_factory):
    await seed(session_factory, count=5)
    settings = config()
    results = await asyncio.gather(*(tick(session_factory, settings) for _ in range(5)))
    assert len({r["campaign_id"] for r in results}) == 1
    async with session_factory() as s:
        active = await s.scalar(
            select(func.count())
            .select_from(AnalysisJob)
            .where(AnalysisJob.status.in_(["queued", "running"]))
        )
        assert active == 2
        status = (await campaign_status(s))[0]
        assert status["total"] == 5 and status["queued"] == 2 and status["waiting"] == 3


async def test_matching_model_policy_input_skipped_and_missing_target_guarded(session_factory):
    await seed(session_factory, version="v2")
    settings = config()
    result = await tick(session_factory, settings)
    assert result["status"] == "completed"
    async with session_factory() as s:
        assert (await campaign_status(s))[0]["total"] == 0
    unknown = settings.model_copy(update={"ai_model_version": None})
    assert (await tick(session_factory, unknown))["reason"] == "target_version_required"


async def test_failure_retains_old_results_retry_has_new_id_and_success_switches(session_factory):
    await seed(session_factory, count=1)
    settings = config()
    await tick(session_factory, settings)
    async with session_factory() as s:
        visible = await AnalysisRepository(s).status("kurly", "0", settings)
        assert visible["status"] == "done" and visible["is_current"] is False
        assert visible["model_version"] == "v1" and visible["results"][0]["policy_index_v4"] == 50
        assert visible["refresh_job"]["status"] == "queued"
        catalog, _ = await catalog_page(s, settings, 10)
        assert catalog[0][1]["avg_policy_index_v4"] == 50 and catalog[0][1]["is_current"] is False
    failed = Client(fail=True)
    await run_once(session_factory, "w", settings=settings, client=failed)
    await tick(session_factory, settings)
    async with session_factory() as s:
        report = (await campaign_status(s))[0]
        assert report["status"] == "completed_with_errors" and report["failed"] == 1
        # 실패 목록은 원인 구분만 내보내고 저장된 오류 문구는 내보내지 않는다.
        assert report["failures"] == [
            {
                "platform": "kurly",
                "product_id": "0",
                "job_id": failed.ids[0],
                "attempt_count": 1,
                "max_attempts": 3,
                "completed_at": report["failures"][0]["completed_at"],
                "failure_kind": "validation",
            }
        ]
        await s.execute(update(AnalysisJob).values(last_error="분석 요청 또는 응답 검증 실패"))
        legacy = (await campaign_status(s))[0]["failures"][0]
        assert legacy["failure_kind"] == "legacy_unknown"
        await s.rollback()
        assert (await AnalysisRepository(s).status("kurly", "0", settings))["results"][0][
            "policy_index_v4"
        ] == 50
    await tick(session_factory, settings, retry_failed=True)
    succeeded = Client()
    await run_once(session_factory, "w", settings=settings, client=succeeded)
    assert failed.ids[0] != succeeded.ids[0]
    await tick(session_factory, settings)
    async with session_factory() as s:
        visible = await AnalysisRepository(s).status("kurly", "0", settings)
        assert visible["model_version"] == "v2" and visible["is_current"] is True
        assert visible["results"][0]["policy_index_v4"] == 80 and visible["refresh_job"] is None
        assert (await campaign_status(s))[0]["done"] == 1
        assert (await s.get(AnalysisJob, failed.ids[0])).status == "failed"


async def test_old_queued_versions_are_replaced_without_post(session_factory):
    await seed(session_factory, count=1, done=False)
    settings = config()
    client = Client()
    assert await run_once(session_factory, "w", settings=settings, client=client)
    assert client.ids == []
    async with session_factory() as s:
        jobs = list(await s.scalars(select(AnalysisJob).order_by(AnalysisJob.id)))
        assert jobs[0].status == "stale" and jobs[1].status == "queued"
        assert jobs[1].input_payload["model_version"] == "v2"
    assert await run_once(session_factory, "w", settings=settings, client=client)
    await tick(session_factory, settings)
    async with session_factory() as s:
        assert (await campaign_status(s))[0]["total"] == 0


async def test_new_version_supersedes_campaign_without_erasing_published_result(session_factory):
    await seed(session_factory, count=3)
    first = await tick(session_factory, config())
    second = await tick(session_factory, config("v3"))
    assert first["campaign_id"] != second["campaign_id"]
    async with session_factory() as s:
        reports = await campaign_status(s)
        assert reports[1]["status"] == "superseded"
        visible = await AnalysisRepository(s).status("kurly", "0", config("v3"))
        assert visible["model_version"] == "v1" and visible["results"][0]["policy_index_v4"] == 50


async def test_explicit_start_reactivates_previously_superseded_campaign(session_factory):
    await seed(session_factory, count=3)
    first = await tick(session_factory, config("v2"))
    second = await tick(session_factory, config("v3"))
    resumed = await tick(session_factory, config("v2"), reactivate=True)
    assert resumed["campaign_id"] == first["campaign_id"]
    async with session_factory() as s:
        reports = await campaign_status(s)
        by_id = {r["id"]: r for r in reports}
        assert by_id[first["campaign_id"]]["status"] == "running"
        assert by_id[second["campaign_id"]]["status"] == "superseded"


async def test_same_version_rollback_selects_matching_published_result(session_factory):
    await seed(session_factory, count=1)
    settings = config()
    await tick(session_factory, settings)
    await run_once(session_factory, "w", settings=settings, client=Client())
    await tick(session_factory, settings)
    old = config("v1")
    await tick(session_factory, old)
    async with session_factory() as s:
        visible = await AnalysisRepository(s).status("kurly", "0", old)
        assert visible["model_version"] == "v1" and visible["results"][0]["policy_index_v4"] == 50
        assert visible["is_current"] is True
        assert (await campaign_status(s))[0]["total"] == 0
        catalog, _ = await catalog_page(s, old, 10)
        assert catalog[0][1]["avg_policy_index_v4"] == 50


async def test_retry_reconciles_recent_failure_before_reset(session_factory):
    await seed(session_factory, count=1)
    settings = config()
    await tick(session_factory, settings)
    client = Client(fail=True)
    await run_once(session_factory, "w", settings=settings, client=client)
    # No scheduler reconciliation happened between failure and the operator command.
    await tick(session_factory, settings, retry_failed=True)
    async with session_factory() as s:
        state = (await campaign_status(s))[0]
        assert state["failed"] == 0 and state["queued"] == 1
        newest = await s.scalar(select(AnalysisJob).order_by(AnalysisJob.id.desc()).limit(1))
        assert newest.id != client.ids[0]


async def test_start_retargets_entire_old_queue_with_bounded_new_ids(session_factory):
    await seed(session_factory, count=3)
    async with session_factory() as s:
        old_ids = [
            await AnalysisRepository(s).enqueue("kurly", str(i), config("v1"), force=True)
            for i in range(3)
        ]
        await s.commit()
    result = await tick(session_factory, config(), reactivate=True)
    assert result["outdated_queued"] == result["retargeted_products"] == 3
    assert result["reserved"] == 1
    async with session_factory() as s:
        for job_id in old_ids:
            job = await s.get(AnalysisJob, job_id)
            assert job.status == "stale" and job.input_payload["model_version"] == "v1"
        report = (await campaign_status(s))[0]
        assert report["total"] == 3 and report["queued"] == 1 and report["waiting"] == 2
        visible = await AnalysisRepository(s).status("kurly", "0", config())
        assert visible["results"][0]["policy_index_v4"] == 50
    client = Client()
    await run_once(session_factory, "replacement", settings=config(), client=client)
    assert client.ids[0] not in old_ids


async def test_running_old_request_finishes_before_new_target_reserved(session_factory):
    await seed(session_factory, count=1, done=False)
    async with session_factory() as s:
        claim = await AnalysisRepository(s).claim("old", 600)
        await s.commit()
    result = await tick(session_factory, config())
    assert result["outdated_queued"] == 0 and result["reserved"] == 0
    async with session_factory() as s:
        assert (await s.get(AnalysisJob, claim["id"])).status == "running"
        assert (await campaign_status(s))[0]["running"] == 1
        await AnalysisRepository(s).fail(claim["id"], "old", False)
        await s.commit()
    assert (await tick(session_factory, config()))["reserved"] == 1
    async with session_factory() as s:
        report = (await campaign_status(s))[0]
        assert report["failed"] == 0 and report["queued"] == 1


async def test_current_queued_jobs_attached_without_duplicates(session_factory):
    await seed(session_factory, count=3, version="v2", done=False)
    result = await tick(session_factory, config())
    assert result["outdated_queued"] == 0 and result["reserved"] == 0
    async with session_factory() as s:
        report = (await campaign_status(s))[0]
        assert report["queued"] == 3 and report["waiting"] == 0
        assert await s.scalar(select(func.count()).select_from(AnalysisJob)) == 3


async def test_start_reopens_completed_campaign_for_later_old_queue(session_factory):
    result = await tick(session_factory, config())
    assert result["status"] == "completed"
    await seed(session_factory, count=1, done=False)
    resumed = await tick(session_factory, config(), reactivate=True)
    assert resumed["campaign_id"] == result["campaign_id"]
    assert resumed["retargeted_products"] == 1 and resumed["reserved"] == 1
    assert resumed["status"] == "running"


async def test_eta_uses_recent_target_success_and_suppresses_paused_stalled(session_factory):
    from datetime import UTC, datetime, timedelta

    from review_data.core.db.models import AnalysisCampaign

    await seed(session_factory, count=6)
    settings = config()
    for _ in range(5):
        await tick(session_factory, settings)
        await run_once(session_factory, "new", settings=settings, client=Client())
    await tick(session_factory, settings)
    async with session_factory() as s:
        campaign = await s.scalar(select(AnalysisCampaign))
        campaign.created_at = datetime.now(UTC) - timedelta(minutes=10)
        await s.commit()
        report = (await campaign_status(s))[0]
        assert report["recent_done"] == 5 and report["done"] == 5
        assert report["estimate_state"] == "estimated"
        assert 119 <= report["estimated_remaining_seconds"] <= 122
        assert report["rate_products_per_minute"] == 0.5
        assert (await campaign_status(s, enabled=False))[0]["estimate_state"] == "paused"
        jobs = list(
            await s.scalars(
                select(AnalysisJob).where(
                    AnalysisJob.model_version == "v2", AnalysisJob.status == "done"
                )
            )
        )
        for job in jobs:
            job.completed_at = datetime.now(UTC) - timedelta(minutes=6)
        await s.commit()
        assert (await campaign_status(s))[0]["estimate_state"] == "stalled"
    await run_once(session_factory, "new", settings=settings, client=Client())
    await tick(session_factory, settings)
    async with session_factory() as s:
        report = (await campaign_status(s))[0]
        assert report["estimate_state"] == "finished" and report["estimated_remaining_seconds"] == 0


async def test_two_workers_claim_distinct_jobs_concurrently(session_factory):
    await seed(session_factory, count=2, version="v2", done=False)
    arrived = asyncio.Event()

    class ConcurrentClient(Client):
        async def analyze(self, **kwargs):
            self.ids.append(kwargs["job_id"])
            if len(self.ids) == 2:
                arrived.set()
            await asyncio.wait_for(arrived.wait(), timeout=5)
            return await super().analyze(**kwargs)

    client = ConcurrentClient()
    assert all(
        await asyncio.gather(
            *(
                run_once(session_factory, f"parallel-{i}", settings=config(), client=client)
                for i in range(2)
            )
        )
    )
    assert len(set(client.ids)) == 2
    async with session_factory() as s:
        assert (
            await s.scalar(
                select(func.count()).select_from(AnalysisJob).where(AnalysisJob.status == "done")
            )
            == 2
        )


async def test_retry_is_reserved_and_processed_ahead_of_full_normal_queue(session_factory):
    await seed(session_factory, count=1)
    settings = config()
    await tick(session_factory, settings)
    await run_once(session_factory, "w", settings=settings, client=Client(fail=True))
    await tick(session_factory, settings)
    async with session_factory() as s:
        assert (await campaign_status(s))[0]["status"] == "completed_with_errors"
        # 캠페인과 무관한 일반 분석 작업이 예약 기준(2건)보다 많이 쌓여 있다.
        for i in range(3):
            s.add(ProductRow(platform="kurly", product_id=f"n{i}", name="상품", url="https://x"))
        await s.flush()
        for i in range(3):
            s.add(ReviewRow(platform="kurly", product_id=f"n{i}", review_id="r", content="리뷰"))
        await s.flush()
        normal = [await AnalysisRepository(s).enqueue("kurly", f"n{i}", settings) for i in range(3)]
        await s.commit()

    assert (await tick(session_factory, settings, retry_failed=True))["reserved"] == 1
    client = Client()
    assert await run_once(session_factory, "w", settings=settings, client=client)
    assert client.ids[0] > max(normal)
    await tick(session_factory, settings)
    async with session_factory() as s:
        # 재시도분이 끝나면 캠페인이 닫혀 수집이 재개되고, 일반 작업은 그 뒤에 처리된다.
        assert (await campaign_status(s))[0]["status"] == "completed"
        assert not await collection_paused(s, settings)
    assert await run_once(session_factory, "w", settings=settings, client=client)
    assert client.ids[1] == min(normal)


async def test_first_analysis_is_claimed_before_older_reanalysis(session_factory):
    await seed(session_factory, count=1, version="v2")
    settings = config().model_copy(
        update={"analysis_refresh_enabled": False, "analysis_reanalysis_share": 0}
    )
    async with session_factory() as s:
        # 결과가 있는 상품 0의 재분석이 먼저 쌓이고, 새 상품 n의 첫 분석이 뒤에 들어온다.
        reanalysis = await AnalysisRepository(s).enqueue("kurly", "0", settings, force=True)
        s.add(ProductRow(platform="kurly", product_id="n", name="새 상품", url="https://x"))
        await s.flush()
        s.add(ReviewRow(platform="kurly", product_id="n", review_id="r", content="리뷰"))
        await s.flush()
        first = await AnalysisRepository(s).enqueue("kurly", "n", settings)
        await s.commit()
    assert reanalysis < first
    client = Client()
    assert await run_once(session_factory, "w", settings=settings, client=client)
    assert client.ids == [first]


async def test_reanalysis_share_keeps_old_reanalysis_moving(session_factory):
    await seed(session_factory, count=1, version="v2")
    settings = config().model_copy(
        update={"analysis_refresh_enabled": False, "analysis_reanalysis_share": 1}
    )
    async with session_factory() as s:
        reanalysis = await AnalysisRepository(s).enqueue("kurly", "0", settings, force=True)
        s.add(ProductRow(platform="kurly", product_id="n", name="새 상품", url="https://x"))
        await s.flush()
        s.add(ReviewRow(platform="kurly", product_id="n", review_id="r", content="리뷰"))
        await s.flush()
        await AnalysisRepository(s).enqueue("kurly", "n", settings)
        await s.commit()
    # 재분석 몫에 해당하는 회차에는 첫 분석이 있어도 재분석을 먼저 꺼낸다.
    client = Client()
    assert await run_once(session_factory, "w", settings=settings, client=client)
    assert client.ids == [reanalysis]


async def test_backfill_extra_worker_leaves_normal_jobs_untouched(session_factory):
    await seed(session_factory, count=2, version="v2", done=False)
    client = Client()
    assert not await run_once(
        session_factory, "extra", settings=config(), client=client, backfill_only=True
    )
    assert client.ids == []
    await tick(session_factory, config())
    assert await run_once(
        session_factory, "extra", settings=config(), client=client, backfill_only=True
    )
    assert await run_once(session_factory, "normal", settings=config(), client=client)
    await tick(session_factory, config())
    async with session_factory() as s:
        assert (await campaign_status(s))[0]["status"] == "completed"
        job_id = await AnalysisRepository(s).enqueue("kurly", "0", config(), force=True)
        await s.commit()
    assert not await run_once(
        session_factory, "extra", settings=config(), client=client, backfill_only=True
    )
    assert await run_once(session_factory, "normal", settings=config(), client=client)
    assert client.ids[-1] == job_id


async def test_obsolete_queue_retired_without_repeating_current_success(session_factory):
    await seed(session_factory, count=1, version="v2")
    async with session_factory() as s:
        old_id = await AnalysisRepository(s).enqueue("kurly", "0", config("v1"), force=True)
        await s.commit()
    result = await tick(session_factory, config(), reactivate=True)
    assert result["outdated_queued"] == 1 and result["retargeted_products"] == 0
    assert result["reserved"] == 0 and result["status"] == "completed"
    async with session_factory() as s:
        assert (await s.get(AnalysisJob, old_id)).status == "stale"
        assert (await campaign_status(s))[0]["total"] == 0


async def test_worker_refresh_skips_when_scheduler_holds_lock(session_factory):
    from review_data.core.service.scheduling import _SCHEDULER_LOCK_KEY

    await seed(session_factory)
    async with session_factory() as holder:
        # 스케줄러가 대상 생성 중이라 예약 잠금을 쥐고 있는 상태
        await holder.execute(select(func.pg_advisory_xact_lock(_SCHEDULER_LOCK_KEY)))
        async with session_factory() as s:
            result = await asyncio.wait_for(
                AnalysisRefreshService(s, config()).run_once(wait_for_lock=False), timeout=5
            )
        assert result == {"enabled": True, "reserved": 0, "reason": "locked"}
        await holder.rollback()
    # 잠금이 풀리면 같은 호출이 예약한다.
    async with session_factory() as s:
        result = await AnalysisRefreshService(s, config()).run_once(wait_for_lock=False)
        await s.commit()
    assert result["reserved"] == 1


async def test_worker_keeps_claiming_while_refresh_lock_is_held(session_factory, monkeypatch):
    from review_data.core.service.scheduling import _SCHEDULER_LOCK_KEY
    from review_data.worker import analysis_worker

    await seed(session_factory, count=1, done=False)
    monkeypatch.setattr(analysis_worker, "_analysis_client", lambda settings, payload: Client("v1"))
    settings = config("v1", analysis_concurrency=1)
    async with session_factory() as holder:
        await holder.execute(select(func.pg_advisory_xact_lock(_SCHEDULER_LOCK_KEY)))
        worker = asyncio.create_task(
            analysis_worker.run_forever(session_factory, "w", poll_interval=0.05, settings=settings)
        )
        try:
            # 예약 잠금이 풀리지 않아도 슬롯 하나뿐인 워커가 대기 작업을 처리한다.
            for _ in range(100):
                async with session_factory() as s:
                    status = await s.scalar(select(AnalysisJob.status))
                if status == "done":
                    break
                await asyncio.sleep(0.05)
            assert status == "done"
        finally:
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker
            await holder.rollback()
