from jitterbug.report import render
from jitterbug.sim import scenario
from jitterbug.timeline import Timeline


def _html(name):
    sim = scenario(name)
    tl = Timeline(sim.events, sim.now)
    tl.names = sim.names
    return render(tl, sim.misses, name)


def test_report_names_the_cause_and_draws_timeline():
    h = _html("inversion")
    assert "INVERSION".lower() in h.lower() and "<svg" in h and "jb-mid-burner" in h


def test_report_with_no_misses():
    assert "No deadline misses" in _html("inversion-pi")
