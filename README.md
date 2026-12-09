# review-data

커머스 플랫폼의 상품·리뷰를 수집해 PostgreSQL 에 저장하고, 조회 API 로 제공하는 Data 서버입니다.

전체 구조에서의 위치: **Flutter → Spring(BFF) → review-data → AI 분석**. 이 저장소는 상품·리뷰 원본 데이터의 소유자이며, Spring 은 화면 조합만, AI 는 분석만 담당합니다.

## 수집 방식

요청이 크롤링을 기다리지 않습니다.

1. DB 에 데이터가 있고 TTL 이내면 **즉시 반환**합니다 (`fresh`).
2. TTL 이 지났으면 수집 job 을 만들고, **마지막 정상 데이터를 함께 반환**합니다 (`stale`).
3. 데이터가 아예 없으면 job 만 만들고 `202` 를 반환합니다 (`queued`).
4. 워커가 job 을 가져가 크롤링하고 DB 를 갱신합니다.

/status 에서 수집을 멈춘 동안에는 저장된 상품을 조회해도 job 을 만들지 않고 저장 데이터만 돌려줍니다(`job: null`). 처음 보는 상품은 job 을 만들어 두고, 재개되면 바로 수집합니다.

신선도는 상품과 리뷰를 따로 판단합니다(기본 상품 24h, 리뷰 6h). 상품만 성공하고 리뷰 수집이 실패했다면 다음 조회에서 다시 수집 대상이 됩니다.

## 담당

| 담당자 | 플랫폼 | 폴더 | 상태 |
|---|---|---|---|
| 김동환 | 에이블리 | `collectors/ably` | 구현됨 · 검색에 네이버 웹 검색 API 키 필요 |
| 김동환 | 오늘의집 | `collectors/ohouse` | 구현됨 |
| 김하연 | 마켓컬리 | `collectors/kurly` | 구현됨 |
| 김하연 | G마켓 | `collectors/gmarket` | 구현됨 · Cloudflare 차단 시 수집 불가 |
| 남정현 | 옥션 | `collectors/auction` | 구현됨 · Cloudflare 차단 시 수집 불가 |
| 남정현 | 무신사 | `collectors/musinsa` | 구현됨 · 상품 상세 Cloudflare 차단으로 수집 불가 |
| 남정현 | 쿠팡 | `collectors/coupang` | 검색은 파트너스 API 키 필요 · 상세·리뷰 차단 |
| 정빈 | 11번가 | `collectors/elevenst` | 구현됨 |
| 정빈 | 올리브영 | `collectors/oliveyoung` | 구현됨 |
| 정빈 | 네이버 | `collectors/naver` | 브랜드스토어 상품·리뷰 구현됨 · 검색 미지원 |

구현 여부는 `crawler list` 로 확인할 수 있습니다. `collector.py` 가 비어 있으면 '아직 작업 전' 으로 보고 조용히 건너뜁니다.

에이블리 검색은 자체 검색 페이지가 차단돼 네이버 웹 검색의 에이블리 상품 색인을 사용합니다.
`NAVER_CLIENT_ID`와 `NAVER_CLIENT_SECRET`이 필요하며, 결과와 순위는 에이블리 자체 검색과
다릅니다. 상품 상세와 공개 요약 리뷰는 에이블리 페이지에서 수집합니다.
캡차나 플랫폼의 접근 차단이 확인되면 우회하지 않고 수집 오류로 반환합니다.

쿠팡 검색은 공식 쿠팡 파트너스 Open API를 사용하며 `COUPANG_PARTNERS_ACCESS_KEY`와
`COUPANG_PARTNERS_SECRET_KEY`가 필요합니다. 결과는 최대 10개이고 평점·리뷰 수는 없습니다.
상품 상세·리뷰 페이지는 차단돼 수집 오류로 반환합니다([검증 기록](docs/projects/review-data/validation/2026-10-16-coupang-access.md)).

자동 수집이 막힌 쿠팡·옥션은 브라우저로 본 값을 손으로 넣는 수동 입력 도구가 있습니다.
`python -m review_data.collectors.<coupang|auction>.manual_entry <products|reviews>`로 실행하고,
입력값은 Product/Review 스키마로 검증해 다른 수집과 같은 테이블에 저장합니다. 리뷰를 넣을 상품이
DB에 없으면 상품명·URL만 먼저 받아 상품을 만들고, 저장 뒤 분석 대기열에 올립니다.
이미지 URL은 쉼표로 나누며 빈 항목은 버립니다.

