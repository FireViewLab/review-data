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


def _ld(data: str) -> str:
    return f'<script type="application/ld+json">{data}</script>'


async def test_get_product_reads_graph_offers_list_and_image_object():
    html = (
        "<html><head>"
        + _ld("{깨진 JSON")
        + _ld(
            '[{"@type": "BreadcrumbList"}, "문자열", {"@graph": [{"@type": "WebPage"},'
            ' {"@type": "Product", "name": "그래프 상품", "brand": "문자 브랜드",'
            ' "image": {"@type": "ImageObject", "url": "//gdimg.gmarket.co.kr/9/main.jpg"},'
            ' "offers": ["무시", {"@type": "Offer", "price": "15,000"}],'
            ' "aggregateRating": "없음"}]}]'
        )
        + "</head><body><h1>제목</h1></body></html>"
    )
    page = _page(html, html)

    product = await _collector(page).get_product("9")

    assert page.goto.await_args.args[0] == "https://item.gmarket.co.kr/Item?goodsCode=9"
    assert product.name == "그래프 상품"
    assert product.brand == "문자 브랜드"
    assert product.thumbnail_url == "https://gdimg.gmarket.co.kr/9/main.jpg"
    assert product.price == 15000
    assert product.review_count is None
    assert product.rating is None


def test_product_page_without_json_ld_uses_html():
    html = """
    <html><head>
      <meta property="og:image" content="//gdimg.gmarket.co.kr/10/og.jpg" />
    </head><body>
      <h1 class="itemtit">HTML 상품</h1>
      <span class="price_real">9,900원</span>
      <span class="text__brand">HTML 브랜드</span>
      <a class="link__seller">HTML 판매자</a>
      <div class="location-navi"><a class="on">생활</a><a class="on">주방</a><a>기타</a></div>
    </body></html>
    """

    product = GmarketCollector()._parse_product_page("10", html)

    assert product.name == "HTML 상품"
    assert product.thumbnail_url == "https://gdimg.gmarket.co.kr/10/og.jpg"
    assert product.price == 9900
    assert product.brand == "HTML 브랜드"
    assert product.seller == "HTML 판매자"
    assert product.category == "생활 > 주방"
    assert product.review_count is None


def test_product_page_uses_og_title_when_heading_is_missing():
    html = '<html><head><meta property="og:title" content=" OG 상품 " /></head></html>'

    product = GmarketCollector()._parse_product_page("11", html)

    assert product.name == "OG 상품"
    assert product.thumbnail_url is None
    assert product.price is None
    assert product.category is None


def test_product_page_without_name_is_format_change():
    with pytest.raises(ParseError, match="상품명을 찾지 못했습니다") as caught:
        GmarketCollector()._parse_product_page("12", "<html><body><p>빈 페이지</p></body></html>")

    assert failure_kind(caught.value) == "parse"


@pytest.mark.parametrize(
    "result",
    [None, "본문", {"status": "200", "text": ""}, {"status": 200, "text": None}],
    ids=["none", "string", "status-not-int", "text-missing"],
)
async def test_review_response_with_unexpected_shape_is_format_change(result):
    page = _page(evaluate=AsyncMock(return_value=result))

    with pytest.raises(ParseError, match="형식이 예상과 다릅니다") as caught:
        await _collector(page)._fetch_review_html(page, "/Review", "goodsCode=1&pageNo=1")

    assert failure_kind(caught.value) == "parse"


@pytest.mark.parametrize(
    ("status", "text", "kind"),
    [
        (403, "", "blocked"),
        (200, "<div class='cf-chl-widget'></div>", "blocked"),
        (404, "", "not_found"),
        (500, "", "network"),
    ],
)
async def test_review_response_errors_are_classified(status, text, kind):
    page = _page(evaluate=AsyncMock(return_value={"status": status, "text": text}))

    with pytest.raises(ParseError) as caught:
        await _collector(page)._fetch_review_html(page, "/Review", "goodsCode=1&pageNo=1")

    assert failure_kind(caught.value) == kind


async def test_review_request_sends_path_and_form_body():
    page = _page(evaluate=AsyncMock(return_value={"status": 200, "text": "<table></table>"}))

    html = await _collector(page)._fetch_review_html(page, "/Review", "goodsCode=1&pageNo=1")

    assert html == "<table></table>"
    assert page.evaluate.await_args.args[1] == {"path": "/Review", "body": "goodsCode=1&pageNo=1"}


def _review_rows(count: int, start: int = 0) -> str:
    return "".join(
        f'<tr><td class="comment-content"><p class="con">리뷰 {start + i}</p></td></tr>'
        for i in range(count)
    )


async def test_reviews_without_rows_or_empty_notice_are_format_change():
    page = _page(
        "<html><h1>상품</h1></html>",
        "<html><h1>상품</h1></html>",
        evaluate=AsyncMock(return_value={"status": 200, "text": "<div>새 구조</div>"}),
    )
    collector = _collector(page)

    with pytest.raises(ParseError, match="상품평 행을 찾지 못했습니다"):
        await collector.get_reviews("1")

    assert collector.reviews_complete is False


async def test_reviews_with_empty_notice_are_complete():
    page = _page(
        "<html><h1>상품</h1></html>",
        "<html><h1>상품</h1></html>",
        evaluate=AsyncMock(
            return_value={"status": 200, "text": "<p>등록된 상품평이 없습니다.</p>"}
        ),
    )
    collector = _collector(page)

    assert await collector.get_reviews("1") == []
    assert collector.reviews_complete is True


async def test_full_first_page_without_page_count_is_format_change():
    shell = f"<table>{_review_rows(10)}</table>"
    page = _page(
        "<html><h1>상품</h1></html>",
        "<html><h1>상품</h1></html>",
        evaluate=AsyncMock(return_value={"status": 200, "text": shell}),
    )

    with pytest.raises(ParseError, match="전체 페이지 수를 찾지 못했습니다"):
        await _collector(page).get_reviews("1", limit=50)


async def test_short_first_page_without_page_count_is_not_complete():
    shell = f"<table>{_review_rows(3)}</table>"
    page = _page(
        "<html><h1>상품</h1></html>",
        "<html><h1>상품</h1></html>",
        evaluate=AsyncMock(return_value={"status": 200, "text": shell}),
    )
    collector = _collector(page)

    reviews = await collector.get_reviews("1", limit=50)

    assert [review.content for review in reviews] == ["리뷰 0", "리뷰 1", "리뷰 2"]
    assert collector.reviews_complete is False
    assert page.evaluate.await_count == 1


async def test_reviews_stop_when_next_page_repeats_previous_rows():
    first = f'<div data-total-page="3"></div><table>{_review_rows(10)}</table>'
    page = _page(
        "<html><h1>상품</h1></html>",
        "<html><h1>상품</h1></html>",
        evaluate=AsyncMock(
            side_effect=[
                {"status": 200, "text": first},
                {"status": 200, "text": f"<table>{_review_rows(10)}</table>"},
            ]
        ),
    )
    collector = _collector(page)

    reviews = await collector.get_reviews("1", limit=50)

    assert len(reviews) == 10
    assert collector.reviews_complete is False
    assert page.evaluate.await_args.args[1]["body"] == "goodsCode=1&pageNo=2&totalPage=3"
