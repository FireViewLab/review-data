"""플랫폼 원본 리뷰 응답을 저장 가능한 형태로 정리한다.

원본에는 구매 인증·재구매·체험단 여부처럼 표준 필드에 없는 정보가 들어 있다. 학습·검수에
쓰려고 남기되, 작성자를 다시 찾을 수 있는 값(닉네임·작성자 ID·회원 번호·프로필)은 저장하지
않는다. 작성자 반복은 author 컬럼과 별도 해시로만 본다.
"""

import json
import re
from typing import Any

# 키 이름에 이 조각이 들어가면 값 전체(하위 객체 포함)를 버린다.
_IDENTITY_KEY = re.compile(
    r"nick|writer|reviewer|owner|member|profile|user|author|email|phone|mobile|birth|address|^ip$|account|order_?(no|id|num)"
    r"|buyer|customer|login|^uid$|^mbr|cust_?(no|id)",
    re.IGNORECASE,
)

# 리뷰 본문이 아닌 자유 글(판매자 답글·댓글 본문). 고객 이름을 부르는 경우가 있어 버린다.
# 답글 번호·작성 시각은 남으므로 답글이 있었는지는 알 수 있다.
_FREE_TEXT_KEY = re.compile(
    r"^(contents?|(unescape)?comment_?content|reply_?content|answer)$", re.I
)

# 다른 문자열 값 안의 연락처는 가린다. 이미지 경로·상품번호의 숫자열과 헷갈리지 않게 휴대폰 번호는
# 구분자가 있는 꼴만 본다.
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<!\d)01[016789][-. ]\d{3,4}[-. ]\d{4}(?!\d)")

# 저장 상한. 이보다 크면 비정상 응답으로 보고 남기지 않는다.
MAX_BYTES = 32_000


def _clean(value: Any, content: str) -> Any:
    if isinstance(value, dict):
        return {
            k: _clean(v, content)
            for k, v in value.items()
            if not _IDENTITY_KEY.search(str(k))
            and not _FREE_TEXT_KEY.match(str(k))
            and not (isinstance(v, str) and v.strip() == content)
        }
    if isinstance(value, list):
        return [
            _clean(v, content) for v in value if not (isinstance(v, str) and v.strip() == content)
        ]
    if isinstance(value, str):
        return _PHONE.sub("[phone]", _EMAIL.sub("[email]", value.replace("\x00", "")))
    return value


def sanitize(payload: Any, content: str) -> dict | None:
    """식별 키와 본문 중복을 뺀 원본을 돌려준다. 저장할 수 없으면 None."""
    if not isinstance(payload, dict):
        return None
    cleaned = _clean(payload, content.strip())
    if not cleaned:
        return None
    try:
        size = len(json.dumps(cleaned, ensure_ascii=False, default=str).encode())
    except (TypeError, ValueError):
        return None
    return cleaned if size <= MAX_BYTES else None


# HTML 리뷰에서 배지로 볼 짧은 문구의 최대 길이. 이보다 길면 본문·답글일 수 있어 남기지 않는다.
LABEL_MAX_CHARS = 20


def from_html(element: Any, content: str, skip: str) -> dict | None:
    """HTML 리뷰 요소의 data 속성과 짧은 표시 문구(구매 확정·한달 사용 같은 배지)를 남긴다.

    HTML 수집기에는 원본 객체가 없어 이것을 원본으로 저장한다. skip 은 작성자 영역 CSS
    선택자로, 그 안의 문구는 식별 정보라 뺀다.
    """
    skipped = set()
    for area in element.select(skip):
        skipped.add(id(area))
        skipped.update(id(tag) for tag in area.find_all(True))
    attrs = {k: v for k, v in element.attrs.items() if k.startswith("data-")}
    labels: list[str] = []
    for tag in element.select("em, span, strong, i, b"):
        if id(tag) in skipped:
            continue
        text = tag.get_text(" ", strip=True)
        if text and len(text) <= LABEL_MAX_CHARS and text not in labels:
            labels.append(text)
    payload = sanitize({"attributes": attrs, "labels": labels}, content)
    # 식별 키를 빼고 나니 남은 것이 없으면 저장하지 않는다.
    if payload is None or not any(payload.values()):
        return None
    return payload
