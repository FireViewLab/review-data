"""11번가 상품 상세 수집 (JSON-LD 응답을 흉내 내 네트워크 없이 확인한다)."""

import json

import httpx
import pytest

from review_data.collectors.elevenst.collector import ElevenstCollector, _aggregate_rating
from review_data.core.collection_failure import failure_kind
from review_data.core.exceptions import ParseError, ProductNotFoundError
from review_data.core.settings import Settings


def _detail_html(aggregate: dict | None) -> str:
    data = {
        "@type": "Product",
        "name": "테스트 텀블러",
        "image": "https://x/t.jpg",
        "brand": {"name": "브랜드A", "@type": "Brand"},
        "productID": "123",
        "category": "주방>물병",
        "offers": {"price": 9900, "@type": "Offer"},
    }
    if aggregate is not None:
        data["aggregateRating"] = {**aggregate, "@type": "AggregateRating"}
    return (
        '<html><head><script type="application/ld+json">'
        f"{json.dumps(data, ensure_ascii=False)}"
        "</script></head><body></body></html>"
    )


async def _get_product(html: str, handler=None):
    def default(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=html)

    collector = ElevenstCollector(Settings(_env_file=None, request_delay=0))
    collector._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler or default), follow_redirects=True
    )
    try:
        return await collector.get_product("123")
    finally:
        await collector._client.aclose()
        collector._client = None


async def test_get_product_reads_review_count_and_rating():
    product = await _get_product(_detail_html({"ratingValue": 4.56, "reviewCount": 2705}))

    assert product.review_count == 2705
    assert product.rating == 4.56
    assert product.name == "테스트 텀블러"
    assert product.price == 9900


async def test_product_without_reviews_has_zero_count_and_no_rating():
    # 리뷰가 없는 상품도 aggregateRating 을 0, 0.0 으로 준다. 0점을 평점으로 저장하지 않는다.
    product = await _get_product(_detail_html({"ratingValue": 0.0, "reviewCount": 0}))

    assert product.review_count == 0
    assert product.rating is None


async def test_product_without_aggregate_rating_leaves_both_empty():
    product = await _get_product(_detail_html(None))

    assert product.review_count is None
    assert product.rating is None


@pytest.mark.parametrize(
    ("aggregate", "expected"),
    [
        ({"reviewCount": "1,234", "ratingValue": "4.5"}, (1234, 4.5)),
        ({"reviewCount": None, "ratingValue": None}, (None, None)),
        ({"reviewCount": "없음", "ratingValue": "별점"}, (None, None)),
        ({"reviewCount": True, "ratingValue": True}, (None, None)),
        ({"reviewCount": 3.0, "ratingValue": 4.0}, (None, 4.0)),
        ({}, (None, None)),
    ],
)
def test_aggregate_rating_ignores_values_that_are_not_numbers(aggregate, expected):
    assert _aggregate_rating({"aggregateRating": aggregate}) == expected


def test_aggregate_rating_not_an_object_is_ignored():
    assert _aggregate_rating({"aggregateRating": [4.5, 10]}) == (None, None)
    assert _aggregate_rating({"aggregateRating": "4.5"}) == (None, None)


# 실제 응답에서 Cloudflare 스크립트만 뺐다.
_DISCONTINUED_HTML = """<html>
<head>
    <title>11번가</title>
    <script type='text/javascript'>
        alert("판매되지 않는 상품입니다.");
        history.back();
    </script>
</head>
<body></body>
</html>"""

_ADULT_LOGIN = (
    "https://login.11st.co.kr/auth/v2/login?isPopup=false&adultLoginRequired=Y"
    "&returnURL=https%3A%2F%2Fmember.11st.co.kr%2Fcert%2Fadult"
)


def _redirect_to(location: str, html: str):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.11st.co.kr":
            return httpx.Response(302, headers={"Location": location})
        return httpx.Response(200, text=html)

    return handler


async def test_discontinued_product_is_not_found():
    with pytest.raises(ProductNotFoundError, match="판매되지 않는 상품입니다") as caught:
        await _get_product(_DISCONTINUED_HTML)

    assert failure_kind(caught.value) == "not_found"


