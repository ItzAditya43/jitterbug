"""A self-contained HTML report: diagnosis cards, a lateness histogram, and the thread timeline around a missed cycle.

No JavaScript libraries and no network: one file you can open anywhere or attach to a bug report.
"""
from __future__ import annotations

import html
from collections import Counter

from .diagnose import diagnose, summarize
from .model import MUTEX, NANOSLEEP, READY, RECEIVE, REPLY, RUNNING, SEND, Miss
from .timeline import Timeline

COLORS = {RUNNING: "#2e7d32", READY: "#f9a825", MUTEX: "#c62828", SEND: "#6a1b9a", REPLY: "#8e24aa",
          RECEIVE: "#cfd8dc", NANOSLEEP: "#eceff1"}
LABELS = {RUNNING: "running", READY: "ready, waiting for CPU", MUTEX: "blocked on mutex", SEND: "send-blocked",
          REPLY: "reply-blocked", RECEIVE: "server waiting for work", NANOSLEEP: "sleeping until next period"}
KIND_COLOR = {"late-wakeup": "#0277bd", "inversion": "#c62828", "ipc-stall": "#6a1b9a", "preemption": "#ef6c00", "overrun": "#455a64",
              "unknown": "#757575"}


def _e(s) -> str:
    return html.escape(str(s))


def _timeline_svg(tl: Timeline, miss: Miss, culprits: list[int], pad_ns: int = 1_500_000) -> str:
    a, b = miss.planned_ns - pad_ns // 3, miss.done_ns + pad_ns // 3
    tids = list(dict.fromkeys(culprits + tl.tids()))
    W, left, row = 900, 210, 34
    H = 40 + row * len(tids) + 30
    x = lambda t: left + (t - a) * (W - left - 10) / max(1, b - a)
    out = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="thread timeline">']
    # the missed cycle window
    out.append(f'<rect x="{x(miss.planned_ns):.1f}" y="20" width="{x(miss.done_ns) - x(miss.planned_ns):.1f}" '
               f'height="{row * len(tids) + 10}" fill="#ffebee" stroke="#e57373" stroke-dasharray="4 3"/>')
    out.append(f'<text x="{x(miss.planned_ns):.1f}" y="14" font-size="11" fill="#c62828">cycle planned</text>')
    out.append(f'<text x="{x(miss.done_ns):.1f}" y="14" font-size="11" fill="#c62828" text-anchor="end">'
               f'done, {miss.late_us / 1000:.2f} ms late</text>')
    for i, tid in enumerate(tids):
        y = 26 + i * row
        weight = "bold" if tid == miss.tid else "normal"
        out.append(f'<text x="4" y="{y + 18}" font-size="12" font-weight="{weight}">{_e(tl.label(tid))}</text>')
        for s in tl.spans.get(tid, ()):
            if s.end <= a or s.start >= b:
                continue
            x0, x1 = x(max(s.start, a)), x(min(s.end, b))
            c = COLORS.get(s.state, "#bdbdbd")
            tip = f"{LABELS.get(s.state, s.state)}, prio {s.prio}, {(s.end - s.start) / 1e6:.2f} ms"
            out.append(f'<rect x="{x0:.1f}" y="{y + 4}" width="{max(0.5, x1 - x0):.1f}" height="20" fill="{c}">'
                       f'<title>{_e(tip)}</title></rect>')
    # time axis in ms relative to the planned start
    for k in range(6):
        t = a + (b - a) * k // 5
        anchor = "start" if k == 0 else "end" if k == 5 else "middle"
        out.append(f'<text x="{x(t):.1f}" y="{H - 8}" font-size="10" text-anchor="{anchor}" fill="#555">'
                   f'{(t - miss.planned_ns) / 1e6:+.1f} ms</text>')
    out.append("</svg>")
    return "".join(out)


def _histogram_svg(misses: list[Miss]) -> str:
    if not misses:
        return "<p>No deadline misses.</p>"
    late = [m.late_us / 1000 for m in misses]
    hi = max(late)
    nb = 20
    bins = Counter(min(nb - 1, int(v / hi * nb)) if hi else 0 for v in late)
    top = max(bins.values())
    W, H = 900, 160
    bw = (W - 40) / nb
    out = [f'<svg viewBox="0 0 {W} {H + 24}" width="100%" role="img" aria-label="lateness histogram">']
    for i in range(nb):
        h = bins.get(i, 0) / top * H
        out.append(f'<rect x="{30 + i * bw:.1f}" y="{H - h:.1f}" width="{bw - 2:.1f}" height="{h:.1f}" fill="#c62828">'
                   f'<title>{bins.get(i, 0)} misses</title></rect>')
    out.append(f'<text x="30" y="{H + 18}" font-size="11">0 ms late</text>')
    out.append(f'<text x="{W - 10}" y="{H + 18}" font-size="11" text-anchor="end">{hi:.2f} ms late</text>')
    out.append("</svg>")
    return "".join(out)


def render(tl: Timeline, misses: list[Miss], title: str = "Jitterbug report") -> str:
    parts = [f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{_e(title)}</title>
<style>body{{font:15px/1.5 system-ui,sans-serif;max-width:960px;margin:24px auto;padding:0 16px;color:#212121}}
.card{{border:1px solid #ddd;border-left:6px solid var(--c);border-radius:6px;padding:12px 16px;margin:14px 0}}
.kind{{color:var(--c);font-weight:600;text-transform:uppercase;font-size:12px;letter-spacing:.05em}}
.fix{{background:#e8f5e9;padding:8px 10px;border-radius:4px}} .legend span{{display:inline-block;margin-right:14px;font-size:12px}}
.legend i{{display:inline-block;width:12px;height:12px;margin-right:4px;vertical-align:-1px}} h2{{margin-top:28px}}</style>
</head><body><h1>{_e(title)}</h1>"""]
    if not misses:
        parts.append("<p><b>No deadline misses.</b> Every cycle finished in time.</p></body></html>")
        return "".join(parts)
    parts.append(f"<p><b>{len(misses)}</b> cycles missed their deadline.</p><h2>Diagnosis</h2>")
    groups = summarize(tl, misses)
    for d, n in groups:
        c = KIND_COLOR.get(d.kind, "#757575")
        ev = "".join(f"<li>{_e(x)}</li>" for x in d.evidence)
        parts.append(f'<div class="card" style="--c:{c}"><div class="kind">{_e(d.kind)} &times; {n}</div>'
                     f"<p>{_e(d.summary)}</p><ul>{ev}</ul><div class='fix'><b>Fix:</b> {_e(d.fix)}</div></div>")
    # timeline around the worst miss of the most common kind
    kind = groups[0][0].kind
    worst = max((m for m in misses if diagnose(tl, m).kind == kind), key=lambda m: m.late_us)
    d = diagnose(tl, worst)
    legend = "".join(f'<span><i style="background:{COLORS[s]}"></i>{LABELS[s]}</span>' for s in COLORS)
    parts.append(f"<h2>Timeline of the worst {_e(kind)} miss</h2><div class='legend'>{legend}</div>")
    parts.append(_timeline_svg(tl, worst, d.culprits))
    parts.append("<h2>How late the missed cycles were</h2>")
    parts.append(_histogram_svg(misses))
    parts.append("</body></html>")
    return "".join(parts)
