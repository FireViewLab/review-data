"""옥션 리뷰 수집 완료 판정 (브라우저 없이 페이지별 리뷰 목록 조각만 흉내 낸다)."""

from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import Error as PlaywrightError

from review_data.collectors.auction.collector import _HTTP_ERROR_MARKER, AuctionCollector
from review_data.core.exceptions import ParseError
from review_data.core.settings import Settings


def _li(seq: int, content: str = "좋아요") -> str:
    return (
        f'<li class="list-item" data-review-seq="{seq}">'
        f'<div class="box__review-text"><p class="text">{content}</p></div></li>'
    )


def _page(start: int, size: int, content: str = "좋아요") -> str:
    return "<ul>" + "".join(_li(start + i, content) for i in range(size)) + "</ul>"


def _collector(monkeypatch, pages: dict[int, str | Exception]) -> AuctionCollector:
    """pages[n] 은 n 페이지 응답 조각이다. 없는 페이지는 빈 조각으로 돌려준다."""

    async def evaluate(script, args):
        result = pages.get(args["pageIndex"], "")
        if isinstance(result, Exception):
            raise result
        return result

    page = SimpleNamespace(
        goto=AsyncMock(return_value=SimpleNamespace(status=200)),
        content=AsyncMock(return_value='<h1 class="itemtit">텀블러</h1>'),
        wait_for_selector=AsyncMock(),
        evaluate=evaluate,
    )

    @asynccontextmanager
    async def open_page():
        yield page

    collector = AuctionCollector(Settings(_env_file=None))
    monkeypatch.setattr(collector, "page", open_page)
    monkeypatch.setattr(collector, "polite_wait", AsyncMock())
    return collector


async def test_reviews_complete_when_empty_page_reached(monkeypatch):
    collector = _collector(monkeypatch, {1: _page(0, 10), 2: _page(10, 3)})
    reviews = await collector.get_reviews("123", limit=50)
    assert len(reviews) == 13
    assert collector.reviews_complete is True


async def test_product_without_reviews_is_complete(monkeypatch):
    collector = _collector(monkeypatch, {})
    assert await collector.get_reviews("123", limit=50) == []
    assert collector.reviews_complete is True


async def test_page_of_contentless_reviews_does_not_end_collection(monkeypatch):
    # 별점만 남긴 리뷰로 채워진 페이지를 끝으로 보면 뒤 페이지 리뷰를 놓친다.
    pages = {1: _page(0, 10, content=""), 2: _page(10, 4)}
    collector = _collector(monkeypatch, pages)
    reviews = await collector.get_reviews("123", limit=50)
    assert [r.review_id for r in reviews] == [str(i) for i in range(10, 14)]
    assert collector.reviews_complete is True


async def test_repeated_page_is_not_collected_twice(monkeypatch):
    collector = _collector(monkeypatch, {1: _page(0, 10), 2: _page(0, 10)})
    reviews = await collector.get_reviews("123", limit=50)
    assert len(reviews) == 10
    assert collector.reviews_complete is False


@pytest.mark.parametrize(
    ("pages", "limit"),
    [
        # 상한에 걸려 멈췄다.
        ({1: _page(0, 10), 2: _page(10, 10)}, 15),
        # 상한과 정확히 같은 수에서 멈춰 다음 페이지를 확인하지 못했다.
        ({1: _page(0, 10), 2: _page(10, 3)}, 10),
        # 페이지마다 1건씩 와서 페이지 상한(limit + 10)을 다 썼다.
        ({n: _page(n * 100, 1, content="") for n in range(1, 30)}, 5),
    ],
)
async def test_reviews_incomplete_when_stopped_early(monkeypatch, pages, limit):
    collector = _collector(monkeypatch, pages)
    await collector.get_reviews("123", limit=limit)
    assert collector.reviews_complete is False


async def test_review_api_error_leaves_incomplete(monkeypatch):
    pages = {1: _page(0, 10), 2: PlaywrightError(f"{_HTTP_ERROR_MARKER}:503")}
    collector = _collector(monkeypatch, pages)
    with pytest.raises(ParseError, match="HTTP 503"):
        await collector.get_reviews("123", limit=50)
    assert collector.reviews_complete is False


_FULL_ROW = """
<li class="list-item" data-review-seq="900">
  <span class="text__writer">작성자</span>
  <span class="text__date">2026.11.03</span>
  <span class="text__option-selected">500ml / 실버</span>
  <div class="box__star"><span class="image__star-fill" style="width: 90%"></span></div>
  <div class="box__review-text"><p class="text">보온이 오래 가요</p></div>
  <ul class="box__list-thumbnail">
    <li><a style="background-image: url(https://image.auction.co.kr/r1.jpg)"></a></li>
    <li><a style="background-color: #fff"></a></li>
    <li><a style="background-image: url(https://image.auction.co.kr/r2.jpg)"></a></li>
  </ul>
  <div class="box__helpful"><span class="text__count">도움돼요 12</span></div>
</li>
"""

_BARE_ROW = """
<li class="list-item" data-review-seq="901">
  <span class="text__date">어제</span>
  <div class="box__star"><span class="image__star-fill" style="width: auto"></span></div>
  <div class="box__review-text"><p class="text">무난해요</p></div>
</li>
"""


async def test_review_fragment_fields_are_read(monkeypatch):
    collector = _collector(monkeypatch, {1: f"<ul>{_FULL_ROW}{_BARE_ROW}</ul>"})

    full, bare = await collector.get_reviews("A1", limit=50)

    assert full.review_id == "900"
    assert full.product_id == "A1"
    assert full.content == "보온이 오래 가요"
    assert full.rating == 4.5
    assert full.written_at == datetime(2026, 11, 3)
    assert full.option == "500ml / 실버"
    assert full.images == [
        "https://image.auction.co.kr/r1.jpg",
        "https://image.auction.co.kr/r2.jpg",
    ]
    assert full.helpful_count == 12

    # 날짜 형식이 다르거나 별점 폭이 없으면 해당 항목만 비우고 리뷰는 남긴다.
    assert bare.content == "무난해요"
    assert bare.rating is None
    assert bare.written_at is None
    assert bare.author is None
    assert bare.option is None
    assert bare.images == []
    assert bare.helpful_count is None
