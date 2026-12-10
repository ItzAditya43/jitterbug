#!/bin/bash
# Run jb-probe on a QNX 8.0 target with the kernel trace on, bring the trace home, decode it and diagnose it.
#   scripts/capture.sh <scenario> [ssh target, default root@127.0.0.1] [ssh port, default 2222] [ssh key]
# Needs: QNX SDP 8.0 sourced on the host (qnxsdp-env.sh) for traceprinter, and the probe built (make -C probe qnx).
set -euo pipefail
SC=${1:?scenario: none|inversion|inversion-pi|hog|ipc|ipc-fixed}
TGT=${2:-root@127.0.0.1}; PORT=${3:-2222}; KEY=${4:-}
OPTS=(-q -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR); [ -n "$KEY" ] && OPTS+=(-i "$KEY")
HERE=$(cd "$(dirname "$0")/.." && pwd); OUT="$HERE/traces"; mkdir -p "$OUT"
scp -O "${OPTS[@]}" -P "$PORT" "$HERE/probe/jb-probe-x86_64" "$TGT:/tmp/jb-probe"
# probe runs 3 s; the trace covers 1.5 s in the middle of it (wide events, no kernel-call or interrupt classes)
ssh "${OPTS[@]}" -p "$PORT" "$TGT" "/tmp/jb-probe --scenario $SC --duration-s 3 > /tmp/jb-$SC.jsonl 2>/dev/null &
  sleep 0.5; tracelogger -w -n 0 -s 1.5 -F1 -F2 -f /tmp/jb-$SC.kev >/dev/null; wait"
scp -O "${OPTS[@]}" -P "$PORT" "$TGT:/tmp/jb-$SC.kev" "$TGT:/tmp/jb-$SC.jsonl" "$OUT/"
traceprinter -f "$OUT/jb-$SC.kev" > "$OUT/jb-$SC.txt"
cd "$HERE/host" && PYTHONPATH=. python3 -m jitterbug trace "$OUT/jb-$SC.txt" --html "$OUT/jb-$SC.html" >/dev/null
PYTHONPATH=. python3 -m jitterbug trace "$OUT/jb-$SC.txt"
