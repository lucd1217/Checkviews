"""HTML report of charts, written to graphs.html.

Charts are inline SVG built from each channel's logs, so no libraries are needed. The report is
built on demand and reads local files only.
"""
import html
import math
from datetime import datetime, timedelta
from pathlib import Path

import channels as ch_lib
import history
import timing
from trackerlib import load_json, parse_views

BASE_DIR = Path(__file__).parent
REPORT = BASE_DIR / "graphs.html"

TOP_VIDEOS = 10    # bars per ranking
CURVES = 15        # videos per growth-curve chart
HEAT_ROWS = 25     # videos in the heatmap
HEAT_COLS = 30     # runs in the heatmap
SPARKS = 15        # videos in the sparkline table
WEEKS = 26         # weeks in the posting chart

CSS = """
:root{--bg:#fafafa;--card:#fff;--ink:#1c1c1e;--muted:#6b6b72;--grid:#e6e6ea;--axis:#b9b9c0;
--sunken:#efeff3;--line:#e2e2e8;--c0:#2f6df6;--c1:#d9622b;--c2:#1f9d6b;--c3:#a64ca6;--c4:#b8901b;
--c5:#2aa7c9;--c6:#d1476b;--c7:#6f7380}
@media (prefers-color-scheme:dark){:root{--bg:#141417;--card:#1d1d22;--ink:#ececf0;--muted:#9a9aa5;
--grid:#2b2b32;--axis:#4a4a55;--sunken:#26262c;--line:#2e2e35;--c0:#6c97ff;--c1:#f08a55;--c2:#4cc896;
--c3:#cf7fcf;--c4:#e0b84a;--c5:#5ccbe8;--c6:#f0789a;--c7:#9ca0ad}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 -apple-system,system-ui,sans-serif}
main{max-width:1120px;margin:0 auto;padding:24px 16px 48px}
h1{font-size:24px;margin:0 0 4px}
h2{font-size:18px;margin:36px 0 4px}
h3{font-size:15px;margin:0 0 2px}
.sub,.note{color:var(--muted);font-size:13px;margin:0 0 10px}
.grid2{display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(min(100%,480px),1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;min-width:0}
.wide{grid-column:1/-1}
svg{display:block;width:100%;height:auto}
.tick{font:11px system-ui,sans-serif;fill:var(--muted)}
.lab{font:12px system-ui,sans-serif;fill:var(--ink)}
.axis{stroke:var(--axis);stroke-width:1}
.grid{stroke:var(--grid);stroke-width:1}
.cell{fill:var(--sunken)}
.legend{display:flex;flex-wrap:wrap;gap:6px 16px;margin-top:8px;font-size:13px}
.legend i{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px}
.empty{color:var(--muted);font-size:13px;margin:8px 0}
table{width:100%;border-collapse:collapse;font-size:13px}
td,th{padding:4px 6px;border-top:1px solid var(--line);text-align:left;vertical-align:middle}
th{border-top:0;color:var(--muted);font-weight:500}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
"""


# ---------------- helpers ----------------

def esc(s):
    return html.escape(str(s), quote=True)


def short(n):
    n = float(n)
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(n) >= limit:
            return f"{n / limit:.1f}".rstrip("0").rstrip(".") + suffix
    return f"{n:.0f}"


def trunc(text, n):
    return text if len(text) <= n else text[:n - 1] + "…"


def empty(msg):
    return f'<p class="empty">{esc(msg)}</p>'


def card(title, note, body, wide=False):
    return (f'<section class="card{" wide" if wide else ""}"><h3>{esc(title)}</h3>'
            f'<p class="note">{esc(note)}</p>{body}</section>')


def section(title, blurb, cards):
    return f'<h2>{esc(title)}</h2><p class="sub">{esc(blurb)}</p><div class="grid2">{"".join(cards)}</div>'


def legend(cs):
    return '<div class="legend">' + "".join(
        f'<span><i style="background:{c["color"]}"></i>{esc(c["label"])}</span>' for c in cs) + "</div>"


