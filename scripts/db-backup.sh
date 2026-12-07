#!/usr/bin/env bash
# 운영 Postgres 백업. docker-compose.yml이 있는 폴더(서버의 review-data)에서 실행한다.
#
# 보관 위치는 둘 중 하나를 반드시 지정한다. 기본값은 없다.
#   BACKUP_DIR=/mnt/backup scripts/db-backup.sh
#       지정한 폴더에 review_data-<UTC시각>.dump와 .sha256을 남기고 BACKUP_KEEP(기본 7)개만 둔다.
#   BACKUP_STREAM_CMD='gcloud storage cp - gs://<버킷>/{name}' scripts/db-backup.sh
#       서버 디스크에 파일을 남기지 않고 표준입력으로 업로드 명령에 넘긴다. {name}은 파일 이름으로 바뀐다.
#
# 마지막 줄에 결과를 key=value로 남긴다(장애 점검이 읽는다).
set -euo pipefail

COMPOSE=${COMPOSE_CMD:-docker compose}
KEEP=${BACKUP_KEEP:-7}
DB=${BACKUP_DATABASE:-review_data}
DB_USER=${BACKUP_DB_USER:-postgres}

if [[ -n "${BACKUP_DIR:-}" && -n "${BACKUP_STREAM_CMD:-}" ]]; then
  echo "BACKUP_DIR와 BACKUP_STREAM_CMD 중 하나만 지정하세요." >&2
  exit 2
fi
if [[ -z "${BACKUP_DIR:-}" && -z "${BACKUP_STREAM_CMD:-}" ]]; then
  echo "보관 위치가 없습니다. BACKUP_DIR 또는 BACKUP_STREAM_CMD를 지정하세요." >&2
  exit 2
fi
if ! [[ "$KEEP" =~ ^[1-9][0-9]*$ ]]; then
  echo "BACKUP_KEEP은 1 이상의 정수여야 합니다." >&2
  exit 2
fi

sha256() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum | cut -d' ' -f1; else shasum -a 256 | cut -d' ' -f1; fi
}

stamp=${BACKUP_STAMP:-$(date -u +%Y%m%dT%H%M%SZ)}
if ! [[ "$stamp" =~ ^[0-9]{8}T[0-9]{6}Z$ ]]; then
  echo "BACKUP_STAMP 형식이 잘못됐습니다(예: 20261129T010203Z)." >&2
  exit 2
fi
name="${DB}-${stamp}.dump"
dump=($COMPOSE exec -T db pg_dump -U "$DB_USER" -d "$DB" -Fc)

if [[ -n "${BACKUP_DIR:-}" ]]; then
  mkdir -p "$BACKUP_DIR"
  chmod 700 "$BACKUP_DIR"
  partial="$BACKUP_DIR/.${name}.partial"
  trap 'rm -f "$partial"' EXIT
  "${dump[@]}" >"$partial"
  # 끝까지 쓴 아카이브인지 목록을 읽어 확인한다. 깨진 파일은 남기지 않는다.
  $COMPOSE exec -T db pg_restore --list <"$partial" >/dev/null
  chmod 600 "$partial"
  mv "$partial" "$BACKUP_DIR/$name"
  trap - EXIT
  digest=$(sha256 <"$BACKUP_DIR/$name")
  echo "$digest  $name" >"$BACKUP_DIR/$name.sha256"
  size=$(wc -c <"$BACKUP_DIR/$name" | tr -d ' ')
  # 최신 KEEP개만 남긴다. 이름에 UTC 시각이 들어 있어 이름순이 시간순이다.
  ls -1 "$BACKUP_DIR" | grep -E "^${DB}-[0-9]{8}T[0-9]{6}Z\.dump$" | sort -r | tail -n +"$((KEEP + 1))" |
    while read -r old; do rm -f "$BACKUP_DIR/$old" "$BACKUP_DIR/$old.sha256"; done
  echo "status=ok mode=dir name=$name bytes=$size sha256=$digest"
else
  upload=${BACKUP_STREAM_CMD//\{name\}/$name}
  sum_file=$(mktemp)
  size_file=$(mktemp)
  trap 'rm -f "$sum_file" "$size_file"' EXIT
  # 업로드와 함께 체크섬과 크기를 잰다. 어느 단계든 실패하면 pipefail로 실패한다.
  "${dump[@]}" | tee >(sha256 >"$sum_file") >(wc -c | tr -d ' ' >"$size_file") | bash -c "$upload"
  # 프로세스 치환은 파이프라인보다 늦게 끝날 수 있다. 결과가 쓰일 때까지 잠깐 기다린다.
  for _ in $(seq 1 100); do
    [[ -s "$sum_file" && -s "$size_file" ]] && break
    sleep 0.1
  done
  echo "status=ok mode=stream name=$name bytes=$(cat "$size_file") sha256=$(cat "$sum_file")"
fi
