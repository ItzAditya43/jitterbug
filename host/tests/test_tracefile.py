"""Real QNX 8.0 kernel traces (tracelogger -w, decoded by traceprinter 1.02), captured with scripts/capture.sh."""
import gzip
from collections import Counter
from pathlib import Path

from jitterbug.diagnose import diagnose
from jitterbug.timeline import Timeline
from jitterbug.tracefile import parse

DATA = Path(__file__).parent / "data"


def _kinds(name):
    tr = parse(gzip.open(DATA / name, "rt", errors="replace").read())
    tl = Timeline(tr.events, tr.end_ns)
    tl.names = tr.names
    return tr, Counter(diagnose(tl, m).kind for m in tr.misses)


def test_real_inversion_trace():
    tr, kinds = _kinds("qnx800-inversion.txt.gz")
    assert {"jb-control", "jb-low", "jb-mid-burner"} <= set(tr.names.values())
    assert kinds["inversion"] >= 15 and kinds.most_common(1)[0][0] == "inversion"


def test_real_ipc_trace():
    _, kinds = _kinds("qnx800-ipc.txt.gz")
    assert kinds.most_common(1)[0][0] == "ipc-stall" and kinds["ipc-stall"] >= 50


def test_any_program_semaphore_inversion_across_processes():
    """motorctl (demo/) knows nothing about Jitterbug: cycles come from ctl-loop's own sleep/wake events."""
    from jitterbug.__main__ import load_trace
    tl, misses, meta = load_trace(str(DATA / "qnx800-motor-sem.txt.gz"), "ctl-loop", 2000, None)
    kinds = Counter(diagnose(tl, m).kind for m in misses)
    assert meta["cycles"] > 2000 and misses
    assert kinds.most_common(1)[0][0] == "semaphore-inversion"
    assert set(kinds) <= {"semaphore-inversion", "late-wakeup"}  # late wake-ups: the VM host delaying the guest
    d = next(diagnose(tl, m) for m in misses if diagnose(tl, m).kind == "semaphore-inversion")
    assert [tl.names[c] for c in d.culprits] == ["ctl-loop", "telemetry", "map-update"]