def nice_ticks(lo, hi, n=5):
    """Round tick values covering [lo, hi], step at least 1."""
    if hi <= lo:
        hi = lo + 1
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = max(1, next(m * mag for m in (1, 2, 5, 10) if m * mag >= raw))
    return [k * step for k in range(math.floor(lo / step), math.ceil(hi / step) + 1)]


def time_axis(times):
    """(start, end, ticks, formatter) for an axis of epoch seconds."""
    lo, hi = min(times), max(times)
    if hi - lo < 3600:
        lo, hi = lo - 1800, hi + 1800
    span = hi - lo
    fmt = "%b %d %H:%M" if span < 2 * 86400 else "%b %d" if span < 365 * 86400 else "%b %Y"
    ticks = [lo + span * i / 4 for i in range(5)]
    return lo, hi, ticks, lambda t: datetime.fromtimestamp(t).strftime(fmt)


def when(t):
    return datetime.fromtimestamp(t).strftime("%b %d %H:%M")


class Plot:
    """Axes, gridlines and coordinate mapping for one chart."""

    def __init__(self, x0, x1, y0, y1, xfmt, yfmt, xticks=None, yticks=None, ylog=False,
                 w=760, h=320, left=58, right=26, top=12, bottom=40, xlabel="", ylabel=""):
        self.w, self.h, self.left, self.right, self.top, self.bottom = w, h, left, right, top, bottom
        self.xfmt, self.yfmt, self.ylog = xfmt, yfmt, ylog
        self.xlabel, self.ylabel = xlabel, ylabel
        self.xt = xticks or nice_ticks(x0, x1)
        self.x0, self.x1 = (x0, x1) if xticks else (self.xt[0], self.xt[-1])
        if ylog:
            lo, hi = math.floor(math.log10(y0)), math.ceil(math.log10(y1))
            hi = max(hi, lo + 1)
            self.yt = [10 ** k for k in range(lo, hi + 1)]
            self.y0, self.y1 = lo, hi
        else:
            self.yt = yticks or nice_ticks(y0, y1)
            self.y0, self.y1 = self.yt[0], self.yt[-1]

    def x(self, v):
        return self.left + (v - self.x0) / (self.x1 - self.x0) * (self.w - self.left - self.right)

    def y(self, v):
        if self.ylog:
            v = math.log10(max(v, 10 ** self.y0))
        frac = (v - self.y0) / (self.y1 - self.y0)
        return self.h - self.bottom - frac * (self.h - self.bottom - self.top)

    def frame(self):
        out = []
        for t in self.yt:
            yy = self.y(t)
            out.append(f'<line x1="{self.left}" x2="{self.w - self.right}" y1="{yy:.1f}" y2="{yy:.1f}" class="grid"/>')
            out.append(f'<text x="{self.left - 8}" y="{yy + 4:.1f}" text-anchor="end" class="tick">'
                       f'{esc(self.yfmt(t))}</text>')
        base = self.h - self.bottom
        out.append(f'<line x1="{self.left}" x2="{self.w - self.right}" y1="{base}" y2="{base}" class="axis"/>')
        for t in self.xt:
            out.append(f'<text x="{self.x(t):.1f}" y="{base + 16}" text-anchor="middle" class="tick">'
                       f'{esc(self.xfmt(t))}</text>')
        if self.xlabel:
            out.append(f'<text x="{(self.left + self.w - self.right) / 2:.0f}" y="{self.h - 4}" '
                       f'text-anchor="middle" class="tick">{esc(self.xlabel)}</text>')
        if self.ylabel:
            cy = (self.top + base) / 2
            out.append(f'<text transform="translate(12 {cy:.0f}) rotate(-90)" text-anchor="middle" '
                       f'class="tick">{esc(self.ylabel)}</text>')
        return "".join(out)

    def svg(self, inner, label):
        return f'<svg viewBox="0 0 {self.w} {self.h}" role="img" aria-label="{esc(label)}">{self.frame()}{inner}</svg>'


