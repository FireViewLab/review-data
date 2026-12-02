"""수집이 도중에 멈췄으면 안 보인 기존 리뷰를 '빠짐'으로 표시하지 않는다."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from review_data.core.db.models import CollectionJob, ProductRow, ReviewRow
from review_data.core.db.repository import ReviewRepository
from review_data.core.models import Product, Review
from review_data.core.settings import Settings
from review_data.worker.collection_worker import (
    _Claim,
    _Collected,
    _persist,
    _received_all_reviews,
)

PRODUCT = Product(platform="test", product_id="p", name="상품", url="https://x")


def _reviews(*ids: str) -> list[Review]:
    return [Review(platform="test", product_id="p", review_id=i, content=f"본문 {i}") for i in ids]


@pytest.mark.parametrize(
    "collected,expected",
    [
        # 수집기가 알리지 않으면 상한보다 적게 왔을 때만 전부 받은 것으로 본다.
        (_Collected(product=PRODUCT, reviews=_reviews("a"), review_limit=10), True),
        (_Collected(product=PRODUCT, reviews=_reviews("a", "b"), review_limit=2), False),
        # 수집기가 알린 값이 상한 기준보다 앞선다.
        (
            _Collected(
                product=PRODUCT, reviews=_reviews("a"), review_limit=10, reviews_complete=False
            ),
            False,
        ),
        (
            _Collected(
                product=PRODUCT, reviews=_reviews("a"), review_limit=10, reviews_complete=True
            ),
            True,
        ),
        # 상품 정보나 리뷰를 못 받았으면 판단하지 않는다.
        (_Collected(reviews=_reviews("a"), review_limit=10, reviews_complete=True), False),
        (_Collected(product=PRODUCT, review_limit=10, reviews_complete=True), False),
    ],
)
def test_received_all_reviews(collected, expected):
    assert _received_all_reviews(collected) is expected


async def _job(session_factory) -> int:
    async with session_factory() as s:
        s.add(ProductRow(platform="test", product_id="p", name="상품", url="https://x"))
        await s.flush()
        await ReviewRepository(s).upsert_many("test", "p", _reviews("a", "b", "c"))
        job = CollectionJob(
            platform="test",
            product_id="p",
            idempotency_key="complete-test",
            status="running",
            locked_by="w",
            lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
        )
        s.add(job)
        await s.commit()
        return job.id


async def _missing(session_factory) -> set[str]:
    async with session_factory() as s:
        rows = await s.execute(select(ReviewRow.review_id, ReviewRow.missing_since))
        return {rid for rid, since in rows if since is not None}


@pytest.mark.parametrize("complete,expected", [(False, set()), (True, {"c"}), (None, {"c"})])
async def test_persist_marks_missing_only_for_complete_collection(
    session_factory, complete, expected
):
    job_id = await _job(session_factory)
    outcome = await _persist(
        session_factory,
        _Claim(job_id, "test", "p", "w"),
        _Collected(
            product=PRODUCT,
            reviews=_reviews("a", "b"),
            review_limit=10,
            reviews_complete=complete,
        ),
        settings=Settings(_env_file=None),
    )
    assert outcome[1] == "succeeded"
    assert await _missing(session_factory) == expected
