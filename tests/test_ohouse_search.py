"""오늘의집 검색 결과 카드 읽기와 검색 흐름."""

import pytest

from review_data.core.exceptions import ParseError
from tests.ohouse_helpers import FakePage, make_collector


def _card(product_id: str, name: str = "원목 수납장", **overrides) -> dict:
    card = {
        "href": f"https://store.ohou.se/goods/{product_id}?affect_type=Search",
        "text": f"리빙브랜드\n{name}\n12%\n29,900원\n4.8\n리뷰 1,234",
        "imageAlt": name,
        "imageSrc": f"https://image.ohou.se/{product_id}.jpg",
        "spanTexts": ["리빙브랜드", name],
    }
    card.update(overrides)
    return card


def test_search_card_fields_are_read():
    collector = make_collector(FakePage())
    product = collector._parse_search_product(_card("101"))

    assert product is not None
    assert product.product_id == "101"
    assert product.name == "원목 수납장"
    assert product.url == "https://store.ohou.se/goods/101"
    assert product.brand == "리빙브랜드"
    assert product.price == 29900
    assert product.rating == 4.8
    assert product.review_count == 1234
    assert product.thumbnail_url == "https://image.ohou.se/101.jpg"


def test_search_card_name_falls_back_to_second_span():
    collector = make_collector(FakePage())
    product = collector._parse_search_product(_card("102", imageAlt=""))

    assert product is not None
    assert product.name == "원목 수납장"
    assert product.brand == "리빙브랜드"


def test_search_card_brand_falls_back_to_line_before_name():
    collector = make_collector(FakePage())
    product = collector._parse_search_product(_card("103", spanTexts=[]))

    assert product is not None
    assert product.brand == "리빙브랜드"


def test_search_card_without_rating_or_reviews_leaves_them_empty():
    collector = make_collector(FakePage())
    product = collector._parse_search_product(
        _card("104", text="리빙브랜드\n원목 수납장\n29,900원")
    )

    assert product is not None
    assert product.price == 29900
    assert product.rating is None
    assert product.review_count is None


def test_search_card_rating_needs_review_count_line_after_it():
    collector = make_collector(FakePage())
    product = collector._parse_search_product(
        _card("105", text="리빙브랜드\n원목 수납장\n4.8\n29,900원")
    )

    assert product is not None
    assert product.rating is None


@pytest.mark.parametrize(
    "card",
    [
        "not a dict",
        {"href": "", "imageAlt": "이름"},
        {"href": "https://store.ohou.se/goods/1", "imageAlt": "", "spanTexts": ["하나"]},
        {"href": "https://ohou.se/projects/1", "imageAlt": "이름"},
        {"href": "https://store.ohou.se/goods/abc", "imageAlt": "이름"},
    ],
)
def test_search_card_without_id_or_name_is_skipped(card):
    collector = make_collector(FakePage())
    assert collector._parse_search_product(card) is None


async def test_search_skips_duplicates_and_stops_at_limit():
    cards = [_card("1"), _card("1"), {"href": "https://ohou.se/x"}, _card("2"), _card("3")]
    page = FakePage(cards=cards)
    collector = make_collector(page)

    products = await collector.search_products("수납장", limit=2)

    assert [p.product_id for p in products] == ["1", "2"]
    assert page.visited == ["https://ohou.se/search/index?query=%EC%88%98%EB%82%A9%EC%9E%A5"]


async def test_search_scrolls_until_enough_links():
    page = FakePage(cards=[_card(str(i)) for i in range(5)], visible_steps=[2, 4, 5])
    collector = make_collector(page)

    products = await collector.search_products("수납장", limit=5)

    assert page.scrolls == 2
    assert len(products) == 5


async def test_search_stops_scrolling_when_links_stop_growing():
    page = FakePage(cards=[_card("1"), _card("2")], visible_steps=[2])
    collector = make_collector(page)

    products = await collector.search_products("수납장", limit=10)

    # 같은 수가 두 번 연속 이어지면 더 스크롤하지 않는다.
    assert page.scrolls == 2
    assert [p.product_id for p in products] == ["1", "2"]


async def test_search_with_zero_limit_does_not_open_page():
    page = FakePage(cards=[_card("1")])
    collector = make_collector(page)

    assert await collector.search_products("수납장", limit=0) == []
    assert page.visited == []


async def test_search_without_readable_cards_fails():
    page = FakePage(cards=[{"href": "https://ohou.se/x"}])
    collector = make_collector(page)

    with pytest.raises(ParseError, match="검색 결과에서 상품을 찾지 못했습니다"):
        await collector.search_products("수납장", limit=5)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"selector_timeout": True}, "검색 결과 상품 링크를 찾지 못했습니다"),
        ({"title_timeout": True}, "검색어가 반영된 페이지를 확인하지 못했습니다"),
    ],
)
async def test_search_waits_fail_as_parse_errors(options, message):
    page = FakePage(cards=[_card("1")], **options)
    collector = make_collector(page)

    with pytest.raises(ParseError, match=message):
        await collector.search_products("수납장", limit=5)
