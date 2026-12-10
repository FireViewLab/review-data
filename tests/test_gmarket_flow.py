"""G마켓 수집 흐름 테스트. 브라우저 대신 가짜 페이지로 응답을 흉내 낸다."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import quote

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from review_data.collectors.gmarket.collector import SEARCH_URL, GmarketCollector
from review_data.core.collection_failure import failure_kind
from review_data.core.exceptions import AccessBlockedError, ParseError


def _page(*contents: str, status: int | None = 200, **overrides) -> SimpleNamespace:
    """content() 가 호출될 때마다 contents 를 차례로 돌려주는 가짜 페이지."""
    response = SimpleNamespace(status=status) if status is not None else None
    page = SimpleNamespace(
        goto=AsyncMock(return_value=response),
        content=AsyncMock(side_effect=list(contents)),
        wait_for_selector=AsyncMock(),
        evaluate=AsyncMock(),
    )
    for name, value in overrides.items():
        setattr(page, name, value)
    return page


def _collector(page: SimpleNamespace) -> GmarketCollector:
    collector = GmarketCollector()

    @asynccontextmanager
    async def fake_page():
        yield page

    async def noop(*args, **kwargs):
        return None

    collector.page = fake_page
    collector.polite_wait = noop
    return collector


async def test_page_timeout_is_reported_as_timeout():
    page = _page(goto=AsyncMock(side_effect=PlaywrightTimeoutError("Timeout 30000ms")))

    with pytest.raises(ParseError) as caught:
        await _collector(page)._load_page(page, "https://example.com", "h1")

    assert failure_kind(caught.value) == "timeout"
    page.content.assert_not_awaited()


async def test_page_connection_error_is_stage_failure_with_first_line_only():
    error = PlaywrightError(
        "Page.goto: net::ERR_CONNECTION_RESET at https://example.com\nCall log:\n  - navigating"
    )
    page = _page(goto=AsyncMock(side_effect=error))

    with pytest.raises(ParseError) as caught:
        await _collector(page)._load_page(page, "https://example.com", "h1")

    assert failure_kind(caught.value) == "network"
    assert "Call log" not in str(caught.value)
    assert caught.value.__cause__ is error


async def test_selector_timeout_keeps_static_html():
    page = _page(
        "<html><h1>정적</h1></html>",
        "<html><h1>정적</h1></html>",
        wait_for_selector=AsyncMock(side_effect=PlaywrightTimeoutError("selector")),
    )

    html = await _collector(page)._load_page(page, "https://example.com", ".box__component")

    assert "정적" in html


async def test_block_screen_after_selector_wait_is_blocked():
    page = _page("<html></html>", "<title>잠시만 기다리십시오…</title>")

    with pytest.raises(AccessBlockedError):
        await _collector(page)._load_page(page, "https://example.com", "h1")


async def test_block_screen_without_response_mentions_missing_response():
    page = _page("<div class='cf-chl-widget'></div>", status=None)

    with pytest.raises(AccessBlockedError, match="응답 없음"):
        await _collector(page)._load_page(page, "https://example.com")

    page.wait_for_selector.assert_not_awaited()


def _card(goods_code: str, name: str = "", *, link_text: str = "", image: str = "") -> str:
    title = f'<span class="text__item">{name}</span>' if name else link_text
    return f"""
    <div class="box__component">
      <div class="box__image">{image}</div>
      <div class="box__item-title">
        <a href="https://item.gmarket.co.kr/Item?goodscode={goods_code}">{title}</a>
      </div>
    </div>
    """


def _search_html(*cards: str, empty: bool = False) -> str:
    notice = "<p>검색결과가 없습니다.</p>" if empty else ""
    return f"<html><body>{notice}{''.join(cards)}</body></html>"


async def test_search_reads_cards_skips_duplicates_and_stops_at_limit():
    html = _search_html(
        _card("1", "첫 상품"),
        _card("1", "같은 상품"),
        '<div class="box__component"><a href="https://example.com">광고</a></div>',
        _card("2", "둘째 상품"),
        _card("3", "셋째 상품"),
    )
    page = _page(html, html)

    products = await _collector(page).search_products("텀블러 세트", limit=2)

    assert [(p.product_id, p.name) for p in products] == [("1", "첫 상품"), ("2", "둘째 상품")]
    assert page.goto.await_args.args[0] == f"{SEARCH_URL}?keyword={quote('텀블러 세트')}"


async def test_search_card_falls_back_to_link_text_and_lazy_image():
    html = _search_html(
        _card(
            "7",
            link_text="링크 상품명",
            image='<img data-src="//gdimg.gmarket.co.kr/7/still/300" />',
        ),
        _card("8", link_text=""),
    )
    page = _page(html, html)

    products = await _collector(page).search_products("텀블러")

    assert len(products) == 1
    assert products[0].name == "링크 상품명"
    assert products[0].thumbnail_url == "https://gdimg.gmarket.co.kr/7/still/300"
    assert products[0].price is None
    assert products[0].rating is None


@pytest.mark.parametrize(
    "cards",
    [(), ('<div class="box__component"><span>광고</span></div>',)],
    ids=["no-cards", "no-product-cards"],
)
async def test_search_with_empty_notice_returns_nothing(cards):
    html = _search_html(*cards, empty=True)
    page = _page(html, html)

    assert await _collector(page).search_products("없는상품") == []


@pytest.mark.parametrize(
    ("cards", "message"),
    [
        ((), "상품 카드를 찾지 못했습니다"),
        (('<div class="box__component"><span>광고</span></div>',), "구조가 예상과 다릅니다"),
    ],
    ids=["no-cards", "no-product-cards"],
)
async def test_search_without_cards_or_notice_is_format_change(cards, message):
    html = _search_html(*cards)
    page = _page(html, html)

    with pytest.raises(ParseError, match=message) as caught:
        await _collector(page).search_products("텀블러")

    assert failure_kind(caught.value) == "parse"
