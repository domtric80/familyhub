#!/bin/sh
set -eu
[ "${FAMILYHUB_DAST_FIXTURE:-}" = 1 ]
[ "${DB_HOST:-}" = postgres ]
[ "${DB_DATABASE:-}" = familyhub_dast ]
[ "${APP_ENV:-}" = production ]
mkdir -p storage/framework/cache/data storage/framework/sessions storage/framework/views storage/logs
php artisan package:discover --no-ansi
# New schema only in the verified, empty, job-local tmpfs database; no seed users.
php artisan migrate --force --no-interaction
exec php artisan serve --host=0.0.0.0 --port=8000 --no-reload