async def test_adult_login_redirect_is_not_found_not_blocked():
    # 차단으로 분류하면 11번가 전체 수집이 멈춘다. 상품 하나를 볼 수 없는 것이다.
    handler = _redirect_to(_ADULT_LOGIN, "<html><title>로그인 - 11번가</title></html>")

    with pytest.raises(ProductNotFoundError, match="성인 인증") as caught:
        await _get_product("", handler)

    assert failure_kind(caught.value) == "not_found"


async def test_plain_login_redirect_stays_parse_error():
    handler = _redirect_to(
        "https://login.11st.co.kr/auth/v2/login?isPopup=false", "<html>로그인</html>"
    )

    with pytest.raises(ParseError) as caught:
        await _get_product("", handler)

    assert not isinstance(caught.value, ProductNotFoundError)


@pytest.mark.parametrize(
    "html",
    [
        "<html><body>없는 상품</body></html>",
        # history.back() 없이 alert 만 있는 페이지는 판매 중지 안내로 보지 않는다.
        "<html><script>alert('이벤트 안내');</script></html>",
    ],
)
async def test_page_without_product_data_stays_parse_error(html):
    with pytest.raises(ParseError, match="상품 정보를 찾지 못했습니다") as caught:
        await _get_product(html)

    assert failure_kind(caught.value) == "parse"


def _device_html(product_from_om: dict) -> str:
    """T다이렉트 기기 상품 페이지 모양. JSON-LD 없이 app.init 인자에 상품 정보가 있다."""
    data = {"productFromOM": product_from_om, "deviceInfo": {"categoryName": "WATCH"}}
    return (
        "<html><head><title>11번가</title></head><body>"
        '<script src="/js/pcweb/omproduct/omProduct.js"></script>'
        "<script>\n    handlebarHelper();\n"
        f"    app.init({json.dumps(data, ensure_ascii=False)});\n"
        "</script></body></html>"
    )


_DEVICE = {
    "productNo": 123,
    "productName": "테스트 스마트워치 64G",
    "productPrice": {"sellPrice": 1254000, "finalDiscountPrice": 1204000},
    "productImage": {
        "images": [
            {
                "imageSize410Url": "https://cdn.example/600x600/t.webp",
                "imageSize64Url": "https://cdn.example/64x64/t.webp",
            }
        ]
    },
    "titleArea": {"prdNm": "테스트 스마트워치 64G", "reviewCnt": "1,243", "reviewSatisfy": "4.9"},
}


async def test_device_product_without_json_ld_reads_app_init():
    product = await _get_product(_device_html(_DEVICE))

    assert product.name == "테스트 스마트워치 64G"
    assert product.product_id == "123"
    assert product.url == "https://www.11st.co.kr/products/123"
    assert product.price == 1204000
    assert product.thumbnail_url == "https://cdn.example/600x600/t.webp"
    assert product.review_count == 1243
    assert product.rating == 4.9


async def test_device_product_without_reviews_has_no_rating():
    device = {**_DEVICE, "titleArea": {"reviewCnt": "0", "reviewSatisfy": "0.0"}}

    product = await _get_product(_device_html(device))

    assert product.review_count == 0
    assert product.rating is None


async def test_device_product_falls_back_to_sell_price_and_skips_missing_fields():
    device = {
        "productName": "테스트 휴대폰",
        "productPrice": {"sellPrice": 990000, "finalDiscountPrice": 0},
        "productImage": {"images": []},
        "titleArea": "제목",
    }

    product = await _get_product(_device_html(device))

    assert product.price == 990000
    assert product.thumbnail_url is None
    assert product.review_count is None
    assert product.rating is None


@pytest.mark.parametrize(
    "html",
    [
        _device_html({**_DEVICE, "productName": " "}),
        _device_html({**_DEVICE, "productName": None}),
        '<html><script>app.init({"other": {}});</script></html>',
        "<html><script>app.init({broken);</script></html>",
        "<html><script>app.init([1, 2]);</script></html>",
    ],
)
async def test_app_init_without_product_name_stays_parse_error(html):
    with pytest.raises(ParseError, match="상품 정보를 찾지 못했습니다") as caught:
        await _get_product(html)

    assert failure_kind(caught.value) == "parse"


async def test_json_ld_wins_over_app_init():
    html = _detail_html({"ratingValue": 4.5, "reviewCount": 10}).replace(
        "</body>", f"<script>app.init({json.dumps({'productFromOM': _DEVICE})});</script></body>"
    )

    product = await _get_product(html)

    assert product.name == "테스트 텀블러"
    assert product.price == 9900