def dot(p, x, y, color, r=3.5, opacity=1.0, tip=""):
    title = f"<title>{esc(tip)}</title>" if tip else ""
    return (f'<circle cx="{p.x(x):.1f}" cy="{p.y(y):.1f}" r="{r}" fill="{color}" '
            f'fill-opacity="{opacity}">{title}</circle>')


def line(p, pts, color, width=2, opacity=1.0, tip="", dots=True):
    out = []
    if len(pts) > 1:
        coords = " ".join(f"{p.x(x):.1f},{p.y(y):.1f}" for x, y in pts)
        title = f"<title>{esc(tip)}</title>" if tip else ""
        out.append(f'<polyline points="{coords}" fill="none" stroke="{color}" stroke-width="{width}" '
                   f'stroke-opacity="{opacity}" stroke-linejoin="round">{title}</polyline>')
    if dots and len(pts) <= 40:
        out += [dot(p, x, y, color, r=3, opacity=opacity, tip=f"{tip}  {when(x) if x > 1e9 else ''}  {y:,.0f}".strip())
                for x, y in pts]
    return "".join(out)


# ---------------- data ----------------

def collect(selected):
    out = []
    for i, ch in enumerate(selected):
        d = BASE_DIR / ch["dir"]
        meta = load_json(d / "run_meta.json", {})
        out.append({
            "ch": ch, "dir": d, "platform": ch["platform"], "label": ch_lib.label(ch),
            "color": f"var(--c{i % 8})",
            "entries": history.load(d),
            "state": load_json(d / "video_history.json", {}),
            "runs": meta.get("recent_runs") or [],
        })
    return out


def caption(c, vid):
    return (c["state"].get(vid) or {}).get("caption") or f"video {vid}"


def live_videos(c):
    """[(video id, views)] for videos counted in the channel total, most viewed first."""
    keep_missing = history.counts_missing(c["platform"])
    rows = []
    for vid, v in c["state"].items():
        status = v.get("status")
        n = parse_views(v.get("views"))
        if n is not None and (status == "ACTIVE" or (keep_missing and status == "MISSING")):
            rows.append((vid, n))
    return sorted(rows, key=lambda r: -r[1])


def video_series(c, vid):
    return [(e["at"].timestamp(), e["views"][vid]) for e in c["entries"] if vid in e["views"]]


# ---------------- charts ----------------

def totals_chart(cs, h=320, show_legend=True):
    series = [(c, [(e["at"].timestamp(), history.total_of(e, c["platform"])) for e in c["entries"]])
              for c in cs if c["entries"]]
    if not series:
        return empty("No history recorded yet.")
    x0, x1, xt, xf = time_axis([t for _, pts in series for t, _ in pts])
    p = Plot(x0, x1, 0, max(v for _, pts in series for _, v in pts), xf, short, xticks=xt, h=h, ylabel="views")
    inner = "".join(line(p, pts, c["color"], tip=c["label"]) for c, pts in series)
    return p.svg(inner, "Total views over time") + (legend(cs) if show_legend and len(cs) > 1 else "")


def panel_note(c):
    pts = [history.total_of(e, c["platform"]) for e in c["entries"]]
    if not pts:
        return "no history yet"
    note = f"{pts[-1]:,} views"
    if len(pts) > 1:
        note += f", {pts[-1] - pts[0]:+,} since {c['entries'][0]['at'].astimezone():%b %d}"
    return note


