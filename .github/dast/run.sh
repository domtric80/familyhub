#!/usr/bin/env bash
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
[[ ${COMPOSE_PROJECT_NAME:-} == "fh-zap-${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}" ]]
[[ ${DAST_OUTPUT_DIR:-} == "${RUNNER_TEMP:?}/familyhub-zap" ]]
compose=(docker compose --profile tools --env-file .github/dast/fixture.env -f .github/dast/compose.yml)

install -d -m 0755 "$DAST_OUTPUT_DIR"
# ZAP's unprivileged user owns only the new, job-local report directory.
sudo chown 1000:1000 "$DAST_OUTPUT_DIR"
"${compose[@]}" config --format json | python3 .github/dast/policy.py --check-compose
# Docker cannot create a child mountpoint inside a readonly parent bind.
# This empty ignored directory contains no application code or dependencies.
mkdir -p backend/vendor
"${compose[@]}" build app frontend
"${compose[@]}" run --rm --no-deps dependencies
"${compose[@]}" up -d --wait --wait-timeout 240 postgres app frontend web
"${compose[@]}" run --rm --no-deps zap python3 /zap/config/probe.py

scan_status=0
# The log and full HTML/JSON reports stay on the disposable runner, never in
# public Actions logs/artifacts/issues. Do not add '-I' or continue-on-error.
"${compose[@]}" run --rm --no-deps zap zap-baseline.py \
  -t http://web/ -m 1 -T 5 --autooff \
  -n /zap/config/familyhub.context --hook /zap/config/hooks.py \
  -J report.json -r report.html \
  -z '-silent -config api.addrs.addr.name=^(127[.]0[.]0[.]1|::1|0:0:0:0:0:0:0:1|localhost|zap)$ -config api.addrs.addr.regex=true' \
  > "${DAST_OUTPUT_DIR}-zap.log" 2>&1 || scan_status=$?
python3 .github/dast/policy.py --evaluate "$scan_status"
