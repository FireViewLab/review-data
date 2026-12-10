"""네이버 수집기 테스트용 가짜 Playwright 페이지 (브라우저 없이 응답만 흉내 낸다).

상품 페이지를 열면 페이지가 스스로 보내는 요청의 응답을, 리뷰 탭을 누르면 리뷰 목록 응답을,
화면을 내리면 관련 상품 응답을 차례로 처리기에 넘긴다.
"""

from contextlib import asynccontextmanager
from typing import Any

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from review_data.collectors.naver.collector import NaverCollector

PRODUCT_API = "https://brand.naver.com/n/v2/channels/2sWDwlB4wqRisSBxpyXQW/products/6000252751"
REVIEW_API = "https://brand.naver.com/n/v1/contents/reviews/query-pages"
GROUP_REVIEW_API = "https://brand.naver.com/n/v1/contents/reviews/group-products/query-pages"
RELATED_API = "https://brand.naver.com/n/v2/channels/2sWDwlB4wqRisSBxpyXQW/simple-products"


class NotJson:
    """본문이 JSON 이 아닌 응답."""


class FakeResponse:
    def __init__(self, url: str, payload: Any = None, *, status: int = 200) -> None:
        self.url = url
        self.status = status
        self.ok = 200 <= status < 300
        self._payload = payload

    async def json(self) -> Any:
        if isinstance(self._payload, NotJson):
            raise ValueError("not json")
        return self._payload


class FakeTab:
    def __init__(self, page: "FakePage", visible: bool) -> None:
        self.page = page
        self.visible = visible

    @property
    def first(self) -> "FakeTab":
        return self

    def locator(self, selector: str) -> "FakeTab":
        return self

    def filter(self, **kwargs: Any) -> "FakeTab":
        return self

    async def wait_for(self, state: str, timeout: int) -> None:
        if not self.visible:
            raise PlaywrightTimeoutError("no review tab")

    async def count(self) -> int:
        return 1 if self.visible else 0

    async def scroll_into_view_if_needed(self) -> None:
        return None

    async def click(self, force: bool = False) -> None:
        self.page.tab_clicks += 1
        await self.page.emit(self.page.on_tab)


class FakeMouse:
    def __init__(self, page: "FakePage") -> None:
        self.page = page

    async def wheel(self, x: int, y: int) -> None:
        self.page.scrolls += 1
        if self.page.scrolls == 1:
            await self.page.emit(self.page.on_scroll)


class FakePage:
    def __init__(
        self,
        *,
        status: int | None = 200,
        html: str = "<html></html>",
        final_url: str = "https://brand.naver.com/zinus/products/6000252751",
        on_open: list[FakeResponse] | None = None,
        on_tab: list[FakeResponse] | None = None,
        on_scroll: list[FakeResponse] | None = None,
        review_tab: bool = True,
        goto_timeout: bool = False,
        goto_error: Exception | None = None,
    ) -> None:
        self.status = status
        self.html = html
        self.url = final_url
        self.on_open = on_open or []
        self.on_tab = on_tab or []
        self.on_scroll = on_scroll or []
        self.review_tab = review_tab
        self.goto_timeout = goto_timeout
        self.goto_error = goto_error
        self.handlers: list[Any] = []
        self.visited: list[str] = []
        self.tab_clicks = 0
        self.scrolls = 0
        self.mouse = FakeMouse(self)

    def on(self, event: str, handler: Any) -> None:
        assert event == "response"
        self.handlers.append(handler)

    async def emit(self, responses: list[FakeResponse]) -> None:
        for response in responses:
            for handler in self.handlers:
                await handler(response)

    async def goto(self, url: str, wait_until: str) -> Any:
        self.visited.append(url)
        if self.goto_timeout:
            raise PlaywrightTimeoutError("goto timeout")
        if self.goto_error is not None:
            raise self.goto_error
        await self.emit(self.on_open)
        if self.status is None:
            return None
        return type("Navigation", (), {"status": self.status})()

    async def content(self) -> str:
        return self.html

    def get_by_text(self, text: Any, exact: bool = False) -> FakeTab:
        return FakeTab(self, self.review_tab)

    def locator(self, selector: str) -> FakeTab:
        return FakeTab(self, self.review_tab)

    async def wait_for_timeout(self, ms: int) -> None:
        return None


def collector_with_pages(monkeypatch, *pages: FakePage) -> NaverCollector:
    """방문할 때마다 주어진 가짜 페이지를 차례로 여는 수집기."""
    from review_data.collectors.naver import collector as module

    # 응답이 오지 않는 경우를 기다리는 시간을 줄인다.
    monkeypatch.setattr(module, "RESPONSE_TIMEOUT_SECONDS", 0.01)
    collector = NaverCollector()
    queue = list(pages)

    @asynccontextmanager
    async def page():
        yield queue.pop(0)

    monkeypatch.setattr(collector, "page", page)
    return collector