11번가 상품 상세의 리뷰 수·평점은 상품 페이지 JSON-LD의 `aggregateRating`에서 읽습니다.
리뷰가 없는 상품은 리뷰 수 0, 평점 없음으로 저장합니다. 이 리뷰 수는 화면에 표시된 전체
건수라 본문 없는 리뷰도 포함하므로, 저장된 리뷰 수와 정확히 같지 않을 수 있습니다.
판매 중지 안내(`alert` 뒤 `history.back()`)만 오는 상품과 성인 인증 로그인 화면으로 넘어가는
상품은 상품 없음으로 분류해 하루 뒤에 다시 시도합니다. 2026-12-08 운영 로그의 하루 11번가 상품 실패
139건 중 표본으로 확인한 상품은 모두 이 두 경우였습니다. 플랫폼 전체를 멈추는 차단으로는 보지 않습니다.
T다이렉트 휴대폰·스마트워치 상품 페이지는 JSON-LD가 없어서 `app.init({...})` 인자의
`productFromOM`에서 상품명·가격·대표 이미지·리뷰 수·평점을 읽습니다. 2026-12-09 확인한 남은
상품 실패(`상품 정보를 찾지 못했습니다`) 6건이 모두 이 경우였습니다.

2026-10-07 운영 검증에서 에이블리 검색은 정상 응답했지만 테스트한 상품 상세는
보안 화면으로 차단됐습니다. 검색 성공을 상품·리뷰 수집 성공으로 보지 않습니다.
옥션·G마켓은 로컬과 GCP 모두 테스트 상품 상세가 HTTP 403으로 차단됐습니다.
무신사는 2026-11-17 이후 운영 수집이 모두 상품 상세 HTTP 403으로 실패합니다. 2026-12-08
확인에서 검색은 로컬·GCP 모두 정상이고, 상품 상세는 둘 다 403, 리뷰 API는 GCP에서만 403이었습니다.
검증 결과와 후속 작업은 [로드맵](docs/projects/review-data/roadmap.md)을 참고합니다.

## 시작하기

```bash
git clone https://github.com/FireViewLab/review-data.git
cd review-data

python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate

pip install -e ".[dev]"
playwright install chromium     # 최초 1회, 몇 분 걸립니다
cp .env.example .env
```

PostgreSQL 을 띄우고 스키마를 적용합니다. 접속 정보는 `.env` 의 `DATABASE_URL` 로 바꿀 수 있습니다.

```bash
docker run -d --name review-data-pg \
  -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=review_data \
  -p 5432:5432 postgres:16-alpine

alembic upgrade head            # 테이블 생성
crawler list                    # 등록된 collector 확인
```

## 명령어

```bash
crawler list                              # 등록된 collector 목록
crawler collect                           # 대화형으로 플랫폼 선택 후 상품 수집
crawler collect -k 텀블러 -n 30            # 키워드/개수 직접 지정
crawler reviews elevenst 123456 -n 100    # 특정 상품의 리뷰 수집
crawler worker                            # 수집 job 을 처리하는 워커 (Ctrl+C 로 종료)
crawler worker --once                     # job 하나만 처리하고 종료
crawler scheduler                         # 낡은 상품을 주기적으로 다시 예약 (워커와 함께 실행)
crawler scheduler --once                  # 한 번만 예약하고 종료
crawler seed                              # 기본 키워드 상품 저장·직접 지정 상품 예약
crawler seed --dry-run                    # 요청·저장 없이 실행 계획 확인
crawler serve                             # API 서버 (localhost:8000/docs)
```

스케줄러는 DB 에 있는 상품 중 낡은 것(상품 24시간, 리뷰 6시간)을 찾아 수집 job 을 만듭니다. 조회가 없어도 데이터가 최신으로 유지됩니다. 대기 중인 job 이 20개를 넘으면 더 만들지 않고, 수집이 실패한 상품은 6시간 뒤에 다시 시도합니다. 플랫폼 전체가 차단돼 있으면 `SCHEDULE_EXCLUDED_PLATFORMS` 로 스케줄 대상에서 뺍니다. 기본 설정(5분마다 최대 20건)으로는 시간당 약 240건까지 예약하므로, 상품이 많아지면 주기와 상한을 조정해야 합니다.

