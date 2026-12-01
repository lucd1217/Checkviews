"""Remembers how long recent runs took, so the progress window can show a time-left countdown.

Each channel's run_meta.json keeps "recent_runs": the last 10 successful runs as {videos, seconds}.
The typical seconds-per-video (the median, so one throttled run doesn't skew it) predicts the next
run. Once a run is under way, its own live pace is blended in, so the estimate corrects itself if the
network is faster or slower than usual today. That live pace is also what covers connection speed:
no separate speed test is needed.
"""
import json
from pathlib import Path
from statistics import median

KEEP = 10            # how many past runs to remember
LIVE_FROM = 0.10     # start trusting the run's own pace once this fraction of the work is done
META = "run_meta.json"
LEGACY = "run_times.json"   # where these used to live, before they moved into run_meta.json


def _read(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError):
        return default


def _load(base_dir):
    """The remembered runs: from run_meta.json, or from the old run_times.json if not moved yet."""
    meta = _read(Path(base_dir) / META, {})
    runs = meta.get("recent_runs") if isinstance(meta, dict) else None
    if not isinstance(runs, list):
        runs = _read(Path(base_dir) / LEGACY, [])
    return [r for r in runs if isinstance(r, dict)] if isinstance(runs, list) else []


def _store(base_dir, runs):
    path = Path(base_dir) / META
    meta = _read(path, {})
    meta = meta if isinstance(meta, dict) else {}
    meta["recent_runs"] = runs
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, indent=2))
    tmp.replace(path)


def log_run(base_dir, videos, seconds):
    """Record one successful run (how many videos it handled and how long it took)."""
    if not videos or seconds <= 0:
        return
    _store(base_dir, (_load(base_dir) + [{"videos": int(videos), "seconds": round(seconds, 1)}])[-KEEP:])


def migrate_legacy(base_dir):
    """Copy the old run_times.json into run_meta.json (once). The caller archives the old file."""
    base_dir = Path(base_dir)
    if (base_dir / LEGACY).exists() and not isinstance(_read(base_dir / META, {}).get("recent_runs"), list):
        _store(base_dir, _load(base_dir)[-KEEP:])


def seconds_per_video(base_dir):
    """Typical seconds per video over the remembered runs, or None if there are none yet."""
    rates = [r["seconds"] / r["videos"] for r in _load(base_dir)
             if r.get("videos") and r.get("seconds")]
    return median(rates) if rates else None


def expected_videos(base_dir):
    """How many videos a run will probably handle: what was ACTIVE last time."""
    state = _read(Path(base_dir) / "video_history.json", None)
    if not isinstance(state, dict):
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
