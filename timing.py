"""Remembers how long recent runs took, so the progress window can show a time-left countdown.

Each channel folder keeps run_times.json: the last 10 successful runs as {videos, seconds}. The
typical seconds-per-video (the median, so one throttled run doesn't skew it) predicts the next run.
Once a run is under way, its own live pace is blended in, so the estimate corrects itself if the
network is faster or slower than usual today. That live pace is also what covers connection speed:
no separate speed test is needed.
"""
import json
from pathlib import Path
from statistics import median

KEEP = 10            # how many past runs to remember
LIVE_FROM = 0.10     # start trusting the run's own pace once this fraction of the work is done
FILE = "run_times.json"


def _load(base_dir):
    try:
        runs = json.loads((Path(base_dir) / FILE).read_text())
        return [r for r in runs if isinstance(r, dict)] if isinstance(runs, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def log_run(base_dir, videos, seconds):
    """Record one successful run (how many videos it handled and how long it took)."""
    if not videos or seconds <= 0:
        return
    path = Path(base_dir) / FILE
    runs = (_load(base_dir) + [{"videos": int(videos), "seconds": round(seconds, 1)}])[-KEEP:]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(runs, indent=1))
    tmp.replace(path)


def seconds_per_video(base_dir):
    """Typical seconds per video over the remembered runs, or None if there are none yet."""
    rates = [r["seconds"] / r["videos"] for r in _load(base_dir)
             if r.get("videos") and r.get("seconds")]
    return median(rates) if rates else None


def expected_videos(base_dir):
    """How many videos a run will probably handle: what was ACTIVE last time."""
    try:
        state = json.loads((Path(base_dir) / "video_history.json").read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return sum(1 for v in state.values() if v.get("status") == "ACTIVE") or None


def remaining(rate, total, elapsed, done=None, offset=0.0):
    """Seconds left, or None if there's nothing to base a guess on yet.

    rate: typical seconds per video (or None).  total: videos this run will handle.
    elapsed: seconds since the run started.  done: videos finished so far.
    offset: seconds spent before the counted work began (listing, cookie check), so that
    setup time isn't mistaken for slow per-video progress.
    """
    est = rate * total if rate and total else None          # the prediction from past runs
    if done and total and done / total >= LIVE_FROM:
        frac = min(done / total, 1.0)
        live = offset + max(0.0, elapsed - offset) / frac    # what this run's own pace implies
        est = live if est is None else (1 - frac) * est + frac * live
    return None if est is None else max(0.0, est - elapsed)


def fmt(seconds):
    """'about 2m 05s left' style text."""
    if seconds is None:
        return ""
    s = int(round(seconds))
    if s < 5:
        return "almost done"
    if s < 60:
        return f"about {s}s left"
    return f"about {s // 60}m {s % 60:02d}s left"
