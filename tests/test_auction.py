"""옥션 차단은 selector 대기와 리뷰 요청 전에 실패한다 (네트워크/DB 없음)."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from review_data.collectors.auction.collector import (
    _BLOCKED_MARKER,
    AuctionCollector,
    _is_blocked_page,
)
from review_data.core.exceptions import ParseError
from review_data.core.settings import Settings


@pytest.fixture
def collector_page(monkeypatch):
    page = SimpleNamespace(
        goto=AsyncMock(return_value=SimpleNamespace(status=200)),
        content=AsyncMock(return_value='<h1 class="itemtit">텀블러</h1>'),
        wait_for_selector=AsyncMock(),
        evaluate=AsyncMock(return_value=""),
    )
    closed = AsyncMock()

    @asynccontextmanager
    async def open_page():
        try:
            yield page
        finally:
            await closed()

    collector = AuctionCollector(Settings(_env_file=None))
    monkeypatch.setattr(collector, "page", open_page)
    monkeypatch.setattr(collector, "polite_wait", AsyncMock())
    return collector, page, closed


@pytest.mark.parametrize("method", ["search_products", "get_product", "get_reviews"])
@pytest.mark.parametrize(
    "status, html, message",
    [
        (403, "", "HTTP 403"),
        (200, "<title>Just a moment...</title>", "Cloudflare/CAPTCHA"),
        (200, "<title>잠시만 기다리십시오…</title>", "Cloudflare/CAPTCHA"),
        (200, "<title>Attention Required! | Cloudflare</title>", "Cloudflare/CAPTCHA"),
        (200, '<form id="challenge-form"></form>', "Cloudflare/CAPTCHA"),
        (200, '<form action="/cdn-cgi/challenge-platform/check"></form>', "Cloudflare/CAPTCHA"),
        (200, "<h1>Verify you are human</h1>", "Cloudflare/CAPTCHA"),
        (200, "<h1>CAPTCHA</h1>", "Cloudflare/CAPTCHA"),
        (200, "<h2>보안 문자를 입력해주세요</h2>", "Cloudflare/CAPTCHA"),
    ],
)
async def test_blocked_navigation_fails_before_selector_or_review_fetch(
    collector_page, method, status, html, message
):
    collector, page, closed = collector_page
    page.goto.return_value = SimpleNamespace(status=status)
    page.content.return_value = html

    with pytest.raises(ParseError, match=message) as caught:
        await getattr(collector, method)("123")

    assert "다시 시도" not in str(caught.value)
    page.goto.assert_awaited_once()
    page.wait_for_selector.assert_not_awaited()
    page.evaluate.assert_not_awaited()
    collector.polite_wait.assert_not_awaited()
    closed.assert_awaited_once()
    if status == 403:
        page.content.assert_not_awaited()


@pytest.mark.parametrize("method", ["search_products", "get_product", "get_reviews"])
@pytest.mark.parametrize("has_response", [True, False])
async def test_normal_page_keeps_existing_flow(collector_page, method, has_response):
    collector, page, closed = collector_page
    if not has_response:
        page.goto.return_value = None
    # 정상 페이지의 상품명/설명/스크립트에 등장하는 단어만으로 차단하지 않는다.
    page.content.return_value = """
        <title>옥션 상품</title><h1 class="itemtit">CAPTCHA 프린트 텀블러</h1>
        <p>Cloudflare / captcha / just a moment</p>
        <script>const captcha = 'verify you are human';</script>
        <div class="section--itemcard">
          <div class="area--itemcard_title"><a href="https://itempage3.auction.co.kr/DetailView.aspx?itemno=123">상품</a></div>
          <span class="text--title">텀블러</span>
        </div>
    """

    result = await getattr(collector, method)("123")

    selector = "div.section--itemcard" if method == "search_products" else "h1.itemtit"
    page.wait_for_selector.assert_awaited_once_with(selector)
    closed.assert_awaited_once()
    if method == "get_reviews":
        assert result == []
        page.evaluate.assert_awaited_once()
    elif method == "get_product":
        assert result.product_id == "123"
        assert result.name == "CAPTCHA 프린트 텀블러"
        page.evaluate.assert_not_awaited()
    else:
        assert result[0].product_id == "123"
        assert result[0].name == "텀블러"
        page.evaluate.assert_not_awaited()


@pytest.mark.parametrize("method", ["search_products", "get_product", "get_reviews"])
@pytest.mark.parametrize(
    "name", ["Just a Moment 앨범", "보안 문자를 입력해주세요 안내서", "CAPTCHA"]
)
async def test_product_titles_and_security_notices_are_not_block_pages(
    collector_page, method, name
):
    collector, page, closed = collector_page
    # 검색과 상세의 정상 콘텐츠 신호를 각각 독립적으로 검증한다.
    if method == "search_products":
        content = f"""
            <div class="section--itemcard">
              <div class="area--itemcard_title"><a href="https://itempage3.auction.co.kr/DetailView.aspx?itemno=123">{name}</a></div>
              <span class="text--title">{name}</span>
            </div>
        """
    else:
        content = f'<h1 class="itemtit">{name}</h1>'
    page.content.return_value = f"""
        <title>{name} - 옥션</title><h1>{name}</h1><h2>{name}</h2>
        <h2>보안 문자를 입력해주세요</h2>{content}
    """

    result = await getattr(collector, method)("123")

    page.wait_for_selector.assert_awaited_once()
    closed.assert_awaited_once()
    if method == "get_reviews":
        assert result == []
        page.evaluate.assert_awaited_once()
    elif method == "get_product":
        assert result.name == name
    else:
        assert result[0].name == name


@pytest.mark.parametrize("tag", ["title", "h1", "h2"])
@pytest.mark.parametrize(
    "text", ["Just a Moment 앨범", "보안 문자를 입력해주세요 안내서", "Verify you are human 포스터"]
)
def test_block_phrases_inside_titles_are_not_enough_without_product_signals(tag, text):
    assert not _is_blocked_page(f"<{tag}>{text}</{tag}>")


@pytest.mark.parametrize("method", ["search_products", "get_product", "get_reviews"])
@pytest.mark.parametrize(
    "status, block",
    [
        (403, ""),
        (200, "<title>Just a moment...</title>"),
        (200, '<form id="challenge-form"></form>'),
    ],
)
async def test_explicit_blocks_override_remaining_product_content(
    collector_page, method, status, block
):
    collector, page, closed = collector_page
    page.goto.return_value = SimpleNamespace(status=status)
    page.content.return_value = (
        block
        + """
        <h1 class="itemtit">Just a Moment 앨범</h1>
        <div class="section--itemcard">
          <div class="area--itemcard_title"><a href="?itemno=123">앨범</a></div>
        </div>
    """
    )

    with pytest.raises(ParseError, match="HTTP 403|Cloudflare/CAPTCHA"):
        await getattr(collector, method)("123")

    page.wait_for_selector.assert_not_awaited()
    page.evaluate.assert_not_awaited()
    page.goto.assert_awaited_once()
    collector.polite_wait.assert_not_awaited()
    closed.assert_awaited_once()


@pytest.mark.parametrize("method", ["search_products", "get_product", "get_reviews"])
async def test_selector_timeout_does_not_claim_confirmed_block(collector_page, method):
    collector, page, closed = collector_page
    timeout = PlaywrightTimeoutError("missing selector")
    page.wait_for_selector.side_effect = timeout

    with pytest.raises(ParseError, match="페이지 콘텐츠를 찾지 못했습니다") as caught:
        await getattr(collector, method)("123")

    assert caught.value.__cause__ is timeout
    assert "Cloudflare" not in str(caught.value)
    page.evaluate.assert_not_awaited()
    closed.assert_awaited_once()


async def test_review_api_block_fails_without_retry(collector_page):
    collector, page, closed = collector_page
    page.evaluate.side_effect = PlaywrightError(_BLOCKED_MARKER)

    with pytest.raises(ParseError, match="리뷰 API 접근이 차단") as caught:
        await collector.get_reviews("123")

    assert "다시 시도" not in str(caught.value)
    page.evaluate.assert_awaited_once()
    collector.polite_wait.assert_not_awaited()
    closed.assert_awaited_once()


@pytest.mark.parametrize("status,kind", [(429, "blocked"), (404, "not_found"), (503, "network")])
async def test_http_failure_is_classified_before_selector(collector_page, status, kind):
    from review_data.core.collection_failure import failure_kind

    collector, page, closed = collector_page
    page.goto.return_value = SimpleNamespace(status=status)
    with pytest.raises(ParseError) as caught:
        await collector.get_product("123")
    assert failure_kind(caught.value) == kind
    page.wait_for_selector.assert_not_awaited()
    page.evaluate.assert_not_awaited()
    closed.assert_awaited_once()


@pytest.mark.parametrize(
    "marker,kind",
    [
        ("AUCTION_HTTP_ERROR:503", "network"),
        ("AUCTION_HTTP_ERROR:404", "not_found"),
        ("AUCTION_FORMAT_ERROR", "parse"),
        ("AUCTION_BLOCKED:429", "blocked"),
    ],
)
async def test_review_http_and_format_failures_are_not_all_blocked(collector_page, marker, kind):
    from review_data.core.collection_failure import failure_kind

    collector, page, closed = collector_page
    page.evaluate.side_effect = PlaywrightError(marker)
    with pytest.raises(ParseError) as caught:
        await collector.get_reviews("123")
    assert failure_kind(caught.value) == kind
    page.evaluate.assert_awaited_once()
    collector.polite_wait.assert_not_awaited()
    closed.assert_awaited_once()


async def test_invalid_review_payload_does_not_become_empty_success(collector_page):
    collector, page, _ = collector_page
    page.evaluate.return_value = None
    with pytest.raises(ParseError, match="응답 형식"):
        await collector.get_reviews("123")


@pytest.mark.parametrize("method", ["search_products", "get_product", "get_reviews"])
async def test_page_timeout_is_reported_as_timeout(collector_page, method):
    from review_data.core.collection_failure import failure_kind

    collector, page, closed = collector_page
    timeout = PlaywrightTimeoutError("Timeout 30000ms exceeded.")
    page.goto.side_effect = timeout

    with pytest.raises(ParseError, match="응답 시간을 초과") as caught:
        await getattr(collector, method)("123")

    assert caught.value.__cause__ is timeout
    assert failure_kind(caught.value) == "timeout"
    page.wait_for_selector.assert_not_awaited()
    page.evaluate.assert_not_awaited()
    closed.assert_awaited_once()


@pytest.mark.parametrize("method", ["search_products", "get_product", "get_reviews"])
async def test_page_connection_error_is_stage_failure_with_first_line_only(collector_page, method):
    from review_data.core.collection_failure import failure_kind

    collector, page, closed = collector_page
    page.goto.side_effect = PlaywrightError(
        "net::ERR_CONNECTION_RESET at https://www.auction.co.kr/\nCall log:\n  - navigating"
    )

    with pytest.raises(ParseError) as caught:
        await getattr(collector, method)("123")

    message = str(caught.value)
    assert "페이지를 열지 못했습니다 (net::ERR_CONNECTION_RESET" in message
    assert "Call log" not in message
    assert failure_kind(caught.value) == "network"
    page.wait_for_selector.assert_not_awaited()
    closed.assert_awaited_once()


async def test_unmarked_review_request_error_is_stage_failure(collector_page):
    collector, page, closed = collector_page
    error = PlaywrightError("Target page, context or browser has been closed")
    page.evaluate.side_effect = error

    with pytest.raises(ParseError, match="리뷰 API 요청을 완료하지 못했습니다") as caught:
        await collector.get_reviews("123")

    assert caught.value.__cause__ is error
    assert collector.reviews_complete is False
    closed.assert_awaited_once()


async def test_product_page_without_name_is_format_change(collector_page):
    collector, page, closed = collector_page
    page.content.return_value = '<h1 class="itemtit">  </h1><span class="price_real">1,000</span>'

    with pytest.raises(ParseError, match="상품명을 찾지 못했습니다"):
        await collector.get_product("123")

    closed.assert_awaited_once()


async def test_search_card_without_title_uses_link_text_or_is_skipped(collector_page):
    collector, page, _ = collector_page
    page.content.return_value = """
        <div class="section--itemcard">
          <div class="area--itemcard_title"><a href="//x/?itemno=A1">링크 이름</a></div>
        </div>
        <div class="section--itemcard">
          <div class="area--itemcard_title"><a href="//x/?itemno=B2"> </a></div>
        </div>
        <div class="section--itemcard">
          <div class="area--itemcard_title"><a href="//x/?itemno=C3"></a></div>
          <span class="text--title">카드 이름</span>
        </div>
    """

    products = await collector.search_products("텀블러")

    assert [(p.product_id, p.name) for p in products] == [("A1", "링크 이름"), ("C3", "카드 이름")]


def _card(href: str | None, body: str = "") -> str:
    link = f'<a href="{href}">상품</a>' if href is not None else ""
    return (
        f'<div class="section--itemcard"><div class="area--itemcard_title">{link}</div>{body}</div>'
    )


async def test_search_card_fields_are_read(collector_page):
    collector, page, _ = collector_page
    page.content.return_value = _card(
        "https://itempage3.auction.co.kr/DetailView.aspx?itemno=E123abc",
        """
        <span class="text--title">스텐 텀블러 500ml</span>
        <span class="text__brand"><span class="text">브랜드A</span>공식</span>
        <img class="image--itemcard" src="//image.auction.co.kr/a.jpg">
        <strong class="text__price-seller">12,900원</strong>
        <div class="section--itemcard_info_shop"><span class="text">판매점</span></div>
        <ul class="list--score"><li class="awards"><span class="for-a11y">평점 4.5</span></li></ul>
        <span class="reviewcnt"><span class="text--reviewcnt">(1,234)</span></span>
        """,
    )

    [product] = await collector.search_products("텀블러")

    assert product.product_id == "E123abc"
    assert product.name == "스텐 텀블러 500ml"
    assert product.brand == "브랜드A"
    assert product.seller == "판매점"
    assert product.price == 12900
    assert product.thumbnail_url == "https://image.auction.co.kr/a.jpg"
    assert product.rating == 4.5
    assert product.review_count == 1234


async def test_search_card_without_optional_fields_keeps_empty_values(collector_page):
    collector, page, _ = collector_page
    page.content.return_value = _card(
        "//x/?itemno=A1",
        """
        <span class="text--title">텀블러</span>
        <span class="text__brand"> </span>
        <ul class="list--score"><li class="awards"><span class="for-a11y">평점 없음</span></li></ul>
        <span class="reviewcnt"><span class="text--reviewcnt">()</span></span>
        """,
    )

    [product] = await collector.search_products("텀블러")

    assert product.brand is None
    assert product.seller is None
    assert product.price is None
    assert product.thumbnail_url is None
    assert product.rating is None
    assert product.review_count is None


async def test_search_skips_cards_without_item_link_and_stops_at_limit(collector_page):
    collector, page, _ = collector_page
    named = '<span class="text--title">이름</span>'
    page.content.return_value = "".join(
        [
            _card(None, named),
            _card("//x/?itemname=abc", named),
            _card("//x/?itemno=-", named),
            _card("//x/?itemno=A1", named),
            _card("//x/?itemno=A2", named),
            _card("//x/?itemno=A3", named),
        ]
    )

    products = await collector.search_products("텀블러", limit=2)

    assert [p.product_id for p in products] == ["A1", "A2"]


async def test_product_detail_fields_are_read(collector_page):
    collector, page, _ = collector_page
    page.content.return_value = """
        <a class="now">생활용품</a><a class="now">주방용품</a>
        <h1 class="itemtit">스텐 텀블러 500ml</h1>
        <span class="text__brand">브랜드A</span>
        <strong class="price_real">12,900원</strong>
        <a class="link__seller">판매점</a>
        <div class="box__viewer-container"><img src="https://image.auction.co.kr/a.jpg"></div>
        <a class="anchor__review"><span class="text__review-count">리뷰 (321)</span></a>
        <span class="text__value">배송 2일</span>
        <span class="text__value">평점 4.7</span>
    """

    product = await collector.get_product("E123abc")

    assert product.url.endswith("DetailView.aspx?itemno=E123abc")
    assert product.name == "스텐 텀블러 500ml"
    assert product.brand == "브랜드A"
    assert product.seller == "판매점"
    assert product.price == 12900
    assert product.thumbnail_url == "https://image.auction.co.kr/a.jpg"
    assert product.category == "생활용품 > 주방용품"
    assert product.review_count == 321
    assert product.rating == 4.7


async def test_product_detail_without_optional_fields_keeps_empty_values(collector_page):
    collector, page, _ = collector_page
    page.content.return_value = """
        <h1 class="itemtit">텀블러</h1><span class="text__value">배송 2일</span>
    """

    product = await collector.get_product("A1")

    assert product.brand is None
    assert product.seller is None
    assert product.price is None
    assert product.thumbnail_url is None
    assert product.category is None
    assert product.review_count is None
    assert product.rating is None
