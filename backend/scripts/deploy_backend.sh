#!/usr/bin/env bash
set -euo pipefail
release="${1:?Release SHA required}"
cd "$(dirname "$0")/.."
test "$(git rev-parse HEAD)" = "$release"
image="clearbook-api:${release}"
previous="$(docker inspect --format '{{.Image}}' clearbook_api 2>/dev/null || true)"
backup_dir="$HOME/.clearbook-release-backups"
mkdir -p "$backup_dir"
chmod 700 "$backup_dir"
docker build --build-arg "RELEASE_SHA=$release" -t "$image" .
# Validate and back up while the existing API is still serving traffic.
docker run --rm --network host --env-file .env --user 0 -v "$backup_dir:/release-backups" "$image" python -m scripts.release_backup
docker run --rm --network host --env-file .env "$image" alembic upgrade head
export ECR_IMAGE="$image"
# A failed prior release may have restored the API with `docker run`, leaving
# the fixed container name unmanaged by Compose. Preserve its image above, then
# remove that container so Compose can create the replacement under the same name.
docker rm -f clearbook_api 2>/dev/null || true
docker compose up -d --no-deps api
for attempt in $(seq 1 60); do
  if docker exec clearbook_api python -c "import json,urllib.request; r=json.load(urllib.request.urlopen('http://localhost:8000/health/ready',timeout=3)); assert r['release']=='$release'" 2>/dev/null; then
    echo "Release $release is ready"
    exit 0
  fi
  sleep 2
done
echo "New release failed readiness; restoring the previous application image"
if [ -n "$previous" ]; then
  docker rm -f clearbook_api
  # The migrations are additive. Bypass the old image's migration runner, which
  # cannot recognize the new revision; never automatically downgrade live data.
  docker run -d --name clearbook_api --restart always --network host --env-file .env "$previous" uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
fi
exit 1
