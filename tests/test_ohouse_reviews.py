"""오늘의집 리뷰 수집의 완료·도중 멈춤 판정 (브라우저 없이 페이지 응답만 흉내 낸다)."""

from contextlib import asynccontextmanager

import pytest

from review_data.collectors.ohouse.collector import OhouseCollector


def _reviews(start: int, size: int) -> list[dict]:
    return [{"id": start + i, "review": {"comment": "튼튼하고 좋아요"}} for i in range(size)]


async def _collect(first: dict, pages: list[list[dict]], limit: int = 50) -> OhouseCollector:
    collector = OhouseCollector()
    later = iter(pages)

    @asynccontextmanager
    async def fake_page():
        yield object()

    async def noop(*args, **kwargs):
        return None

    async def first_page(page):
        return {"review": first}

    async def next_page(page, product_id, page_number):
        return {"reviews": next(later)}

    collector.page = fake_page
    collector._open_page = noop
    collector._read_product_page_data = first_page
    collector._fetch_review_page = next_page
    collector.polite_wait = noop
    await collector.get_reviews("123", limit=limit)
    return collector


async def test_reviews_complete_when_total_count_reached():
    first = {"reviews": _reviews(0, 10), "totalCount": 13}
    collector = await _collect(first, [_reviews(10, 3)])
    assert collector.reviews_complete is True


async def test_reviews_complete_for_product_without_reviews():
    collector = await _collect({"reviews": [], "totalCount": 0}, [])
    assert collector.reviews_complete is True


@pytest.mark.parametrize(
    ("first", "pages", "limit"),
    [
        # 전체 13건인데 두 번째 페이지가 비어 돌아왔다.
        ({"reviews": _reviews(0, 10), "totalCount": 13}, [[]], 50),
        # 상한에 걸려 멈췄다.
        ({"reviews": _reviews(0, 10), "totalCount": 30}, [_reviews(10, 10)], 15),
        # 전체 리뷰 수를 알려주지 않았다.
        ({"reviews": _reviews(0, 10)}, [], 50),
    ],
)
async def test_reviews_incomplete_when_stopped_early(first, pages, limit):
    collector = await _collect(first, pages, limit=limit)
    assert collector.reviews_complete is False
