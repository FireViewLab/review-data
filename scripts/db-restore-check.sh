#!/usr/bin/env bash
# 백업 파일을 임시 Postgres 컨테이너에 복원해 쓸 수 있는지 확인한다. 끝나면 컨테이너를 지운다.
#
#   scripts/db-restore-check.sh /path/review_data-20261129T010203Z.dump
#   EXPECT_REVISION=<alembic head> scripts/db-restore-check.sh <dump>   # 마이그레이션 버전까지 확인
#
# 복원에는 DB 크기(약 26GB) 이상의 빈 디스크가 필요하다. 운영 서버가 아닌 곳에서 돌린다.
# 마지막 줄에 결과를 key=value로 남긴다.
set -euo pipefail

DOCKER=${DOCKER_CMD:-docker}
IMAGE=${RESTORE_IMAGE:-postgres:16-alpine}
DB=review_data
dump=${1:-}

if [[ -z "$dump" || ! -r "$dump" ]]; then
  echo "읽을 수 있는 백업 파일 경로를 주세요." >&2
  exit 2
fi

name="review-restore-check-$$"
cleanup() { $DOCKER rm -f "$name" >/dev/null 2>&1 || true; }
trap cleanup EXIT

started=$SECONDS
$DOCKER run -d --name "$name" -e POSTGRES_PASSWORD=restore-check -e POSTGRES_DB="$DB" "$IMAGE" >/dev/null
for _ in $(seq 1 60); do
  $DOCKER exec "$name" pg_isready -U postgres -d "$DB" >/dev/null 2>&1 && break
  sleep 1
done
$DOCKER exec "$name" pg_isready -U postgres -d "$DB" >/dev/null

# 소유자·권한은 운영 계정과 다를 수 있어 빼고 복원한다. 오류가 하나라도 나면 실패한다.
$DOCKER exec -i "$name" pg_restore -U postgres -d "$DB" --no-owner --no-privileges --exit-on-error <"$dump"

query() { $DOCKER exec "$name" psql -U postgres -d "$DB" -At -c "$1"; }
revision=$(query "SELECT version_num FROM alembic_version")
counts=""
for table in products reviews analysis_jobs review_analyses; do
  counts+=" ${table}=$(query "SELECT count(*) FROM ${table}")"
done

if [[ -n "${EXPECT_REVISION:-}" && "$revision" != "$EXPECT_REVISION" ]]; then
  echo "마이그레이션 버전이 다릅니다: ${revision} (기대 ${EXPECT_REVISION})" >&2
  exit 1
fi
echo "status=ok revision=${revision}${counts} seconds=$((SECONDS - started))"
