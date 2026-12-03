#!/bin/sh
# Check NGINX weighted round robin (slide 33): send N requests through NGINX
# and count how many each schedule instance received, from its log.
# Expected for 40 requests: schedule1 = 30, schedule2 = 10 (3:1).
#
# Run from anywhere while the application is up:   sh tests/check_lb.sh [N]

cd "$(dirname "$0")/.." || exit 1      # the folder with docker-compose.yml
N=${1:-40}
TAG="lb$(date +%s)"                     # a fresh tag, so earlier runs are not counted

echo "sending $N x GET /exercises?$TAG=1 through NGINX (port 80)..."
for i in $(seq "$N"); do
  code=$(curl -s -o /dev/null -w '%{http_code}' "http://localhost/exercises?$TAG=1")
  [ "$code" = "502" ] && echo "  request $i got 502 (an instance is down?)"
done

sleep 1                                 # give Docker a moment to write the last log lines
S1=$(docker compose logs schedule1 | grep -c "$TAG=1")
S2=$(docker compose logs schedule2 | grep -c "$TAG=1")

echo "schedule1 = $S1"
echo "schedule2 = $S2"
if [ $((S1 + S2)) -eq "$N" ] && [ "$S1" -eq $((S2 * 3)) ]; then
  echo "OK: 3:1"
else
  echo "NOT 3:1 (expected $((N * 3 / 4)) / $((N / 4)))"
fi