`collect` 와 `reviews` 는 직접 수집해 바로 저장합니다. API 가 만든 job 을 처리하려면 `crawler worker` 를 띄워야 합니다 — 워커가 없으면 job 이 `pending` 으로 쌓이기만 합니다.

## API

```
GET /api/v1/{platform}/products/{product_id}    상품 + 리뷰 조회 (fresh / stale / queued)
GET /api/v1/jobs/{job_id}                       수집 job 상태 조회
```

`INTERNAL_TOKEN`을 설정하면 모든 API 호출에 같은 값의 `X-Internal-Token` 헤더가
필요합니다. 값을 비우면 로컬 개발을 위해 인증을 검사하지 않으며, `/health`와 API 문서
경로는 항상 인증 없이 접근할 수 있습니다. Swagger의 Authorize 버튼에도 토큰을 넣을 수 있습니다.

리뷰 목록은 cursor 페이지네이션을 씁니다 (`?cursor=...&limit=20`).

응답은 `status` 로 구분합니다.

```json
{ "status": "stale",
  "product": { "platform": "elevenst", "product_id": "123456", "name": "..." },
  "reviews": { "items": [], "next_cursor": null },
  "job":     { "id": 7, "status": "pending", "product_status": "pending", "review_status": "pending" } }
```

오류는 엔드포인트와 무관하게 같은 형식입니다. `detail` 에는 원인이 들어가고, 없으면 `null` 입니다.

```json
{ "error": { "code": "INVALID_CURSOR",
             "message": "cursor 값이 올바르지 않습니다.",
             "detail": "Expecting value: line 1 column 1 (char 0)" } }
```

`code` 는 `NOT_FOUND` · `INVALID_CURSOR` · `VALIDATION_ERROR` · `BAD_REQUEST` · `UNAUTHORIZED` · `FORBIDDEN` · `NOT_SUPPORTED` · `INTERNAL_ERROR` 중 하나입니다.

## Docker 로 실행

Python·Chromium·Postgres 를 따로 설치하지 않고 한 번에 띄웁니다. API 는 `localhost:8000/docs`.

```bash
cp .env.example .env
docker compose up --build       # Postgres → 마이그레이션 → API + 워커
docker compose run --rm worker sh -c "Xvfb :99 -screen 0 1280x800x24 -nolisten tcp & exec crawler seed"  # 기본 수집 대상 넣기
docker compose logs -f worker   # 수집 진행 상황
docker compose down             # 종료 (데이터는 볼륨에 남음, 지우려면 -v)
```

## 배포

`main` 에 머지되면 GitHub Actions 가 이미지를 GHCR 에 올리고 GCP VM 에서 새 이미지로 교체합니다. PR 에서는 테스트와 이미지 빌드만 확인합니다.

배포 때 `docker-compose.yml`, `Caddyfile`, `scripts/db-backup.sh`, `scripts/db-restore-check.sh` 도 서버 `~/review-data` 에 같은 경로로 다시 올립니다. 서버 cron 이 부르는 스크립트를 `scripts/`에 새로 넣으면 deploy 워크플로 scp 대상에도 추가합니다(빠지면 테스트가 실패합니다). `.env`와 `logs/`는 서버에만 있습니다.

서버 최초 1회 준비:

1. VM 에 Docker 설치, `~/review-data/.env` 작성 (`POSTGRES_PASSWORD`, `INTERNAL_TOKEN` 은 반드시 바꿀 것)
2. HTTPS 를 쓰려면 `.env` 에 `COMPOSE_PROFILES=proxy`, `DATA_DOMAIN=<도메인>` 추가, 도메인 A 레코드를 VM IP 로, 방화벽은 80·443 허용
3. 저장소 Secrets 에 `GCP_VM_HOST`, `GCP_VM_USER`, `GCP_VM_SSH_KEY` 등록

API 는 서버 안(127.0.0.1:8000)에만 열리고, 외부 요청은 Caddy 가 HTTPS 로 받아 넘깁니다. 인증서 발급·갱신은 자동입니다.

배포 뒤 확인:

```bash
cd ~/review-data
docker compose ps                                        # api, worker, analysis-worker 가 running/healthy
docker compose exec -T analysis-worker crawler ops-check # 문제가 없으면 종료 코드 0
```

