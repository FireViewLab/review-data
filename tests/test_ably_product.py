"""에이블리 상품 상세: 상품 API·JSON-LD·__NEXT_DATA__에서 상품 정보를 읽는다(네트워크 없음)."""

import json
from contextlib import asynccontextmanager

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from review_data.collectors.ably import collector as ably
from review_data.collectors.ably.collector import AblyCollector
from review_data.core.exceptions import ParseError
from review_data.core.settings import Settings

GOODS = {
    "sno": 123,
    "name": "린넨 셔츠",
    "price_info": {"thumbnail_price": 29900},
    "cover_images": ["https://img.a-bly.com/cover.jpg"],
    "market": {"name": "마켓A"},
}
JSON_LD = {
    "@type": "Product",
    "productID": "123",
    "name": "린넨 셔츠 (JSON-LD)",
    "brand": {"@type": "Brand", "name": "브랜드A"},
    "manufacturer": {"name": "제조사A"},
    "category": "셔츠",
    "image": ["https://img.a-bly.com/ld.jpg"],
    "offers": {"@type": "Offer", "price": "31900"},
}
REVIEW_SUMMARY = {"review": {"count": 57}, "review_summary": []}


class FakeResponse:
    def __init__(self, url: str, status: int = 200, data: object = None) -> None:
        self.url = url
        self.status = status
        self._data = data

    async def json(self) -> object:
        if isinstance(self._data, Exception):
            raise self._data
        return self._data


class FakeLocator:
    def __init__(self, texts: list[str], timeout: bool = False) -> None:
        self._texts = texts
        self._timeout = timeout

    async def all_text_contents(self) -> list[str]:
        return self._texts

    async def wait_for(self, state: str) -> None:
        if self._timeout:
            raise PlaywrightTimeoutError("timeout")

    async def text_content(self) -> str | None:
        return self._texts[0] if self._texts else None


class FakePage:
    def __init__(
        self,
        api: dict[str, FakeResponse] | None = None,
        json_ld: list[object] | None = None,
        next_data: object | None = None,
        status: int | None = 200,
        title: str = "에이블리",
        goto_timeout: bool = False,
        goto_error: Exception | None = None,
    ) -> None:
        self.api = api or {}
        self.json_ld = [
            item if isinstance(item, str) else json.dumps(item) for item in (json_ld or [])
        ]
        self.next_data = next_data
        self.status = status
        self._title = title
        self.goto_timeout = goto_timeout
        self.goto_error = goto_error
        self.handlers = []

    def on(self, event: str, handler) -> None:
        assert event == "response"
        self.handlers.append(handler)

    async def goto(self, url: str, wait_until: str):
        if self.goto_timeout:
            raise PlaywrightTimeoutError("timeout")
        if self.goto_error is not None:
            raise self.goto_error
        # 다른 경로의 응답은 무시되어야 한다.
        for handler in self.handlers:
            handler(FakeResponse("https://api.a-bly.com/api/v2/other/"))
        for response in self.api.values():
            for handler in self.handlers:
                handler(response)
        return None if self.status is None else FakeResponse(url, self.status)

    async def title(self) -> str:
        return self._title

    def locator(self, selector: str) -> FakeLocator:
        if selector == 'script[type="application/ld+json"]':
            return FakeLocator(self.json_ld)
        if selector == "script#__NEXT_DATA__":
            if self.next_data is None:
                return FakeLocator([], timeout=True)
            text = self.next_data if isinstance(self.next_data, str) else json.dumps(self.next_data)
            return FakeLocator([text])
        raise AssertionError(selector)


def _goods_api(data: object, status: int = 200) -> FakeResponse:
    return FakeResponse("https://api.a-bly.com/api/v3/goods/123/basic/", status, data)


def _review_api(data: object = REVIEW_SUMMARY, status: int = 200) -> FakeResponse:
    return FakeResponse("https://api.a-bly.com/api/v2/goods/123/review_summary/", status, data)


def _next_data(goods: dict) -> dict:
    return {
        "props": {
            "pageProps": {
                "serverQueryClient": {
                    "queries": [
                        "잘못된 항목",
                        {"state": {"data": {"goods": {"sno": 999, "name": "다른 상품"}}}},
                        {"state": {"data": {"goods": goods}}},
                    ]
                }
            }
        }
    }


@pytest.fixture(autouse=True)
def short_timeouts(monkeypatch):
    monkeypatch.setattr(ably, "JSON_RESPONSE_TIMEOUT", 0.01)
    monkeypatch.setattr(ably, "GOODS_API_GRACE_TIMEOUT", 0.01)
    monkeypatch.setattr(AblyCollector._wait_for_json_response, "__defaults__", (0.01,))


async def _get_product(page: FakePage, product_id: str = "123"):
    collector = AblyCollector(Settings(_env_file=None))

    @asynccontextmanager
    async def fake_page():
        yield page

    collector.page = fake_page
    return await collector.get_product(product_id)


