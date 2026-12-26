#!/usr/bin/env bash
# bin/tests/benchmark.sh
# Run bin/benchmark against a mock hey that prints reports in the real one's format.

set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/mock" "$TMP/project"/{ok,mixed,few,refused,empty}
cp -R "$ROOT/bin" "$TMP/project/bin"
printf '#!/bin/sh\nexit 0\n' > "$TMP/mock/docker"
cat > "$TMP/mock/hey" <<'MOCK'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$CALLS"
summary() { printf '\nSummary:\n  Total:\t0.0108 secs\n  Slowest:\t0.0019 secs\n  Average:\t%s secs\n  Requests/sec:\t%s\n\n' "$1" "$2"; }
# The bracketed counts here must not be read as status codes or errors.
histogram() { printf 'Response time histogram:\n  0.000 [418]\t|\n  [500]\t7 decoys\n\n\n'; }
latency() { printf 'Latency distribution:\n  90%%%% in 0.0007 secs\n  %s secs\n\n' "$1"; }
details() { printf 'Details (average, fastest, slowest):\n  DNS+dialup:\t0.0002 secs, 0.0001 secs, 0.0005 secs\n\n'; }
case "${!#}" in
  */ok/) summary 0.0009 23057.8071; histogram; latency '95%% in 0.0014'; details
    printf 'Status code distribution:\n  [200]\t39 responses\n  [302]\t1 responses\n' ;;
  */mixed/) summary 0.0123 6296.1141; histogram; latency '95%% in 0.0406'; details
    printf 'Status code distribution:\n  [200]\t20 responses\n  [404]\t3 responses\n  [503]\t20 responses\n\n'
    printf 'Error distribution:\n  [2]\tGet "http://x/": dial tcp: connection refused\n  [5]\tGet "http://x/": timeout\n' ;;
  */few/) summary 0.0005 3804.5417; histogram; latency '0%% in 0.0000'; details
    printf 'Status code distribution:\n  [200]\t4 responses\n' ;;
  */refused/) summary ' NaN' 15565.8982; printf 'Status code distribution:\n\n'
    printf 'Error distribution:\n  [6]\tGet "http://x/": dial tcp: connection refused\n' ;;
  */empty/) ;;
  *) exit 3 ;;
esac
MOCK
chmod +x "$TMP/mock/"*
export CALLS="$TMP/calls" PATH="$TMP/mock:$PATH" BASE_URL=http://bench.test
unset CONCURRENCY DURATION REQUESTS TIMEOUT

fail() { echo "FAIL  bin/benchmark: $1"; exit 1; }
output="$("$TMP/project/bin/benchmark")" || fail "exited with an error"
rows="$(awk '/^(ok|mixed|few|refused|empty|Endpoint) / { print $1, $2, $3, $4, $5 }' <<<"$output")"
expected="Endpoint Req/sec Avg(ms) P95(ms) Errors
empty n/a n/a n/a n/a
few 3804.5417 0.5 n/a 0
mixed 6296.1141 12.3 40.6 30
ok 23057.8071 0.9 1.4 0
refused 15565.8982 n/a n/a 6"
[[ "$rows" == "$expected" ]] || { diff <(echo "$expected") <(echo "$rows") || true; fail "unexpected rows"; }
grep -qxF -- '-c 20 -z 5s -t 10 http://bench.test/ok/' "$CALLS" || fail "duration options"
REQUESTS=50 "$TMP/project/bin/benchmark" >/dev/null
grep -qxF -- '-c 20 -n 50 -t 10 http://bench.test/ok/' "$CALLS" || fail "request-count options"

mkdir "$TMP/project/unknown"
if output="$("$TMP/project/bin/benchmark")"; then fail "ignored a failing hey"; fi
grep -qF 'hey failed for http://bench.test/unknown/' <<<"$output" || fail "did not name the failing URL"
echo "PASS  bin/benchmark metrics (mock hey)"