`/status` AI 분석 탭에서 v4 서비스 상태와 분석 대기열이 줄어드는지 본다. 마이그레이션이 있는 릴리스는
`docker compose exec -T api alembic current`로 head 인지 확인한다.

문제가 생기면 서버에서 이전 커밋 이미지로 되돌립니다.

```bash
cd ~/review-data
IMAGE=ghcr.io/fireviewlab/review-data:<이전 커밋 해시> docker compose up -d --no-build
```

v4 서비스가 이상하면 분석 요청만 멈춘다. 대기열과 저장된 결과는 그대로 남고, 다시 시작하면 이어서 처리한다.
`/status`에 로그인해 운영 제어 버튼을 쓰거나 같은 인증으로 `POST /api/pipeline/analysis/pause`(`resume`)를 부른다. 수집도 같은 방식으로
`/api/pipeline/collection/pause`로 멈춘다.

## 테스트

```bash
pytest                          # DB 가 없으면 통합 테스트는 자동으로 skip 됩니다
```

DB 가 필요한 테스트까지 돌리려면 위 Postgres 컨테이너를 띄운 상태여야 합니다.
테스트는 `DATABASE_URL`의 DB 이름에 `_test`를 붙인 별도 DB를 만들어 쓰고, `TEST_DATABASE_URL`로 직접 지정할 수도 있습니다.
DB 가 없으면 `engine` fixture를 쓰는 테스트가 "로컬 Postgres에 연결할 수 없어" 사유로 skip 되고 실패는 없어야 합니다.
CI 는 Postgres 를 띄우고 skip 이 하나라도 있으면 실패로 봅니다. 그래서 DB 가 필요한 새 테스트는 `engine`(또는 `session`·`session_factory`) fixture를 받아야 합니다.

## 구조

```
api/          엔드포인트, 앱 조립, 공통 오류 형식
core/service  TTL 판단, job 생성, 응답 조립
core/db       ORM 모델, repository(upsert · job claim/lease), 마이그레이션
worker/       job claim → 수집 → 저장 → 완료 기록
collectors/   플랫폼별 수집기
```

## collector 만들기

자기 폴더의 `collector.py` 를 채우면 됩니다. **등록 절차는 없습니다** — `collectors/` 아래 폴더를 자동으로 스캔하므로, 공용 파일을 건드릴 일이 없고 머지 충돌도 나지 않습니다.

지켜야 할 것은 세 가지뿐입니다.

1. `BaseCollector`(또는 `BrowserCollector`) 상속
2. `platform` 값 = **폴더명과 동일하게** (다르면 실행 시 에러로 알려줍니다)
3. 메서드 3개 시그니처 유지

이 외에는 자유입니다. 파일을 몇 개로 나누든, 파서를 분리하든, 상수를 어디에 두든 상관없습니다.

### 최소 예시

```python
from review_data.core.base import BaseCollector
from review_data.core.exceptions import NotSupportedError
from review_data.core.models import Product, Review


class KurlyCollector(BaseCollector):
    platform = "kurly"      # 폴더명과 동일해야 합니다
    label = "마켓컬리"        # CLI 목록에 표시될 이름

    # 인증 정보가 필요한 경우에만 (Settings 의 속성명)
    # required_settings = ("kurly_api_key",)

    async def search_products(self, keyword: str, limit: int = 20) -> list[Product]:
        response = await self.client.get(
            "https://api.example.com/search",
            params={"q": keyword, "limit": limit},
        )
        response.raise_for_status()

        return [
            Product(
                platform=self.platform,
                product_id=str(item["no"]),
                name=item["name"],
                url=item["link"],
                price=item.get("price"),
            )
            for item in response.json()["items"]
        ]

    async def get_product(self, product_id: str) -> Product:
        raise NotSupportedError(f"{self.platform}: 미구현")

    async def get_reviews(self, product_id: str, limit: int = 50) -> list[Review]:
        raise NotSupportedError(f"{self.platform}: 미구현")
```

### JS 렌더링이 필요한 경우

`BrowserCollector` 를 상속하면 Playwright 를 쓸 수 있습니다. `self.client`(httpx)도 그대로 사용 가능하므로, 상품은 API·리뷰는 렌더링 같은 혼합 방식도 됩니다.

