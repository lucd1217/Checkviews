"""Run timing and time-left estimates.

Each channel's run_meta.json keeps "recent_runs": the last 10 successful runs as {videos, seconds}.
The median seconds per video predicts the next run. During a run, the live pace is blended in as
progress grows.
"""
import json
from pathlib import Path
from statistics import median

KEEP = 10            # runs kept
LIVE_FROM = 0.10     # fraction of work done before the live pace is used
META = "run_meta.json"
LEGACY = "run_times.json"   # previous file for recent runs


def _read(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError):
        return default


def _load(base_dir):
    """Recent runs from run_meta.json, or from run_times.json if not migrated yet."""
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
    """Record one successful run."""
    if not videos or seconds <= 0:
        return
    _store(base_dir, (_load(base_dir) + [{"videos": int(videos), "seconds": round(seconds, 1)}])[-KEEP:])


def migrate_legacy(base_dir):
    """Copy run_times.json into run_meta.json if not already there."""
    base_dir = Path(base_dir)
    if (base_dir / LEGACY).exists() and not isinstance(_read(base_dir / META, {}).get("recent_runs"), list):
        _store(base_dir, _load(base_dir)[-KEEP:])


def seconds_per_video(base_dir):
    """Median seconds per video over recent runs, or None."""
    rates = [r["seconds"] / r["videos"] for r in _load(base_dir)
             if r.get("videos") and r.get("seconds")]
    return median(rates) if rates else None


def expected_videos(base_dir):
    """Expected video count: the number ACTIVE in the last run."""
    state = _read(Path(base_dir) / "video_history.json", None)
    if not isinstance(state, dict):
        return None
    return sum(1 for v in state.values() if v.get("status") == "ACTIVE") or None


def remaining(rate, total, elapsed, done=None, offset=0.0):
    """Estimated seconds left, or None if there is no basis for one.

    rate: typical seconds per video.  total: videos in this run.  elapsed: seconds since start.
    done: videos finished.  offset: seconds spent on setup before the counted work began.
    """
    est = rate * total if rate and total else None          # prediction from past runs
    if done and total and done / total >= LIVE_FROM:
        frac = min(done / total, 1.0)
        live = offset + max(0.0, elapsed - offset) / frac    # estimate from this run's pace
        est = live if est is None else (1 - frac) * est + frac * live
    return None if est is None else max(0.0, est - elapsed)


def fmt(seconds):
    """Format seconds as text such as 'about 2m 05s left'."""
    if seconds is None:
        return ""
    s = int(round(seconds))
    if s < 5:
        return "almost done"
    if s < 60:
        return f"about {s}s left"
    return f"about {s // 60}m {s % 60:02d}s left"