def hbars(items, color):
    if not items:
        return empty("Nothing to show yet.")
    w, rowh, lw = 760, 26, 250
    top = max(v for _, v, _ in items) or 1
    out = []
    for k, (label, value, tip) in enumerate(items):
        y = 4 + k * rowh
        bw = (w - lw - 90) * value / top
        out.append(f'<text x="{lw - 8}" y="{y + 16}" text-anchor="end" class="lab">{esc(trunc(label, 34))}</text>')
        out.append(f'<rect x="{lw}" y="{y + 4}" width="{max(bw, 1):.1f}" height="{rowh - 10}" rx="2" '
                   f'fill="{color}"><title>{esc(tip)}</title></rect>')
        out.append(f'<text x="{lw + bw + 6:.1f}" y="{y + 16}" class="tick">{value:,}</text>')
    h = len(items) * rowh + 8
    return f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="Ranking">{"".join(out)}</svg>'


def top_by_views(c):
    items = [(caption(c, vid), n, f"{caption(c, vid)}: {n:,}") for vid, n in live_videos(c)[:TOP_VIDEOS]]
    return hbars(items, c["color"])


def top_by_gain(c):
    if len(c["entries"]) < 2:
        return empty("Needs at least 2 runs.")
    base = c["entries"][0]["views"]
    gains = sorted(((vid, n - base.get(vid, 0)) for vid, n in live_videos(c)), key=lambda r: -r[1])
    items = [(caption(c, vid), g, f"{caption(c, vid)}: +{g:,}") for vid, g in gains[:TOP_VIDEOS] if g > 0]
    return hbars(items, c["color"])


def growth_curves(c):
    p_pts = []
    for vid, n in live_videos(c)[:CURVES]:
        ts = (c["state"].get(vid) or {}).get("timestamp")
        if not ts:
            continue
        pts = [((t - ts) / 86400, v) for t, v in video_series(c, vid) if t >= ts]
        if pts:
            p_pts.append((vid, pts))
    if not p_pts:
        return empty("No videos with an upload date and history yet.")
    xmax = max(x for _, pts in p_pts for x, _ in pts)
    ymax = max(v for _, pts in p_pts for _, v in pts)
    p = Plot(0, xmax, 0, ymax, lambda d: f"{d:g}d", short, xlabel="days since upload", ylabel="views")
    return p.svg("".join(line(p, pts, c["color"], width=1.6, opacity=0.6, tip=caption(c, vid), dots=False)
                         + dot(p, *pts[-1], c["color"], r=3, opacity=0.9,
                               tip=f"{caption(c, vid)}: {pts[-1][1]:,} views at {pts[-1][0]:.1f} days")
                         for vid, pts in p_pts), "Growth curves")


def age_scatter(cs):
    pts = []
    now = datetime.now().timestamp()
    for c in cs:
        for vid, n in live_videos(c):
            ts = (c["state"].get(vid) or {}).get("timestamp")
            if ts and n > 0:
                pts.append((c, vid, (now - ts) / 86400, n))
    if not pts:
        return empty("No videos with an upload date yet.")
    p = Plot(0, max(a for _, _, a, _ in pts), min(n for *_, n in pts), max(n for *_, n in pts),
             lambda d: f"{d:g}d", short, ylog=True, xlabel="days since upload", ylabel="views (log scale)")
    inner = "".join(dot(p, a, n, c["color"], r=4, opacity=0.6, tip=f"{caption(c, vid)}: {n:,} views, {a:.0f} days old")
                    for c, vid, a, n in pts)
    return p.svg(inner, "Views against video age") + (legend(cs) if len(cs) > 1 else "")