```python
from review_data.core.browser import BrowserCollector


class MusinsaCollector(BrowserCollector):
    platform = "musinsa"
    label = "무신사"

    async def get_reviews(self, product_id: str, limit: int = 50) -> list[Review]:
        async with self.page() as page:
            await page.goto(f"https://www.musinsa.com/products/{product_id}")
            await page.wait_for_selector(".review-list")
            html = await page.content()
        ...
```

브라우저는 collector 당 1개만 띄우고 재사용합니다. 페이지가 필요할 때마다 `self.page()` 컨텍스트를 쓰면 블록을 벗어날 때 자동으로 닫힙니다.

브라우저 기반 collector 는 수집마다 Chromium 을 띄우므로, 워커에서 동시 실행 수를 따로 제한합니다(기본 1건). 설정값은 `core/settings.py` 의 `max_concurrent_browser_jobs_per_platform` 입니다.

### 저장된 리뷰 분석

수집 워커는 리뷰 저장과 분석 작업 예약을 같은 트랜잭션으로 처리한다.
독립 `analysis-worker`가 저장된 입력을 AI 서버의 v4 분석 서비스(`POST /v4/analyze`)에 보낸다.
응답의 리뷰 식별자·값 범위·모델과 정책 버전을 확인한 뒤 결과 저장과 완료를 함께 커밋한다.
입력이 바뀐 분석 결과는 `stale`로 처리하고 조회 결과에 포함하지 않는다.

- 상품 조회의 `analysis`와 `GET /api/v1/{platform}/products/{product_id}/analysis`로 상태와 결과를 조회한다. 결과에는 v4 필드만 담긴다.
- 결과 조회의 `limit`·`cursor`는 리뷰 페이지와 같으며 `review_count`는 입력 전체 건수다.
- `GET /api/v1/analysis-jobs/{job_id}`로 작업 상태를 조회한다. 조회 API에는 `X-Internal-Token`이 필요하다.
- 본문이 빈 리뷰는 v4가 판단하지 않아 결과가 없다. 값 없음은 `null`이며 0점과 구분한다.

#### Data↔AI 계약 v2.1

예시는 `tests/fixtures/v4_contract.json`이고 AI 서버 저장소도 같은 파일로 테스트한다.

| 항목 | 내용 |
|---|---|
| 요청 | `POST /v4/analyze`, `X-Internal-Token` 필요. `{platform, product_id, reviews: [{review_id, content}]}`, 최대 500건, `review_id` 중복 불가. 본문이 빈 리뷰는 보내지 않는다 |
| 응답 | `{platform, product_id, model_version, policy_version, results: [{review_id, text_probability, text_score, policy_index, level}]}`. 리뷰 식별자는 요청과 같아야 한다 |
| 등급 | `level`은 `policy_index` 구간에서 정한다. SAFE 70~100, WARN 40~69, DANGER 0~39 |
| 점수 | `text_score = round((1 - text_probability) * 100)`. 반올림 차이로 1점까지 허용한다 |
| 상태 확인 | `GET /health`(토큰 없음): `{status, model_version, policy_version}` |
| 오류 | 401·403·404·408·429·5xx·연결 실패·시간 초과는 다시 보낸다. 422는 다시 보내지 않는다 |

Data는 계약에 맞지 않는 응답을 저장하지 않고 응답 검증 실패로 기록한다.

기본 `AI_ANALYSIS_ENABLED=false`다. 서버 `.env`에 `V4_ANALYZE_URL`(예: `https://ai.re-view.kr/v4/analyze`),
`V4_INTERNAL_TOKEN`, `AI_MODEL_VERSION=ptext-koelectra-v4.0`·`AI_POLICY_VERSION=text-first-v1`을 설정하고
`AI_ANALYSIS_ENABLED=true`로 전환한다. AI 서버가 CPU라 `ANALYSIS_CONCURRENCY=1`, `V4_TIMEOUT_SECONDS=300`으로 둔다.
토큰은 채팅·로그에 출력하지 않는다. 설정 변경 후 다음과 같이 적용한다.

```sh
docker compose up -d --no-build --no-deps --force-recreate api worker analysis-worker analysis-worker-2
docker compose exec -T analysis-worker crawler analysis-backfill
```

