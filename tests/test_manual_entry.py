"""쿠팡·옥션 수동 입력 도구의 입력 흐름과 저장."""

import pytest
from sqlalchemy import select

from review_data.collectors.auction import manual_entry as auction_entry
from review_data.collectors.coupang import manual_entry as coupang_entry
from review_data.core import manual_entry
from review_data.core.db.models import ProductRow, ReviewRow
from review_data.core.manual_entry import ManualEntry
from review_data.core.models import Review

ENTRY = ManualEntry(platform="auction", product_id_hint="URL 의 itemno 값")


class _Prompt:
    def __init__(self, answers: list[str | None]):
        self._answers = answers

    def ask(self):
        return self._answers.pop(0)


@pytest.fixture
def answer(monkeypatch):
    """questionary 대신 미리 정한 답을 차례로 돌려주고, 물어본 문구를 남긴다."""
    labels: list[str] = []

    def setup(*answers: str | None) -> list[str]:
        queue = list(answers)

        def text(label):
            labels.append(label)
            return _Prompt(queue)

        monkeypatch.setattr(manual_entry.questionary, "text", text)
        return labels

    return setup


def test_platform_modules_pass_their_own_platform():
    assert coupang_entry.ENTRY.platform == "coupang"
    assert auction_entry.ENTRY.platform == "auction"
    assert "itemno" in auction_entry.ENTRY.product_id_hint
    assert "/vp/products/" in coupang_entry.ENTRY.product_id_hint


def test_collect_products_builds_products_until_blank_id(answer):
    labels = answer(
        "B1", "상품 하나", "https://example.com/1",
        "", "", "12,900원", "", "", "1,234", "4.6",
        "",
    )  # fmt: skip

    products = manual_entry.collect_products(ENTRY)

    assert len(products) == 1
    product = products[0]
    assert (product.platform, product.product_id, product.name) == ("auction", "B1", "상품 하나")
    assert product.brand is None and product.seller is None
    assert product.price == 12900
    assert product.review_count == 1234
    assert product.rating == 4.6
    assert labels[0] == "product_id (URL 의 itemno 값)"


def test_collect_products_asks_again_for_required_field(answer, capsys):
    answer(
        "B1", "", "  ", "상품 하나", "https://example.com/1",
        "", "", "", "", "", "", "",
        "",
    )  # fmt: skip

    products = manual_entry.collect_products(ENTRY)

    assert products[0].name == "상품 하나"
    assert capsys.readouterr().out.count("필수 입력값입니다.") == 2


def test_collect_products_skips_rating_that_is_not_a_number(answer, capsys):
    answer(
        "B1", "상품 하나", "https://example.com/1",
        "", "", "", "", "", "", "네 개 반",
        "",
    )  # fmt: skip

    products = manual_entry.collect_products(ENTRY)

    assert products[0].rating is None
    assert "숫자가 아닙니다" in capsys.readouterr().out


def test_collect_reviews_drops_blank_image_urls(answer):
    answer(
        "B1",
        "r1", "좋아요", "https://img/1.jpg, ,https://img/2.jpg,", "5", "", "빨강", "3",
        "r2", "별로예요", "", "", "", "", "",
        "",
    )  # fmt: skip

    reviews = manual_entry.collect_reviews(ENTRY)

    assert [r.review_id for r in reviews] == ["r1", "r2"]
    assert all(r.product_id == "B1" and r.platform == "auction" for r in reviews)
    assert reviews[0].images == ["https://img/1.jpg", "https://img/2.jpg"]
    assert reviews[0].rating == 5.0
    assert reviews[0].option == "빨강"
    assert reviews[0].helpful_count == 3
    assert reviews[1].images == []
    assert reviews[1].rating is None


def test_main_rejects_unknown_kind(capsys):
    with pytest.raises(SystemExit) as exc:
        manual_entry.main(ENTRY, ["export"])

    assert exc.value.code == 1
    assert "collectors.auction.manual_entry <products|reviews>" in capsys.readouterr().out


def test_main_cancel_exits_without_saving(answer, monkeypatch, capsys):
    answer(None)
    saved = []
    monkeypatch.setattr(manual_entry, "save_products", lambda items: saved.append(items))

    with pytest.raises(SystemExit) as exc:
        manual_entry.main(ENTRY, ["products"])

    assert exc.value.code == 1
    assert saved == []
    assert "입력이 취소되었습니다." in capsys.readouterr().out


def test_main_does_not_save_when_nothing_entered(answer, monkeypatch, capsys):
    answer("")
    saved = []
    monkeypatch.setattr(manual_entry, "save_products", lambda items: saved.append(items))

    manual_entry.main(ENTRY, ["products"])

    assert saved == []
    assert "저장하지 않습니다" in capsys.readouterr().out


def test_main_saves_reviews_for_the_entered_product(answer, monkeypatch):
    answer("B1", "r1", "좋아요", "", "", "", "", "", "")
    calls = []

    async def fake_save(entry, product_id, reviews):
        calls.append((entry.platform, product_id, [r.review_id for r in reviews]))

    monkeypatch.setattr(manual_entry, "save_reviews", fake_save)

    manual_entry.main(ENTRY, ["reviews"])

    assert calls == [("auction", "B1", ["r1"])]


async def test_save_reviews_creates_missing_product_first(answer, session):
    answer("상품 하나", "https://example.com/1")
    reviews = [Review(platform="auction", product_id="B1", review_id="r1", content="좋아요")]

    await manual_entry.save_reviews(ENTRY, "B1", reviews)

    product = await session.scalar(
        select(ProductRow).where(ProductRow.platform == "auction", ProductRow.product_id == "B1")
    )
    assert product is not None
    assert product.name == "상품 하나"
    assert product.reviews_last_collected_at is not None
    review_ids = (
        await session.scalars(select(ReviewRow.review_id).where(ReviewRow.platform == "auction"))
    ).all()
    assert review_ids == ["r1"]
