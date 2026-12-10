"""The Jitterbug report: one self-contained HTML file that reads like a post-mortem.

  * the verdict, as one sentence, with the culprits marked
  * the chain of blame: victim -> who it waited for -> who kept that thread off the CPU, with priorities
  * a logic-analyzer view of the missed cycle on the real 1 ms QNX tick grid (switch between misses)
  * a seismograph of every cycle's response time against the deadline
  * the evidence, numbered, and the fix

No scripts from the network, no build step. Fonts load from Google Fonts when online and fall back cleanly.
"""
from __future__ import annotations

import html

from .diagnose import diagnose, summarize
from .model import MUTEX, NANOSLEEP, READY, RECEIVE, REPLY, RUNNING, SEM, SEND, Diagnosis, Miss
from .timeline import Timeline

MS = 1_000_000
BLOCK_LABEL = {MUTEX: "MUTEX", SEM: "SEM", SEND: "SEND", REPLY: "REPLY", RECEIVE: "RECEIVE", NANOSLEEP: "sleep",
               READY: "READY"}
KIND_TITLE = {"inversion": "Priority inversion", "semaphore-inversion": "Priority inversion through a semaphore",
              "ipc-stall": "Message-passing stall", "preemption": "Preemption", "late-wakeup": "Late wake-up",
              "overrun": "Overrun", "cpu-stall": "CPU stall", "long-critical-section": "Long critical section", "slow-server": "Slow server",
              "semaphore-wait": "Semaphore wait", "unknown": "No single cause"}
MECHANISM = {"inversion": ("waits on a mutex held by", "kept off the CPU by"),
             "semaphore-inversion": ("waits for a semaphore post from", "kept off the CPU by"),
             "ipc-stall": ("is reply-blocked on", "kept off the CPU by"),
             "preemption": ("is ready, but the CPU is taken by",),
             "long-critical-section": ("waits on a mutex held by",),
             "slow-server": ("is reply-blocked on",),
             "semaphore-wait": ("waits for a semaphore post from",),
             "cpu-stall": ("waited for",)}


def _e(s) -> str:
    return html.escape(str(s), quote=True)


def _ms(ns: int, d: int = 2) -> str:
    return f"{ns / MS:.{d}f}"


def _name(tl: Timeline, tid: int) -> str:
    return tl.names.get(tid) or f"tid {tl.real_tid.get(tid, tid)}"


def _verdict(tl: Timeline, d: Diagnosis, n: int, worst: Miss) -> str:
    """One sentence, culprits marked. Built from the diagnosis, not from free text."""
    c = [f'<mark class="who">{_e(_name(tl, t))}</mark>' for t in d.culprits]
    times = "once" if n == 1 else "twice" if n == 2 else f"{n} times"
    head = (f'{c[0]} missed its deadline <em>{times}</em>, up to '
            f'<mark class="num">{_ms(worst.done_ns - worst.planned_ns)}&nbsp;ms</mark> late, ')
    k = d.kind
    if k == "inversion" and len(c) == 3:
        return head + f"because {c[2]} kept {c[1]} from releasing a mutex."
    if k == "semaphore-inversion" and len(c) == 3:
        return head + f"because {c[2]} kept {c[1]} from posting a semaphore."
    if k == "ipc-stall" and len(c) == 3:
        return head + f"because {c[2]} ran ahead of {c[1]}, the server it was waiting on."
    if k == "preemption" and len(c) == 2:
        return head + f"because {c[1]} took the CPU."
    if k == "late-wakeup":
        return head + "because its timer fired late. Nothing in the program held it up."
    if k == "cpu-stall":
        return head + "because the CPU itself stalled. Nothing in the program held it up."
    if k == "overrun":
        return head + "because its own work took too long."
    if k in ("long-critical-section", "semaphore-wait") and len(c) == 2:
        return head + f"waiting on {c[1]}."
    if k == "slow-server" and len(c) == 2:
        return head + f"waiting for {c[1]} to reply."
    return head + "and no single cause stands out."