`analysis-backfill`은 기존 상품의 저장 리뷰를 예약하며 같은 입력·버전은 재사용한다.
같은 입력도 다시 분석하려면 `--force`를 명시한다. 버전 변경은 기존 결과를 stale로 처리한다.
500건 이하는 저장된 리뷰 전체를 분석한다. 초과하면 별점 분포에 비례해 최대500건을
선택하고 최고·최저 별점 및 별점 미제공 구간도 포함한다. 같은 입력은 같은 표본을 선택한다.
분석 응답의 `sampled`·`source_review_count`·`sampling`으로 표본 여부와 원본 분포를
표시하며 `review_count`는 실제 분석 건수다. 비선택 리뷰의 점수는 반환하지 않는다. 세부 정책은
[대표 표본 정책](docs/projects/review-data/specs/2026-10-07-analysis-sampling.md)을 따른다.

v4 호출이 시간 초과·연결 실패·401·403·404·408·429·5xx로 끝나면 다시 시도한다. 작업당 시도는 최대 3번이다.
간격은 30초부터 두 배씩 늘려 최대 5분이다. 422와 응답 검증 실패(리뷰 식별자·값 범위·버전 불일치)는
다시 보내지 않고 실패로 남긴다. 처리 중 워커가 죽으면 lease가 끝난 작업을 다른 워커가 회수하고,
결과는 한 번만 저장된다. 오류에는 원본 입력·토큰을 기록하지 않는다.

### 검색 상품 등록·분석 목록

`GET /{platform}/search?keyword=...&limit=20`은 검색 결과의 새 상품을 등록하고
큐 상한 안에서 수집을 예약한다. 상한 밖의 상품도 등록해 스케줄러가 이어서 처리한다.
기존 상세는 검색 결과로 덮지 않으며 플랫폼 제외·실패 대기를 유지한다.

`GET /api/v1/catalog?limit=100&cursor=...`은 내부 토큰을 요구하고 등록 상품과
최신 분석 상태·실제 평균 RTI·표본 범위를 페이지로 제공한다. NULL은 평균에서 제외하고
0은 포함하며 미완료·stale 점수는 제공하지 않는다. Spring은 이를 주기적으로 동기화한다.

[카탈로그 연결](docs/projects/review-data/specs/2026-10-09-analysis-catalog.md)과
[리뷰 전송·분포 기준](docs/projects/review-data/specs/2026-10-09-review-analysis-selection.md)을 참고한다.

### 리뷰 중복과 목록 노출

같은 상품의 본문·작성자·작성일·별점·옵션·이미지가 완전히 같으면 조회와 분석에서 대표 리뷰 하나만 사용한다. 작성자나 작성일이 없으면 합치지 않는다. 원본 행·원본 ID·과거 분석 결과는 보존한다. 리뷰 없는 상품은 카탈로그와 검색 응답에서 제외하지만 수집 예약은 유지한다.

워커는 HTTP 상품당 기본200건, 브라우저 상품당50건을 요청한다. REVIEW_COLLECT_LIMIT/BROWSER_REVIEW_COLLECT_LIMIT로 각각1~1000건을 설정하고 AI 분석은 기존500건 상한을 유지한다. [중복·노출·수집 정책](docs/projects/review-data/specs/2026-10-09-review-deduplication.md)을 참고한다.

### Data 독립 발굴·운영 상태

DISCOVERY_ENABLED=true이면 Data scheduler가4개 HTTP 플랫폼의64개 키워드를30분마다 순환하고 검색 깊이를20~100개로 확대한다. 재시작 복구와 수집/AI 큐 backpressure를 적용한다. `crawler status`는 대기·진행·만료 lease·최신 실패·리뷰0건 원인을 JSON으로 출력한다. [운영 정책](docs/projects/review-data/specs/2026-10-09-discovery-operations.md)을 참고한다.

### DB 백업과 복원 확인

서버의 `review-data` 폴더에서 실행한다. 보관 위치는 기본값이 없어 둘 중 하나를 꼭 지정한다.

```bash
# 로컬 폴더(최신 BACKUP_KEEP개만 남김, 기본 7)
BACKUP_DIR=/mnt/backup scripts/db-backup.sh
# 서버 디스크에 남기지 않고 바로 업로드
BACKUP_STREAM_CMD='gcloud storage cp - gs://<버킷>/{name}' scripts/db-backup.sh
```

백업은 `pg_dump` custom 형식이고, 로컬 폴더 방식은 `pg_restore --list`로 읽어 본 뒤에만 남긴다. 마지막 줄에 `status=ok mode=… name=… bytes=… sha256=…`을 남긴다.

