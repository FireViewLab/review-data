"""오늘의집 수집기 테스트용 가짜 Playwright 페이지 (브라우저 없이 응답만 흉내 낸다)."""

import json
from contextlib import asynccontextmanager
from typing import Any

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from review_data.collectors.ohouse.collector import OhouseCollector


class FakeResponse:
    def __init__(self, status: int) -> None:
        self.status = status


class FakeLocator:
    def __init__(self, page: "FakePage", selector: str) -> None:
        self.page = page
        self.selector = selector

    async def count(self) -> int:
        return self.page.visible_link_count()

    async def evaluate_all(self, script: str) -> list[Any]:
        return list(self.page.cards)

    async def wait_for(self, state: str) -> None:
        if self.page.next_data is None:
            raise PlaywrightTimeoutError("no __NEXT_DATA__")

    async def text_content(self) -> str | None:
        return self.page.next_data


class FakePage:
    """검색 카드, __NEXT_DATA__, 리뷰 API 응답을 미리 정해 두는 페이지."""

    def __init__(
        self,
        *,
        status: int | None = 200,
        title: str = "",
        cards: list[Any] | None = None,
        visible_steps: list[int] | None = None,
        next_data: str | None = None,
        review_results: list[Any] | None = None,
        goto_timeout: bool = False,
        goto_error: Exception | None = None,
        selector_timeout: bool = False,
        title_timeout: bool = False,
    ) -> None:
        self.status = status
        self._title = title
        self.cards = cards or []
        # 스크롤할 때마다 보이는 상품 링크 수. 없으면 카드 수로 고정한다.
        self.visible_steps = visible_steps
        self.next_data = next_data
        self.review_results = list(review_results or [])
        self.goto_timeout = goto_timeout
        self.goto_error = goto_error
        self.selector_timeout = selector_timeout
        self.title_timeout = title_timeout
        self.visited: list[str] = []
        self.scrolls = 0
        self.review_args: list[dict[str, Any]] = []

    def visible_link_count(self) -> int:
        if self.visible_steps is None:
            return len(self.cards)
        return self.visible_steps[min(self.scrolls, len(self.visible_steps) - 1)]

    async def goto(self, url: str, wait_until: str) -> FakeResponse | None:
        self.visited.append(url)
        if self.goto_timeout:
            raise PlaywrightTimeoutError("goto timeout")
        if self.goto_error is not None:
            raise self.goto_error
        return None if self.status is None else FakeResponse(self.status)

    async def title(self) -> str:
        return self._title

    async def wait_for_selector(self, selector: str) -> None:
        if self.selector_timeout:
            raise PlaywrightTimeoutError("selector timeout")

    async def wait_for_function(self, script: str, arg: str, timeout: int) -> None:
        if self.title_timeout:
            raise PlaywrightTimeoutError("title timeout")

    async def wait_for_timeout(self, ms: int) -> None:
        return None

    def locator(self, selector: str) -> FakeLocator:
        return FakeLocator(self, selector)

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        if arg is None:
            self.scrolls += 1
            return None
        self.review_args.append(arg)
        return self.review_results.pop(0)


def make_collector(page: FakePage) -> OhouseCollector:
    collector = OhouseCollector()

    @asynccontextmanager
    async def fake_page():
        yield page

    async def noop(*args, **kwargs):
        return None

    collector.page = fake_page
    collector.polite_wait = noop
    return collector


def next_data(queries: Any) -> str:
    return json.dumps(
        {"props": {"pageProps": {"dehydratedState": {"queries": queries}}}},
        ensure_ascii=False,
    )


def product_query(production: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"state": {"data": {"production": production, **extra}}}
