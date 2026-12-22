#!/usr/bin/env bash
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
[[ ${COMPOSE_PROJECT_NAME:-} == "fh-zap-${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}" ]]
[[ ${DAST_OUTPUT_DIR:-} == "${RUNNER_TEMP:?}/familyhub-zap" ]]
# Exact unique Compose project only. No prune, broad directory deletion,
# production compose, external volumes, or shared Docker socket is used.
docker compose --profile tools --env-file .github/dast/fixture.env -f .github/dast/compose.yml down --volumes --remove-orphans