def cadence(c):
    es = c["entries"]
    monday = lambda d: d - timedelta(days=d.weekday())
    first = monday(datetime.now().astimezone().date()) - timedelta(weeks=WEEKS - 1)
    week = lambda d: (monday(d) - first).days // 7

    uploads = [0] * WEEKS
    for v in c["state"].values():
        if v.get("timestamp"):
            k = week(datetime.fromtimestamp(v["timestamp"]).date())
            if 0 <= k < WEEKS:
                uploads[k] += 1
    gained = [None] * WEEKS
    for i in range(1, len(es)):
        s = history.run_summary(es, c["platform"], i)
        k = week(es[i]["at"].astimezone().date())
        if s and 0 <= k < WEEKS:
            gained[k] = (gained[k] or 0) + s["growth"] + s["new_views"]

    ticks = list(range(0, WEEKS, 5))
    xf = lambda k: (first + timedelta(weeks=int(k))).strftime("%b %d")

    def bars(values, label):
        top = max([v for v in values if v] or [0])
        p = Plot(0, WEEKS, 0, top, xf, short, xticks=ticks, h=170, ylabel=label)
        inner = ""
        for k, v in enumerate(values):
            if v is None:
                continue
            x0, x1 = p.x(k + 0.12), p.x(k + 0.88)
            inner += (f'<rect x="{x0:.1f}" y="{p.y(v):.1f}" width="{x1 - x0:.1f}" height="{p.y(0) - p.y(v):.1f}" '
                      f'fill="{c["color"]}"><title>week of {esc(xf(k))}: {v:,}</title></rect>')
        return p.svg(inner, label)

    return bars(uploads, "uploads per week") + bars(gained, "views gained per week")


def heatmap(c):
    es = c["entries"]
    if len(es) < 2:
        return empty("Needs at least 2 runs.")
    es = es[-(HEAT_COLS + 1):]
    vids = [vid for vid, _ in live_videos(c)[:HEAT_ROWS]]
    gains = {vid: [(max(0, b["views"][vid] - a["views"][vid]) if vid in a["views"] and vid in b["views"] else None)
                   for a, b in zip(es, es[1:])] for vid in vids}
    top = max([g for row in gains.values() for g in row if g] or [1])
    label_w, rowh, w = 200, 18, 760
    cols = len(es) - 1
    cw = min(28, (w - label_w - 10) / cols)
    out = []
    for r, vid in enumerate(vids):
        y = 6 + r * rowh
        out.append(f'<text x="{label_w - 8}" y="{y + 13}" text-anchor="end" class="lab">'
                   f'{esc(trunc(caption(c, vid), 28))}</text>')
        for j, g in enumerate(gains[vid]):
            x = label_w + j * cw
            out.append(f'<rect x="{x:.1f}" y="{y}" width="{cw - 2:.1f}" height="{rowh - 2}" rx="2" class="cell"/>')
            if g:
                out.append(f'<rect x="{x:.1f}" y="{y}" width="{cw - 2:.1f}" height="{rowh - 2}" rx="2" '
                           f'fill="{c["color"]}" fill-opacity="{0.12 + 0.88 * math.sqrt(g / top):.2f}">'
                           f'<title>{esc(caption(c, vid))}: +{g:,} by {es[j + 1]["at"].astimezone():%b %d %H:%M}'
                           f'</title></rect>')
    base = 6 + len(vids) * rowh + 14
    out.append(f'<text x="{label_w}" y="{base}" class="tick">{es[1]["at"].astimezone():%b %d}</text>')
    out.append(f'<text x="{label_w + cols * cw - 2:.1f}" y="{base}" text-anchor="end" class="tick">'
               f'{es[-1]["at"].astimezone():%b %d}</text>')
    return f'<svg viewBox="0 0 {w} {base + 8}" role="img" aria-label="Heatmap">{"".join(out)}</svg>'


def runtime_chart(cs):
    pts = [(c, r["videos"], r["seconds"]) for c in cs for r in c["runs"]
           if isinstance(r, dict) and r.get("videos") and r.get("seconds")]
    if not pts:
        return empty("No timed runs recorded yet.")
    p = Plot(0, max(v for _, v, _ in pts), 0, max(s for *_, s in pts), lambda v: f"{v:g}", lambda s: f"{s:g}s",
             xlabel="videos looked up", ylabel="run time")
    inner = "".join(dot(p, v, s, c["color"], r=4.5, opacity=0.75,
                        tip=f'{c["label"]}: {v} videos in {s:g}s ({s / v:.2f}s per video)') for c, v, s in pts)
    return p.svg(inner, "Run time against videos looked up") + (legend(cs) if len(cs) > 1 else "")