def _chain(tl: Timeline, d: Diagnosis) -> str:
    links = MECHANISM.get(d.kind, ())
    parts = []
    for i, t in enumerate(d.culprits):
        role = "victim" if i == 0 else "culprit" if i == len(d.culprits) - 1 else "blocked"
        prio = tl.base_prio.get(t, "?")
        parts.append(f'<div class="node {role}"><span class="prio">{_e(prio)}</span>'
                     f'<span class="nm">{_e(_name(tl, t))}</span><span class="tid">tid {tl.real_tid.get(t, t)}'
                     f' · priority {_e(prio)}</span></div>')
        if i < len(d.culprits) - 1 and i < len(links):
            parts.append(f'<div class="link"><span>{_e(links[i])}</span><i></i></div>')
    return f'<div class="chain">{"".join(parts)}</div>'


def _rows(tl: Timeline, culprits: list[int], a: int, b: int) -> list[int]:
    rows = list(dict.fromkeys(culprits))
    ran = tl.runners(a, b)
    # skip idle (prio 0) and kernel helper threads (clock/IPI handlers run at 254+)
    extra = sorted((t for t in ran if t not in rows and 0 < (tl.base_prio.get(t) or 0) < 254), key=lambda t: -ran[t])
    return rows + extra[: max(0, 6 - len(rows))]


