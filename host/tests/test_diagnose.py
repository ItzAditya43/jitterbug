"""Each injected bug must be diagnosed as its own kind, and each fixed variant must not miss at all."""
import pytest

from jitterbug.diagnose import kinds
from jitterbug.sim import scenario
from jitterbug.timeline import Timeline


def run(name):
    sim = scenario(name, duration_ns=120_000_000)
    tl = Timeline(sim.events, sim.now)
    tl.names = sim.names
    return tl, sim.misses


@pytest.mark.parametrize("name,kind", [("inversion", "inversion"), ("hog", "preemption"), ("ipc", "ipc-stall")])
def test_bug_is_diagnosed(name, kind):
    tl, misses = run(name)
    assert misses, f"{name} should miss deadlines"
    assert set(kinds(tl, misses)) == {kind}


@pytest.mark.parametrize("name", ["none", "inversion-pi", "ipc-fixed"])
def test_fix_removes_misses(name):
    _, misses = run(name)
    assert misses == []


def test_inheritance_boosts_owner():
    sim = scenario("inversion-pi", duration_ns=60_000_000)
    low = next(t for t, n in sim.names.items() if n == "jb-low")
    assert max(e.prio for e in sim.events if e.tid == low) == 40
