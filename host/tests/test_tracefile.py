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