복원 확인은 DB 크기(약 26GB) 이상의 빈 디스크가 있는 다른 머신에서 한다. 임시 Postgres 컨테이너에 복원하고 마이그레이션 버전과 주요 테이블 행 수를 출력한 뒤 컨테이너를 지운다.

```bash
EXPECT_REVISION=$(alembic heads | cut -d' ' -f1) scripts/db-restore-check.sh review_data-<UTC시각>.dump
```
### 장애 점검

`crawler ops-check`는 분석 대기열 정체(가장 오래 기다린 작업, 최근 완료 없음), 최근 30분 AI 응답 시간 초과, v4 서비스 응답, 백업 나이(`--backup-dir`나 `--backup-log`를 줄 때)를 점검한다. 문제가 있으면 JSON을 출력하고 종료 코드 1로 끝나므로 cron이나 알림 도구에 그대로 연결한다. 운영자가 분석을 멈춘 동안에는 대기열 경고 대신 `analysis_paused`만 알린다. 기준은 `--oldest-queued-minutes`(120), `--stall-minutes`(30), `--timeouts`(10), `--backup-hours`(26)로 바꾼다.

백업 나이는 둘 중 한 방법으로 잰다. `--backup-dir`는 로컬 폴더 방식 백업 파일 이름의 시각을 보고, `--backup-log`는 `scripts/db-backup.sh` 결과 로그(`logs/db-backup.log`)의 마지막 `status=ok` 줄에 있는 파일 이름 시각을 본다. 스트림 방식은 서버에 파일이 남지 않으므로 `--backup-log`를 쓴다. 점검은 컨테이너 안에서 돌고 로그는 서버에 있으므로 `-`를 주고 표준입력으로 넘긴다. 로그가 없거나 성공 줄이 없으면 `backup_age` 경고가 난다.

```bash
docker compose exec -T analysis-worker crawler ops-check --backup-log - < logs/db-backup.log
```

서버 cron은 10분마다 이 출력을 `logs/ops-check.last`에 남기고, API 컨테이너는 `logs/`를 읽기 전용으로 붙여 `/status` 개요 경고에 보여 준다(경로는 `OPS_CHECK_RESULT_PATH`). 화면에는 경고 문구만 싣고 판정 값은 싣지 않는다. 파일이 30분 넘게 바뀌지 않았거나 결과 줄이 없으면 그것도 경고로 보이고, 파일이 없으면(로컬 실행) 아무것도 보이지 않는다. `analysis_paused`는 화면이 따로 보여 주므로 넣지 않는다.

### 운영 대시보드

`/status`에서 서버 자원, 수집·분석 큐, 워커 생존 상태, 상품별 리뷰와 AI 요청·저장 결과를 확인한다. Data 서버 `INTERNAL_TOKEN`으로 로그인하며 10초마다 갱신한다. [표시 기준과 인증](docs/projects/review-data/specs/2026-10-09-status-dashboard.md)을 참고한다.

AI 분석 탭의 분석 대기열 카드는 작업 수가 아니라 입력 리뷰 수로 계산한다. 최근 60분 완료 리뷰 수에서 같은 기간 유입 리뷰 수를 뺀 순감소율로 남은 시간을 추정하고, 유입이 처리보다 많으면 남은 시간을 "미정"으로 둔다.

### 모델 업데이트 재분석

새 모델·정책 버전을 확정한 뒤 `ANALYSIS_REFRESH_ENABLED=true`로 활성화하면 큐 용량에 맞춰 기존 상품을 재분석한다. 새 결과 저장 전 기존 성공 결과를 유지하고 `/status`에서 진행률을 확인한다. [운영 순서](docs/projects/review-data/specs/2026-10-10-analysis-refresh.md)와 [리뷰 선정 기준](docs/projects/review-data/specs/2026-10-09-review-analysis-selection.md)을 참고한다.

재분석 대상은 분석 작업의 입력 서명(`input_signature`: 입력·모델·정책 버전, 표본 기준, 최대 리뷰 수)으로 고른다. 서명 컬럼 추가 전에 만든 작업은 `crawler analysis-fill-input-signature --batch-size 500`으로 나눠 채운다. 채우기 전에는 지금처럼 분석 입력을 열어 비교하므로 결과는 같고 느리기만 하다.