def _scope(tl: Timeline, miss: Miss, d: Diagnosis, deadline_ns: int | None, idx: int) -> str:
    """Logic-analyzer view: running high, ready middle (dashed), blocked/asleep low, on the 1 ms tick grid."""
    span = miss.done_ns - miss.planned_ns
    a = miss.planned_ns - max(MS, span // 5)
    b = miss.done_ns + max(MS, span // 6)
    rows = _rows(tl, d.culprits, a, b)
    W, L, R, top, RH = 1120, 170, 16, 46, 64
    H = top + RH * len(rows) + 34
    X = lambda t: L + (t - a) * (W - L - R) / max(1, b - a)
    o = [f'<svg id="sc{idx}" class="scope{" on" if idx == 0 else ""}" viewBox="0 0 {W} {H}" role="img" '
         f'aria-label="timeline of miss {idx + 1}">']
    t = miss.planned_ns + ((a - miss.planned_ns) // MS) * MS   # tick grid: QNX timers fire on 1 ms ticks
    while t <= b:
        if t >= a:
            x = X(t)
            o.append(f'<line class="tick" x1="{x:.1f}" y1="{top - 8}" x2="{x:.1f}" y2="{H - 26}"/>'
                     f'<text class="ticklbl" x="{x:.1f}" y="{H - 10}">{(t - miss.planned_ns) // MS:+d} ms</text>')
        t += MS
    xp, xf = X(miss.planned_ns), X(miss.done_ns)
    xd = X(miss.planned_ns + deadline_ns) if deadline_ns else None
    o.append(f'<rect class="late" x="{(xd or xp):.1f}" y="{top - 8}" width="{max(0, xf - (xd or xp)):.1f}" '
             f'height="{RH * len(rows) + 8}"/>')
    o.append(f'<line class="planned" x1="{xp:.1f}" y1="{top - 22}" x2="{xp:.1f}" y2="{H - 26}"/>'
             f'<text class="mk gold" x="{xp + 4:.1f}" y="{top - 26}">planned start</text>')
    if xd is not None:
        o.append(f'<line class="deadline" x1="{xd:.1f}" y1="{top - 22}" x2="{xd:.1f}" y2="{H - 26}"/>'
                 f'<text class="mk red" x="{xd + 4:.1f}" y="{top - 26}">deadline</text>')
    o.append(f'<line class="finish" x1="{xf:.1f}" y1="{top - 22}" x2="{xf:.1f}" y2="{H - 26}"/>'
             f'<text class="mk red" x="{xf - 4:.1f}" y="{top - 26}" text-anchor="end">finished at '
             f'+{_ms(miss.done_ns - miss.planned_ns)} ms</text>')
    for i, tid in enumerate(rows):
        y0 = top + i * RH
        hi, mid, lo = y0 + 10, y0 + 26, y0 + 42
        role = "victim" if i == 0 else "culprit" if tid in d.culprits else "other"
        o.append(f'<text class="rowname {role}" x="{L - 14}" y="{mid + 1}">{_e(_name(tl, tid))}</text>'
                 f'<text class="rowprio" x="{L - 14}" y="{mid + 15}">prio {tl.base_prio.get(tid, "?")}</text>'
                 f'<line class="lane" x1="{L}" y1="{lo + 12}" x2="{W - R}" y2="{lo + 12}"/>')
        path, fills, labels = [], [], []
        for s in tl.spans.get(tid, ()):
            if s.end <= a or s.start >= b:
                continue
            x0, x1 = X(max(s.start, a)), X(min(s.end, b))
            y = hi if s.state == RUNNING else mid if s.state == READY else lo
            path.append(f"{'M' if not path else 'L'}{x0:.1f},{y} L{x1:.1f},{y}")
            tip = f"{_name(tl, tid)}: {s.state.lower()} for {_ms(s.end - s.start, 3)} ms, prio {s.prio}"
            if s.state == RUNNING:
                fills.append(f'<rect class="run {role}" x="{x0:.1f}" y="{hi}" width="{max(.6, x1 - x0):.1f}" '
                             f'height="{lo - hi}"><title>{_e(tip)}</title></rect>')
            elif s.state == READY:
                fills.append(f'<line class="ready" x1="{x0:.1f}" y1="{mid}" x2="{x1:.1f}" y2="{mid}">'
                             f'<title>{_e(tip)}</title></line>')
            else:
                cls = "blk" if s.state in (MUTEX, SEM, SEND, REPLY) else "idle"
                fills.append(f'<rect class="{cls}" x="{x0:.1f}" y="{lo - 3}" width="{max(.6, x1 - x0):.1f}" '
                             f'height="6"><title>{_e(tip)}</title></rect>')
            if x1 - x0 > 56 and s.state in BLOCK_LABEL:
                ly = mid - 6 if s.state == READY else lo - 8
                dur = "" if s.state == NANOSLEEP else f" {_ms(min(s.end, b) - max(s.start, a))} ms"
                labels.append(f'<text class="state s-{s.state.lower()}" x="{(x0 + x1) / 2:.1f}" y="{ly}">'
                              f'{BLOCK_LABEL[s.state]}{dur}</text>')
            base = tl.base_prio.get(tid)
            if s.state == RUNNING and s.prio is not None and base is not None and s.prio > base:
                labels.append(f'<text class="boost" x="{x0 + 3:.1f}" y="{hi - 3}">boosted to {s.prio}</text>')
        o += fills
        if path:
            o.append(f'<path class="wave {role}" d="{" ".join(path)}"/>')
        o += labels
    o.append("</svg>")
    return "".join(o)


def _seismograph(responses: list[tuple[int, int]], deadline_ns: int) -> str:
    resp = [f - p for p, f in responses]
    n = len(resp)
    W, H, L, B = 1120, 150, 52, 22
    hi = max(max(resp), deadline_ns) * 1.08
    cols = max(1, min(n, W - L - 8))
    per = n / cols
    X = lambda i: L + i * (W - L - 8) / max(1, cols - 1)
    Y = lambda v: (H - B) - v / hi * (H - B - 8)
    pts, dots = [], []
    for c in range(cols):
        chunk = resp[int(c * per): max(int(c * per) + 1, int((c + 1) * per))]
        v = max(chunk)
        pts.append(f"{X(c):.1f},{Y(v):.1f}")
        if v > deadline_ns:
            dots.append(f'<circle class="spike" cx="{X(c):.1f}" cy="{Y(v):.1f}" r="3.2"/>')
    yd = Y(deadline_ns)
    return "".join([
        f'<svg class="seis" viewBox="0 0 {W} {H}" role="img" aria-label="response time of every cycle">',
        f'<line class="dl" x1="{L}" y1="{yd:.1f}" x2="{W - 8}" y2="{yd:.1f}"/>',
        f'<text class="axis red" x="{L - 6}" y="{yd + 4:.1f}" text-anchor="end">{_ms(deadline_ns, 1)} ms</text>',
        f'<text class="axis" x="{L - 6}" y="{Y(0) + 4:.1f}" text-anchor="end">0</text>',
        f'<polyline class="trace" points="{" ".join(pts)}"/>', *dots,
        f'<text class="axis" x="{L}" y="{H - 4}">cycle 1</text>',
        f'<text class="axis" x="{W - 8}" y="{H - 4}" text-anchor="end">cycle {n:,}</text>', "</svg>"])


def _fix_html(fix: str) -> str:
    out = []
    for w in _e(fix).split(" "):
        core = w.strip(".,;:()")
        if core and ((core.isupper() and "_" in core) or core.startswith("pthread_")):
            out.append(w.replace(core, f"<code>{core}</code>", 1))
        else:
            out.append(w)
    return " ".join(out)


CSS = """
:root{--bg:#000;--el:#0e0e10;--line:#26262c;--line2:#3e3e46;--tx:#f5f5f7;--tx2:#cdcdd3;--mute:#86868e;--faint:#60606a;
--red:224 25 63;--redb:255 77 106;--gold:255 191 87;--green:120 230 160}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--tx);font:15px/1.6 "Geist","Inter",system-ui,sans-serif;-webkit-font-smoothing:antialiased}
.wrap{max-width:1180px;margin:0 auto;padding:28px 28px 80px}
.mono,.case,.stat b,.ex .n,.scope text,.seis text,code,.tid,.prio,.tabs button{font-family:"Geist Mono","JetBrains Mono",ui-monospace,monospace}
.case{display:flex;flex-wrap:wrap;gap:10px 22px;align-items:center;font-size:12px;letter-spacing:.06em;color:var(--mute);
text-transform:uppercase;border-bottom:1px solid var(--line);padding-bottom:14px}
.case .brand{color:rgb(var(--redb));font-weight:600;letter-spacing:.14em}
.case .brand i{display:inline-block;width:9px;height:9px;border-radius:50%;background:rgb(var(--red));margin-right:8px;
box-shadow:0 0 14px rgb(var(--red))}
.case .sp{flex:1}
.stamp{border:1.5px solid rgb(var(--red)/.75);color:rgb(var(--redb));padding:3px 10px;border-radius:3px;transform:rotate(-2deg);
font-weight:600;letter-spacing:.16em}
.stamp.ok{border-color:rgb(var(--green)/.6);color:rgb(var(--green))}
h1.verdict{font-family:"Instrument Serif",Georgia,serif;font-weight:400;font-size:clamp(30px,4.2vw,50px);line-height:1.18;
letter-spacing:-.01em;margin:38px 0 10px;max-width:1060px}
h1.verdict em{font-style:italic;color:var(--tx2)}
mark{background:none;color:inherit}
mark.who{background:linear-gradient(100deg,transparent 0 2%,rgb(var(--red)/.55) 3% 96%,transparent 97%);
padding:0 .14em;border-radius:2px;box-decoration-break:clone;-webkit-box-decoration-break:clone}
mark.num{color:rgb(var(--gold));font-style:italic;border-bottom:2px solid rgb(var(--gold)/.55)}
.sub{color:var(--mute);font-size:14px;margin-bottom:30px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:1px;background:var(--line);border:1px solid var(--line);
border-radius:10px;overflow:hidden}
.stat{background:var(--el);padding:14px 16px}.stat b{display:block;font-size:21px;font-weight:500}
.stat b.red{color:rgb(var(--redb))}.stat span{font-size:11px;color:var(--mute);text-transform:uppercase;letter-spacing:.08em}
h2{font-family:"Sora","Geist",system-ui,sans-serif;font-size:12px;font-weight:600;letter-spacing:.18em;text-transform:uppercase;
color:var(--mute);margin:44px 0 14px;display:flex;align-items:center;gap:12px}
h2:after{content:"";flex:1;height:1px;background:var(--line)}
.chain{display:flex;align-items:stretch;flex-wrap:wrap}
.node{background:var(--el);border:1px solid var(--line2);border-radius:12px;padding:14px 74px 12px 18px;min-width:230px;position:relative}
.node .prio{position:absolute;right:14px;top:6px;font-size:32px;font-weight:300;color:var(--faint)}
.node .nm{display:block;font-weight:600;font-size:18px;margin-top:18px}.node .tid{font-size:11px;color:var(--mute)}
.node.victim{border-color:rgb(var(--gold)/.6)}.node.victim .prio{color:rgb(var(--gold))}
.node.culprit{border-color:rgb(var(--red)/.85);box-shadow:0 0 0 1px rgb(var(--red)/.25),0 18px 40px -24px rgb(var(--red))}
.node.culprit .prio{color:rgb(var(--redb))}
.node:before{position:absolute;left:18px;top:12px;font:600 10px/1 "Geist Mono",monospace;letter-spacing:.14em;color:var(--mute)}
.node.victim:before{content:"MISSED ITS DEADLINE";color:rgb(var(--gold))}.node.blocked:before{content:"HELD UP"}
.node.culprit:before{content:"ROOT CAUSE";color:rgb(var(--redb))}
.link{flex:1;min-width:150px;display:flex;flex-direction:column;justify-content:center;padding:0 12px;color:var(--tx2);
font-size:13px;text-align:center}
.link i{display:block;height:2px;margin-top:8px;background:linear-gradient(90deg,var(--line2),rgb(var(--red)));position:relative}
.link i:after{content:"";position:absolute;right:-2px;top:-4px;border:5px solid transparent;border-left:8px solid rgb(var(--red))}
.panel{background:var(--el);border:1px solid var(--line);border-radius:14px;padding:16px 16px 8px}
.tabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px}
.tabs button{font-size:12px;font-weight:500;background:transparent;color:var(--mute);border:1px solid var(--line2);border-radius:999px;
padding:5px 12px;cursor:pointer}.tabs button:hover{color:var(--tx);border-color:var(--mute)}
.tabs button.on{color:#fff;background:rgb(var(--red));border-color:rgb(var(--red))}
.scope{width:100%;height:auto;display:none}.scope.on{display:block}
.scope .tick{stroke:#1d1d23;stroke-width:1}.scope .ticklbl{fill:var(--faint);font-size:10px;text-anchor:middle}
.scope .lane{stroke:#141418}.scope .late{fill:rgb(var(--red)/.08)}
.scope .planned{stroke:rgb(var(--gold));stroke-width:1.2;stroke-dasharray:3 3}
.scope .deadline{stroke:rgb(var(--redb));stroke-width:1.2;stroke-dasharray:6 4}.scope .finish{stroke:rgb(var(--redb));stroke-width:1.6}
.scope .mk{font-size:11px}.gold{fill:rgb(var(--gold))}.red{fill:rgb(var(--redb))}
.scope .rowname{text-anchor:end;font-size:13px;fill:var(--tx2);font-family:"Geist",system-ui,sans-serif;font-weight:600}
.scope .rowname.victim{fill:rgb(var(--gold))}.scope .rowname.culprit{fill:rgb(var(--redb))}
.scope .rowprio{text-anchor:end;font-size:10px;fill:var(--faint)}
.scope .wave{fill:none;stroke-width:1.6;stroke:#6a6a74;stroke-linejoin:round}
.scope .wave.victim{stroke:rgb(var(--gold))}.scope .wave.culprit{stroke:rgb(var(--redb))}
.scope .run{fill:#6a6a74;opacity:.16}.scope .run.victim{fill:rgb(var(--gold));opacity:.22}.scope .run.culprit{fill:rgb(var(--red));opacity:.32}
.scope .ready{stroke:#d8d8de;stroke-width:1.6;stroke-dasharray:4 3}.scope .blk{fill:rgb(var(--red)/.75)}.scope .idle{fill:#2a2a31}
.scope .state{font-size:10.5px;fill:var(--tx2);text-anchor:middle;letter-spacing:.05em}
.scope .s-sem,.scope .s-mutex,.scope .s-reply,.scope .s-send{fill:rgb(var(--redb))}.scope .s-ready{fill:#e8e8ee}
.scope .s-nanosleep{fill:var(--faint)}.scope .boost{font-size:10px;fill:rgb(var(--green))}
.legend{display:flex;flex-wrap:wrap;gap:18px;font-size:12px;color:var(--mute);padding:8px 4px 6px}
.legend span:before{content:"";display:inline-block;width:22px;height:0;margin-right:7px;vertical-align:middle}
.lg-run:before{border-top:2px solid rgb(var(--gold))}.lg-ready:before{border-top:2px dashed #d8d8de}
.lg-blk:before{border-top:5px solid rgb(var(--red)/.75)}.lg-idle:before{border-top:5px solid #2a2a31}
.lg-tick:before{width:1px!important;height:12px!important;border-left:1px solid #44444c}
.seis{width:100%;height:auto}.seis .trace{fill:none;stroke:#8d8d97;stroke-width:1.1}.seis .dl{stroke:rgb(var(--redb));stroke-dasharray:6 4}
.seis .spike{fill:rgb(var(--redb))}.seis .axis{font-size:10px;fill:var(--faint)}.seis .axis.red{fill:rgb(var(--redb))}
.ex{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px}
.ex li{list-style:none;background:var(--el);border:1px solid var(--line);border-radius:12px;padding:14px 16px;color:var(--tx2)}
.ex .n{display:block;font-size:11px;letter-spacing:.16em;color:rgb(var(--gold));margin-bottom:4px}
.rx{position:relative;border:1px solid rgb(var(--green)/.3);background:linear-gradient(180deg,rgb(var(--green)/.06),transparent);
border-radius:14px;padding:20px 22px 18px 86px;font-size:16px}
.rx:before{content:"Rx";position:absolute;left:24px;top:12px;font:italic 400 44px/1 "Instrument Serif",Georgia,serif;color:rgb(var(--green))}
code{font-size:.86em;background:#17171b;border:1px solid var(--line2);border-radius:5px;padding:1px 6px;color:rgb(var(--gold))}
.others li{list-style:none;padding:12px 0;border-top:1px solid var(--line);color:var(--tx2)}
.others .k{font:600 11px "Geist Mono",monospace;color:rgb(var(--redb));letter-spacing:.1em;text-transform:uppercase;margin-right:10px}
h1.clean{font-family:"Instrument Serif",Georgia,serif;font-weight:400;font-size:clamp(34px,4.6vw,54px);line-height:1.15;margin:42px 0 10px}
h1.clean mark{background:linear-gradient(100deg,transparent 0 2%,rgb(var(--green)/.4) 3% 96%,transparent 97%);padding:0 .12em}
footer{margin-top:56px;padding-top:16px;border-top:1px solid var(--line);color:var(--faint);font-size:12px}
"""

FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="stylesheet" href="https://fonts.googleapis.com/'
         'css2?family=Geist:wght@400;500;600&family=Geist+Mono:wght@400;500;600&family=Instrument+Serif:ital@0;1'
         '&family=Sora:wght@600&display=swap">')

JS = """document.querySelectorAll('.tabs button').forEach(b=>b.onclick=()=>{
document.querySelectorAll('.tabs button,.scope').forEach(e=>e.classList.remove('on'));
b.classList.add('on');document.getElementById(b.dataset.t).classList.add('on')});"""


def render(tl: Timeline, misses: list[Miss], meta: dict | str | None = None) -> str:
    meta = {"source": meta} if isinstance(meta, str) else dict(meta or {})
    deadline_ns = meta["deadline_us"] * 1000 if meta.get("deadline_us") else None
    src = meta.get("source", "trace")
    head = (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><title>Jitterbug · {_e(src)}</title>{FONTS}'
            f'<style>{CSS}</style></head><body><div class="wrap">')
    case = (f'<div class="case"><span class="brand"><i></i>Jitterbug</span><span>QNX timing post-mortem</span>'
            f'<span class="mono">{_e(src)}</span><span class="sp"></span>'
            f'<span class="stamp{" ok" if not misses else ""}">{"Deadline missed" if misses else "All deadlines met"}'
            f'</span></div>')
    responses = meta.get("responses") or []
    stats = []
    if meta.get("cycles"):
        stats.append((f'{meta["cycles"]:,}', "cycles checked", ""))
    stats.append((f"{len(misses)}", "deadline misses", "red" if misses else ""))
    if meta.get("period_us"):
        stats.append((f'{meta["period_us"] / 1000:g} ms', "period", ""))
    if deadline_ns:
        stats.append((f"{deadline_ns / MS:g} ms", "deadline", ""))
    if responses:
        r = sorted(f - p for p, f in responses)
        stats.append((f"{_ms(r[len(r) // 2])} ms", "median response", ""))
        stats.append((f"{_ms(r[-1])} ms", "worst response", "red" if misses else ""))
    if meta.get("processes"):
        stats.append((f'{meta["processes"]}', "processes traced", ""))
    stat_html = '<div class="stats">' + "".join(f'<div class="stat"><b class="{c}">{_e(v)}</b><span>{_e(k)}</span></div>'
                                                 for v, k, c in stats) + "</div>"
    foot = (f'<footer>Every statement above is computed from the QNX kernel trace ({_e(meta.get("mode", ""))}). '
            f'Jitterbug · github.com/ItzAditya43/jitterbug</footer>')

    if not misses:
        who = meta.get("thread", "Every thread").split(" (")[0]
        body = (f'<h1 class="clean">{_e(who)} <mark>met every deadline</mark>.</h1>'
                f'<p class="sub">Nothing to explain in this trace.</p>{stat_html}')
        if responses and deadline_ns:
            body += f"<h2>Every cycle</h2><div class='panel'>{_seismograph(responses, deadline_ns)}</div>"
        return head + case + body + foot + "</div></body></html>"

    diag = {id(m): diagnose(tl, m) for m in misses}
    groups = summarize(tl, misses)
    d0, n0 = groups[0]
    mine = [m for m in misses if (diag[id(m)].kind, tuple(diag[id(m)].culprits)) == (d0.kind, tuple(d0.culprits))]
    worst = max(mine, key=lambda m: m.done_ns - m.planned_ns)
    parts = [case, f'<h1 class="verdict">{_verdict(tl, d0, n0, worst)}</h1>',
             f'<p class="sub">{_e(KIND_TITLE.get(d0.kind, d0.kind))} · {_e(meta.get("mode", ""))}</p>', stat_html,
             "<h2>Chain of blame</h2>" + _chain(tl, d0)]
    shown = sorted(mine, key=lambda m: -(m.done_ns - m.planned_ns))[:10]
    tabs = "".join(f'<button class="{"on" if i == 0 else ""}" data-t="sc{i}">#{i + 1} · '
                   f'{_ms(m.done_ns - m.planned_ns)} ms</button>' for i, m in enumerate(shown))
    scopes = "".join(_scope(tl, m, diag[id(m)], deadline_ns, i) for i, m in enumerate(shown))
    legend = ('<div class="legend"><span class="lg-run">running</span><span class="lg-ready">ready, waiting for the CPU'
              '</span><span class="lg-blk">blocked on another thread</span><span class="lg-idle">asleep / waiting for '
              'work</span><span class="lg-tick">1 ms clock tick</span></div>')
    parts.append(f'<h2>The missed cycle, as the kernel saw it</h2><div class="panel"><div class="tabs">{tabs}</div>'
                 f'{scopes}{legend}</div>')
    if responses and deadline_ns:
        parts.append(f"<h2>Every cycle</h2><div class='panel'>{_seismograph(responses, deadline_ns)}</div>")
    ex = "".join(f'<li><span class="n">EXHIBIT {chr(65 + i)}</span>{_e(x)}</li>' for i, x in enumerate(d0.evidence))
    parts.append(f'<h2>Evidence</h2><ul class="ex">{ex}</ul>')
    parts.append(f'<h2>The fix</h2><div class="rx">{_fix_html(d0.fix)}</div>')
    if len(groups) > 1:
        rest = "".join(f'<li><span class="k">{_e(KIND_TITLE.get(d.kind, d.kind))} ×{n}</span>{_e(d.summary)}</li>'
                       for d, n in groups[1:])
        parts.append(f'<h2>Other misses</h2><ul class="others">{rest}</ul>')
    parts.append(foot)
    return head + "".join(parts) + f"</div><script>{JS}</script></body></html>"
