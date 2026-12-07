"""지마켓 리뷰 수집 완료 판정 (브라우저 없이 페이지별 응답만 흉내 낸다)."""

import re
from contextlib import asynccontextmanager

import pytest

from review_data.collectors.gmarket.collector import GmarketCollector
from review_data.core.models import Review


def _reviews(start: int, size: int) -> list[Review]:
    return [
        Review(platform="gmarket", product_id="1", review_id=str(start + i), content="좋아요")
        for i in range(size)
    ]


async def _collect(
    pages: dict[int, list[Review]], total_pages: int | None, limit: int = 50
) -> GmarketCollector:
    """pages[n] 은 n 페이지의 리뷰다. 응답 HTML 대신 페이지 번호를 주고받는다."""
    collector = GmarketCollector()

    @asynccontextmanager
    async def fake_page():
        yield object()

    async def noop(*args, **kwargs):
        return None

    async def fetch(page, path, body):
        return re.search(r"pageNo=(\d+)", body).group(1)

    collector.page = fake_page
    collector._load_page = noop
    collector.polite_wait = noop
    collector._fetch_review_html = fetch
    collector._parse_total_pages = lambda html: total_pages
    collector._parse_review_page = lambda product_id, html: pages.get(int(html), [])
    await collector.get_reviews("1", limit=limit)
    return collector


async def test_reviews_complete_when_last_page_read():
    collector = await _collect({1: _reviews(0, 10), 2: _reviews(10, 3)}, total_pages=2)
    assert collector.reviews_complete is True


async def test_single_page_within_limit_is_complete():
    collector = await _collect({1: _reviews(0, 4)}, total_pages=1)
    assert collector.reviews_complete is True


async def test_product_without_reviews_is_complete():
    collector = await _collect({}, total_pages=0)
    assert collector.reviews_complete is True


@pytest.mark.parametrize(
    ("pages", "total_pages", "limit"),
    [
        # 전체 3페이지인데 두 번째 페이지가 비어 돌아왔다.
        ({1: _reviews(0, 10)}, 3, 50),
        # 두 번째 페이지가 첫 페이지를 반복했다.
        ({1: _reviews(0, 10), 2: _reviews(0, 10)}, 2, 50),
        # 상한에 걸려 멈췄다.
        ({1: _reviews(0, 10), 2: _reviews(10, 10)}, 5, 15),
        # 전체 페이지 수를 알려주지 않았다.
        ({1: _reviews(0, 4)}, None, 50),
    ],
)
async def test_reviews_incomplete_when_stopped_early(pages, total_pages, limit):
    collector = await _collect(pages, total_pages, limit=limit)
    assert collector.reviews_complete is False


ROW_WITH_BADGES = """
<table><tbody><tr data-review-type="premium">
  <td class="comment-content">
    <p class="comment-tit"><span>짧은 제목</span></p>
    <span class="badge">프리미엄 상품평</span><em>한달 사용</em>
    <p class="pd-tit">01_블랙</p>
    <p class="con"><span>늘 쓰던 제품이에요</span></p>
  </td>
  <td class="info"><dl class="writer-info">
    <dt>작성자 :</dt><dd><span>jsy****</span></dd><dt>등록일 :</dt><dd>2026.08.31</dd>
  </dl></td>
</tr></tbody></table>
"""


def test_raw_payload_keeps_badges_without_writer_title_or_body():
    (review,) = GmarketCollector()._parse_review_page("1", ROW_WITH_BADGES)
    assert review.raw_payload == {
        "attributes": {"data-review-type": "premium"},
        "labels": ["프리미엄 상품평", "한달 사용"],
    }


def test_row_without_badges_stores_no_raw_payload():
    html = '<table><tr><td class="comment-content"><p class="con">굿</p></td></tr></table>'
    (review,) = GmarketCollector()._parse_review_page("1", html)
    assert review.raw_payload is None