async def test_product_reads_goods_api_and_json_ld_details():
    page = FakePage(
        api={"goods": _goods_api({"goods": GOODS}), "review": _review_api()},
        json_ld=["{깨진 json", {"@type": "BreadcrumbList"}, JSON_LD],
    )

    product = await _get_product(page)

    assert product.product_id == "123"
    assert product.name == "린넨 셔츠"
    assert product.url == "https://m.a-bly.com/goods/123"
    assert product.price == 29900
    assert product.thumbnail_url == "https://img.a-bly.com/cover.jpg"
    assert product.seller == "마켓A"
    assert (product.brand, product.manufacturer, product.category) == (
        "브랜드A",
        "제조사A",
        "셔츠",
    )
    assert product.review_count == 57
    assert product.rating is None


async def test_product_falls_back_to_json_ld_when_goods_api_is_missing():
    page = FakePage(api={"review": _review_api()}, json_ld=[JSON_LD])

    product = await _get_product(page)

    assert product.product_id == "123"
    assert product.name == "린넨 셔츠 (JSON-LD)"
    assert product.price == 31900
    assert product.thumbnail_url == "https://img.a-bly.com/ld.jpg"
    assert product.seller is None
    assert product.review_count == 57


async def test_product_uses_json_ld_when_goods_api_fails():
    page = FakePage(
        api={"goods": _goods_api({"message": "error"}, status=500)},
        json_ld=[{**JSON_LD, "image": "https://img.a-bly.com/one.jpg"}],
    )

    product = await _get_product(page)

    assert product.name == "린넨 셔츠 (JSON-LD)"
    assert product.thumbnail_url == "https://img.a-bly.com/one.jpg"
    assert product.review_count is None


async def test_product_reads_next_data_without_api_and_json_ld():
    page = FakePage(next_data=_next_data(GOODS))

    product = await _get_product(page)

    assert (product.product_id, product.name, product.price) == ("123", "린넨 셔츠", 29900)
    assert product.brand is None


@pytest.mark.parametrize(
    ("next_data", "message"),
    [
        (None, "__NEXT_DATA__를 찾지 못했습니다"),
        ("", "__NEXT_DATA__가 비어 있습니다"),
        ("{깨진 json", "구조가 예상과 다릅니다"),
        ({"props": {}}, "구조가 예상과 다릅니다"),
        (_next_data({"sno": 1, "name": "다른 상품"}), "상품 데이터를 찾지 못했습니다"),
    ],
)
async def test_product_reports_unreadable_next_data(next_data, message):
    with pytest.raises(ParseError, match=message):
        await _get_product(FakePage(next_data=next_data))


async def test_product_rejects_response_for_other_product():
    page = FakePage(api={"goods": _goods_api({"goods": {**GOODS, "sno": 999}})})

    with pytest.raises(ParseError, match="응답 ID"):
        await _get_product(page)


async def test_product_requires_name():
    page = FakePage(json_ld=[{**JSON_LD, "name": " "}])

    with pytest.raises(ParseError, match="필수 필드"):
        await _get_product(page)


@pytest.mark.parametrize(
    ("page", "message"),
    [
        (FakePage(status=403), "보안 확인"),
        (FakePage(title="보안 확인 중 | 에이블리"), "보안 확인"),
        (FakePage(status=404), "HTTP 404"),
        (FakePage(goto_timeout=True), "시간이 초과"),
    ],
)
async def test_product_reports_blocked_or_failed_page(page, message):
    with pytest.raises(ParseError, match=message):
        await _get_product(page)


async def test_product_ignores_review_summary_that_is_not_json():
    page = FakePage(
        api={
            "goods": _goods_api({"goods": GOODS}),
            "review": _review_api(json.JSONDecodeError("x", "", 0)),
        }
    )

    product = await _get_product(page)

    assert product.review_count is None


@pytest.mark.parametrize(
    "json_ld",
    [
        [[{"@type": "BreadcrumbList"}, JSON_LD]],
        [{"@context": "https://schema.org", "@graph": [{"@type": "WebPage"}, JSON_LD]}],
    ],
)
async def test_product_finds_json_ld_in_list_or_graph(json_ld):
    product = await _get_product(FakePage(json_ld=json_ld))

    assert product.name == "린넨 셔츠 (JSON-LD)"
    assert product.brand == "브랜드A"


async def test_product_reads_price_from_offer_list():
    offers = ["잘못된 항목", {"@type": "Offer", "price": 31900}]
    page = FakePage(json_ld=[{**JSON_LD, "offers": offers}])

    product = await _get_product(page)

    assert product.price == 31900

CONNECTION_RESET = (
    "Page.goto: net::ERR_CONNECTION_RESET at {url}\n"
    "Call log:\n"
    "  - navigating to \"{url}\", waiting until \"domcontentloaded\""
)


async def test_product_page_browser_error_is_parse_error_without_call_log():
    error = PlaywrightError(CONNECTION_RESET.format(url="https://m.a-bly.com/goods/123"))

    with pytest.raises(ParseError, match="페이지를 열지 못했습니다") as caught:
        await _get_product(FakePage(goto_error=error))

    message = str(caught.value)
    assert "net::ERR_CONNECTION_RESET" in message
    assert "\n" not in message
    assert caught.value.__cause__ is error
