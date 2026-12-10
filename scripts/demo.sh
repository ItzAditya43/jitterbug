#!/bin/bash
# Run the motor-control demo on a QNX 8.0 target with the kernel trace on, then let Jitterbug explain ctl-loop's
# late cycles. Jitterbug is given only the trace and the thread's name and deadline.
#   scripts/demo.sh sem|mutex [ssh target, default root@127.0.0.1] [ssh port, default 2222] [ssh key]
# Needs: QNX SDP 8.0 sourced on the host (traceprinter) and the demo built (make -C demo).
set -euo pipefail
LOCK=${1:?lock: sem (the bug) or mutex (the fix)}
TGT=${2:-root@127.0.0.1}; PORT=${3:-2222}; KEY=${4:-}
OPTS=(-q -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR); [ -n "$KEY" ] && OPTS+=(-i "$KEY")
HERE=$(cd "$(dirname "$0")/.." && pwd); OUT="$HERE/traces"; mkdir -p "$OUT"
scp -O "${OPTS[@]}" -P "$PORT" "$HERE"/demo/{motorctl,actuatord,mapd} "$TGT:/tmp/"
# the trace covers the whole controller run, so Jitterbug sees every cycle motorctl counts
ssh "${OPTS[@]}" -p "$PORT" "$TGT" "cd /tmp; ./actuatord >/dev/null & sleep 0.3; ./mapd 5 &
  tracelogger -w -n 0 -s 4 -F1 -F2 -f /tmp/motor-$LOCK.kev >/dev/null & TL=\$!; sleep 0.3
  ./motorctl --lock $LOCK --seconds 3.5; wait \$TL; slay -f actuatord mapd >/dev/null 2>&1; true"
scp -O "${OPTS[@]}" -P "$PORT" "$TGT:/tmp/motor-$LOCK.kev" "$OUT/"
traceprinter -f "$OUT/motor-$LOCK.kev" > "$OUT/motor-$LOCK.txt"
cd "$HERE/host"
PYTHONPATH=. python3 -m jitterbug trace "../traces/motor-$LOCK.txt" --thread ctl-loop --deadline-us 2000 \
  --html "../traces/motor-$LOCK.html"
