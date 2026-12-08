"""실패 유형, 연속 실패 대기 및 성공 후 해제의 DB 통합 검증."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from review_data.core.collection_failure import failure_kind, retry_delay
from review_data.core.db.models import CollectionJob, ProductRow
from review_data.core.db.repository import CollectionJobRepository
from review_data.core.exceptions import (
    AccessBlockedError,
    MissingCredentialError,
    ParseError,
    ProductNotFoundError,
)
from review_data.core.service.operations import operational_status


def _status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://example.invalid/review")
    return httpx.HTTPStatusError(
        "x", request=request, response=httpx.Response(status, request=request)
    )


@pytest.mark.parametrize(
    "error,kind",
    [
        (AccessBlockedError("접근 불가"), "blocked"),
        (MissingCredentialError("키 미설정"), "credentials"),
        (ParseError("리뷰 구조 변경"), "parse"),
        (ProductNotFoundError("유효하지 않은 상품"), "not_found"),
        (TimeoutError(), "timeout"),
        ("product: HTTP 404", "not_found"),
        ("review 저장 실패", "storage"),
        # 이전 이력에 남은 httpx 오류 문구도 차단으로 읽는다.
        ("unexpected: HTTPStatusError: Client error '403 Forbidden' for url 'x'", "blocked"),
        ("unexpected: HTTPStatusError: Client error '429 Too Many Requests'", "blocked"),
        (_status_error(403), "blocked"),
        (_status_error(429), "blocked"),
        (_status_error(404), "not_found"),
        (_status_error(503), "network"),
        (_status_error(400), "unknown"),
    ],
)
def test_classification(error, kind):
    assert failure_kind(error) == kind


def test_backoff_is_bounded_and_zero_disables():
    assert retry_delay("blocked", 1) == 21600
    assert retry_delay("blocked", 2) == 43200
    assert retry_delay("blocked", 100) == 86400
    assert retry_delay("timeout", 1) == 600
    assert retry_delay("blocked", 1, 0) == 0


async def test_scheduler_cooldown_growth_and_success_reset(session):
    now = datetime.now(UTC)
    session.add(
        ProductRow(
            platform="naver",
            product_id="p",
            name="상품",
            url="https://x",
            last_collected_at=now - timedelta(days=3),
        )
    )
    await session.flush()
    repo = CollectionJobRepository(session)

    async def finish(status, kind=None):
        job, _ = await repo.create_or_get_active("naver", "p")
        await session.flush()
        job.status = "running"
        job.locked_by = "worker"
        job.lease_expires_at = now + timedelta(hours=1)
        await session.flush()
        assert await repo.mark_completed(
            job.id,
            worker_id="worker",
            product_status=status,
            review_status=status,
            failure_kind=kind,
        )
        await session.refresh(job)
        return job

    first = await finish("failed", "blocked")
    assert 21500 < (first.retry_after - now).total_seconds() < 21700
    candidates = dict(
        product_cutoff=now, review_cutoff=now, failure_cutoff=now - timedelta(hours=6), limit=10
    )
    assert await repo.list_refresh_candidates(**candidates) == []
    second = await finish("failed", "blocked")
    assert 43100 < (second.retry_after - now).total_seconds() < 43300
    result = await operational_status(session)
    assert result["collection_failure_causes"] == [
        {
            "platform": "naver",
            "failure_kind": "blocked",
            "count": 1,
            "cooling_down": 1,
            "next_retry_at": second.retry_after,
        }
    ]
    success = await finish("succeeded")
    assert success.retry_after is None
    assert success.failure_kind is None
    assert await repo.list_refresh_candidates(**candidates) == [("naver", "p")]
    third = await finish("failed", "blocked")
    assert 21500 < (third.retry_after - now).total_seconds() < 21700


async def test_lost_owner_cannot_replace_failure_or_retry_time(session):
    now = datetime.now(UTC)
    job = CollectionJob(
        platform="naver",
        product_id="p",
        idempotency_key="p",
        status="running",
        locked_by="new-worker",
        lease_expires_at=now + timedelta(hours=1),
    )
    session.add(job)
    await session.flush()
    assert not await CollectionJobRepository(session).mark_completed(
        job.id,
        worker_id="old-worker",
        product_status="failed",
        review_status="failed",
        failure_kind="blocked",
    )
    await session.refresh(job)
    assert job.status == "running"
    assert job.failure_kind is None
    assert job.retry_after is None


async def test_blocked_product_stops_followup_review_request(monkeypatch):
    from unittest.mock import AsyncMock

    from review_data.core.base import BaseCollector
    from review_data.core.settings import Settings
    from review_data.worker.collection_worker import _Claim, _collect

    review_request = AsyncMock()

    class BlockedCollector(BaseCollector):
        platform = "blocked"

        async def search_products(self, keyword, limit=20):
            return []

        async def get_product(self, product_id):
            raise AccessBlockedError("정상 접근 거부")

        get_reviews = review_request

    result = await _collect(
        BlockedCollector, _Claim(1, "blocked", "p", "w"), Settings(_env_file=None)
    )
    assert result.failure_kinds == ["blocked"]
    assert result.reviews is None
    review_request.assert_not_awaited()


def _http_collector(product_error=None, review_error=None):
    """상품·리뷰 단계에서 httpx 오류를 그대로 올리는 수집기(무신사·올리브영과 같은 방식)."""
    from unittest.mock import AsyncMock

    from review_data.core.base import BaseCollector
    from review_data.core.models import Product

    review_request = AsyncMock(side_effect=review_error, return_value=[])

    class HttpCollector(BaseCollector):
        platform = "http"

        async def search_products(self, keyword, limit=20):
            return []

        async def get_product(self, product_id):
            if product_error is not None:
                raise product_error
            return Product(
                platform=self.platform, product_id=product_id, name="상품", url="https://x"
            )

        get_reviews = review_request

    return HttpCollector, review_request


def _page_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://shop.example.invalid/products/p?goodsNo=p&page=0")
    response = httpx.Response(status, request=request)
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        return exc
    raise AssertionError("상태 오류가 나야 한다")


async def test_http_403_on_product_is_blocked_stage_failure(caplog):
    from review_data.core.settings import Settings
    from review_data.worker.collection_worker import _Claim, _collect

    collector, review_request = _http_collector(product_error=_page_error(403))
    with caplog.at_level("WARNING"):
        result = await _collect(collector, _Claim(1, "http", "p", "w"), Settings(_env_file=None))

    assert result.failure_kinds == ["blocked"]
    # 안내 링크·조회 조건 없이 코드와 경로만 남는다.
    assert result.errors == ["product: HTTP 403 shop.example.invalid/products/p"]
    assert result.reviews is None
    review_request.assert_not_awaited()
    # 예상한 실패라 스택을 남기는 ERROR 로그가 없다.
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


async def test_http_5xx_on_product_still_collects_reviews():
    from review_data.core.settings import Settings
    from review_data.worker.collection_worker import _Claim, _collect

    collector, review_request = _http_collector(product_error=_page_error(503))
    result = await _collect(collector, _Claim(1, "http", "p", "w"), Settings(_env_file=None))

    assert result.failure_kinds == ["network"]
    assert result.errors == ["product: HTTP 503 shop.example.invalid/products/p"]
    assert result.product is None
    assert result.reviews == []
    review_request.assert_awaited_once()


async def test_http_transport_error_on_reviews_keeps_product():
    from review_data.core.settings import Settings
    from review_data.worker.collection_worker import _Claim, _collect

    collector, _ = _http_collector(review_error=httpx.ReadError(""))
    result = await _collect(collector, _Claim(1, "http", "p", "w"), Settings(_env_file=None))

    assert result.product is not None
    assert result.reviews is None
    assert result.failure_kinds == ["network"]
    assert result.errors == ["review: ReadError"]


async def test_zero_reviews_remains_success_without_cooldown(session_factory, monkeypatch):
    from review_data.core.base import BaseCollector
    from review_data.core.models import Product
    from review_data.worker import collection_worker

    class EmptyCollector(BaseCollector):
        platform = "empty"

        async def search_products(self, keyword, limit=20):
            return []

        async def get_product(self, product_id):
            return Product(
                platform=self.platform, product_id=product_id, name="상품", url="https://x"
            )

        async def get_reviews(self, product_id, limit=50):
            return []

    monkeypatch.setattr(collection_worker, "discover", lambda: ({"empty": EmptyCollector}, []))
    async with session_factory() as s:
        job, _ = await CollectionJobRepository(s).create_or_get_active("empty", "p")
        job_id = job.id
        await s.commit()
    assert await collection_worker.run_once(session_factory, "worker")
    async with session_factory() as s:
        job = await s.get(CollectionJob, job_id)
        assert job.status == "succeeded"
        assert job.failure_kind is None
        assert job.retry_after is None
        product = await s.get(ProductRow, ("empty", "p"))
        assert product.reviews_last_collected_at is not None
