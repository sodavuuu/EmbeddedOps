#!/usr/bin/env bash
set -euo pipefail
IMAGE="${1:-embeddedops-dashboard:local}"
CONTAINER="embeddedops-web"
PORT="${PORT:-8000}"
PREV_IMAGE=$(docker inspect --format='{{.Config.Image}}' "$CONTAINER" 2>/dev/null || true)
run_container() {
  local img="$1"
  docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
  docker run -d \
    --name "$CONTAINER" \
    --restart unless-stopped \
    -p "${PORT}:8000" \
    -v "$(pwd)/build:/app/build" \
    -v "$(pwd)/firmware/build:/app/firmware/build" \
    "$img" >/dev/null
}
wait_healthy() {
  for i in $(seq 1 10); do
    if curl -sf "http://127.0.0.1:${PORT}/api/overview" >/dev/null; then
      return 0
    fi
    sleep 1
  done
  return 1
}
echo "[SW-CD] Deploying Software image: $IMAGE (previous: ${PREV_IMAGE:-none})"
run_container "$IMAGE"
if wait_healthy; then
  echo "[SW-CD] [PASS] Healthcheck HTTP 200 OK -> http://localhost:${PORT}"
  exit 0
fi
echo "[SW-CD] [FAIL] Healthcheck failed for $IMAGE!"
if [[ -n "$PREV_IMAGE" && "$PREV_IMAGE" != "$IMAGE" ]]; then
  echo "[SW-CD] [ROLLBACK] Reverting container to previous image: $PREV_IMAGE"
  run_container "$PREV_IMAGE"
  wait_healthy && echo "[SW-CD] [ROLLBACK OK] Service restored."
fi
exit 1