def sparkline(values, color):
    if len(values) < 2:
        return "–"
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1
    pts = " ".join(f"{3 + 114 * i / (len(values) - 1):.1f},{23 - 20 * (v - lo) / span:.1f}"
                   for i, v in enumerate(values))
    return (f'<svg viewBox="0 0 120 26" width="120" height="26" role="img" aria-label="trend">'
            f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="1.8" stroke-linejoin="round"/></svg>')


def spark_table(c):
    rows = []
    deltas = history.last_run_deltas(c["entries"])
    for vid, n in live_videos(c)[:SPARKS]:
        series = [v for _, v in video_series(c, vid)][-HEAT_COLS:]
        d = deltas.get(vid)
        rows.append(f'<tr><td>{esc(trunc(caption(c, vid), 36))}</td><td class="n">{n:,}</td>'
                    f'<td class="n">{f"+{d:,}" if isinstance(d, int) else ""}</td>'
                    f'<td>{sparkline(series, c["color"])}</td></tr>')
    if not rows:
        return empty("No videos yet.")
    return ('<table><tr><th>Video</th><th class="n">Views</th><th class="n">Last run</th><th>Trend</th></tr>'
            + "".join(rows) + "</table>")


# ---------------- page ----------------

def build(selected):
    """Write graphs.html for the selected channels and return its path."""
    cs = collect(selected)
    names = ", ".join(c["label"] for c in cs)

    parts = [section("Growth", "Total views per channel over time, from the run log.", [
        card("Total views over time", "One line per channel, shared scale.", totals_chart(cs), wide=True),
        *([card(c["label"], panel_note(c), totals_chart([c], h=200, show_legend=False)) for c in cs]
          if len(cs) > 1 else [])])]

    parts.append(section("Videos", "Which videos carry each channel.", [
        *[card(f'{c["label"]}: top videos by views', f"Top {TOP_VIDEOS} by current views.", top_by_views(c)) for c in cs],
        *[card(f'{c["label"]}: top videos by views gained', "Views gained since the first record.", top_by_gain(c))
          for c in cs],
        *[card(f'{c["label"]}: video trends', "Views at each recorded run.", spark_table(c)) for c in cs]]))

    parts.append(section("Growth and age", "How videos grow after upload and whether older videos still earn.", [
        *[card(f'{c["label"]}: growth curves', f"Top {CURVES} videos; each line is views against days since upload.",
               growth_curves(c)) for c in cs],
        card("Views against video age", "Each dot is one video. Vertical axis is a log scale.", age_scatter(cs), wide=True)]))

    parts.append(section("Posting and growth", "Uploads per week against views gained that week.", [
        card(f'{c["label"]}: upload cadence', "Views gained are counted in the week of each run, so gaps between "
             "runs land in one bar.", cadence(c)) for c in cs]))

    parts.append(section("Activity", "Darker cells mean more views gained between two runs.", [
        card(f'{c["label"]}: heatmap', f"Top {HEAT_ROWS} videos by views, last {HEAT_COLS} runs.", heatmap(c), wide=True)
        for c in cs]))

    rates = [f'{c["label"]}: {r:.2f}s per video' for c in cs
             if (r := timing.seconds_per_video(c["dir"])) is not None]
    parts.append(section("Tool performance", "Run time against videos looked up.", [
        card("Run time against videos looked up", "Median: " + "; ".join(rates) if rates else "Last 10 runs per channel.",
             runtime_chart(cs), wide=True)]))

    page = (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>Channel graphs</title>'
            f'<style>{CSS}</style></head><body><main><h1>Channel graphs</h1>'
            f'<p class="sub">{esc(names)} · built {datetime.now():%b %d, %Y %H:%M}</p>{"".join(parts)}</main></body></html>')
    REPORT.write_text(page, encoding="utf-8")
    return REPORT


if __name__ == "__main__":
    print(build(ch_lib.last_selected(ch_lib.load())))
