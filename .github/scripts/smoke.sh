#!/bin/bash
# smoke.sh URL: health, a real Office conversion, and no answer without the key
set -euo pipefail
# All errors: for a moment after the traffic moves, the previous revision may still answer
RETRY=(--silent --show-error --retry 10 --retry-delay "${RETRY_DELAY:-3}")
get() { curl --fail --retry-all-errors "${RETRY[@]}" "$1" >/dev/null; }
get "$1/v2/health"
get "$1/v2/health/office"
STATUS="$(curl "${RETRY[@]}" --output /dev/null --write-out '%{http_code}' \
  --request POST "$1/v2/echo" \
  --form 'file=@tests/fixtures/sample.pdf;type=application/pdf')"
test "$STATUS" = "401"
