import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import channels as ch_lib  # noqa: E402
from trackerlib import report, run_platform, stream_json  # noqa: E402

WORKERS = 3              # parallel lookup batches without cookies (kept low to avoid rate limits)
WORKERS_WITH_COOKIES = 3  # parallel lookup batches in cookie mode (each process spends ~5s of CPU loading cookies)
MIN_CHUNK = 5            # minimum batch size: loading browser cookies costs ~5s per process, so each process handles
                         # a batch, sized so every worker gets one
EXTRACTOR_ARGS = ["--extractor-args", "youtube:skip=dash,hls,translated_subs"]  # skip manifests that aren't needed
# Formats aren't needed (view counts only). Resolving them starts a JavaScript engine (Deno) per
# video for YouTube's n challenge: ~1 CPU-second per video, and it often fails. Disabling it
# returns the same view counts for much less CPU.
NO_FORMATS_ARGS = ["--no-js-runtimes", "--ignore-no-formats-error"]
BLOCKED_CHUNKS = 2       # empty throttled batches with no successes before stopping (blocked)
# Browsers whose cookies can be used, in order. Only installed ones are tried; the first
# working one is used for the run.
COOKIE_BROWSERS = [
    ("chrome", "Google Chrome"),
    ("brave", "Brave Browser"),
    ("edge", "Microsoft Edge"),
    ("firefox", "Firefox"),
    ("safari", "Safari"),
]
PROBE_TIMEOUT = 90       # the first cookie use can wait on a macOS Keychain prompt
LOOKUP_RETRIES = 3
BACKOFF_SECONDS = 6      # wait grows with each retry after a throttled lookup
BLOCKED_AFTER = 6        # throttled lookups with no successes before stopping (blocked)
THROTTLE_MARKERS = ("429", "Too Many Requests", "Sign in to confirm", "not a bot")


class Blocked(RuntimeError):
    pass


# ---------------- FETCH ----------------

def list_shorts(channel, cwd):
    """Fast pass: ids and titles. View counts here are rounded and not used."""
    items = []

    def on_item(data):
        if data.get("id"):
            items.append(data)
            report("Listing Shorts", len(items), None)

    stream_json(
        [
            "yt-dlp",
            "--ignore-errors",
            "--dump-json",
            "--flat-playlist",
            "--match-filter", "duration <= 60",
            f"{channel['url']}/shorts",
        ],
        cwd, on_item,
    )
    return items


def lookup(vid, cwd, browser=None, timeout=120, retries=None):
    """Slow pass: exact view count and upload date for one video.

    browser: if set, use that browser's YouTube cookies for this lookup.

    Returns (data, throttled). data is None if the video couldn't be fetched; throttled says
    whether YouTube was blocking the request (as opposed to the video being gone).
    """
    throttled = False
    retries = retries or LOOKUP_RETRIES
    cookie_args = ["--cookies-from-browser", browser] if browser else []
    for attempt in range(1, retries + 1):
        try:
            proc = subprocess.run(
                [
                    "yt-dlp", "--ignore-errors", "--no-warnings", *EXTRACTOR_ARGS, *NO_FORMATS_ARGS,
                    *cookie_args, "--dump-json", f"https://www.youtube.com/shorts/{vid}",
                ],
                capture_output=True, text=True, cwd=cwd, timeout=timeout,
            )
            if proc.stdout.strip():
                return json.loads(proc.stdout.splitlines()[0]), False
            throttled = any(m in proc.stderr for m in THROTTLE_MARKERS)
        except (subprocess.TimeoutExpired, json.JSONDecodeError):
            throttled = False
        if attempt < retries and throttled:
            time.sleep(BACKOFF_SECONDS * attempt)
        elif not throttled:
            break  # video unavailable: retrying won't help
    return None, throttled


def lookup_batch(vids, cwd, browser=None, on_found=None):
    """One yt-dlp process for many videos. Returns ({video_id: data}, throttled).

    Failed videos are absent from the dict; throttled says whether YouTube's block markers
    appeared in the output. on_found(data) is called as each video's data arrives.
    """
    cookie_args = ["--cookies-from-browser", browser] if browser else []
    cmd = ["yt-dlp", "--ignore-errors", "--no-warnings", *EXTRACTOR_ARGS, *NO_FORMATS_ARGS, *cookie_args,
           "--dump-json", *[f"https://www.youtube.com/shorts/{v}" for v in vids]]
    found = {}

    def on_json(data):
        if data.get("id") and data.get("view_count") is not None:
            found[data["id"]] = data
            if on_found:
                on_found(data)

    # on timeout, results received so far are kept
    _rc, other = stream_json(cmd, cwd, on_json, timeout=PROBE_TIMEOUT + 30 * len(vids))
    return found, any(m in line for line in other for m in THROTTLE_MARKERS)


def installed_cookie_browsers():
    found = []
    for key, app in COOKIE_BROWSERS:
        if any((Path(root) / f"{app}.app").exists() for root in ("/Applications", str(Path.home() / "Applications"))):
            found.append(key)
    return found


def pick_cookie_browser(vid, cwd):
    """Try each installed browser's cookies on one lookup; return the first that works, else None."""
    for browser in installed_cookie_browsers():
        data, _throttled = lookup(vid, cwd, browser=browser, timeout=PROBE_TIMEOUT, retries=1)
        if data and data.get("view_count") is not None:
            return browser
        print(f"   (couldn't use {browser} cookies; trying next option)")
    return None


def to_timestamp(data):
    if data.get("timestamp"):
        return data["timestamp"]
    d = data.get("upload_date")  # YYYYMMDD
    if d:
        return int(datetime.strptime(d, "%Y%m%d").replace(tzinfo=timezone.utc).timestamp())
    return None


def make_fetch(channel, base_dir):

    def fetch():
        report("Listing Shorts", 0, None)
        flat = list_shorts(channel, base_dir)
        if not flat:
            raise RuntimeError("channel listing returned no shorts")

        # Plain lookups first: loading browser cookies costs ~5s of CPU per yt-dlp process, more than
        # the lookups. Cookies are used only as a fallback if YouTube blocks plain lookups.
        browser = None

        ids = [f["id"] for f in flat]
        found = {}                      # video id -> yt-dlp data
        lock = threading.Lock()
        state = {"empty_throttled": 0, "throttled": False}
        workers = WORKERS

        total = len(ids)
        report("Looking up videos", 0, total)

        def note_found(data):
            with lock:
                found[data["id"]] = data
                report("Looking up videos", len(found), total)   # progress tick per video

        def run_chunk(chunk, mode):
            with lock:
                if not found and state["empty_throttled"] >= BLOCKED_CHUNKS:
                    return  # blocked: stop sending requests
            got, throttled = lookup_batch(chunk, base_dir, browser=mode, on_found=note_found)
            with lock:
                found.update(got)
                if throttled:
                    state["throttled"] = True
                if throttled and not got:
                    state["empty_throttled"] += 1

        def run_pass(todo, mode):
            size = max(MIN_CHUNK, -(-len(todo) // workers))   # ceil(videos / workers)
            chunks = [todo[i:i + size] for i in range(0, len(todo), size)]
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(lambda c: run_chunk(c, mode), chunks))

        run_pass(ids, browser)
        missing = [i for i in ids if i not in found]
        if missing and found and state["throttled"]:
            time.sleep(BACKOFF_SECONDS)          # pause before retrying
        if missing and (found or not state["throttled"]):
            run_pass(missing, browser)           # second pass, same method
            missing = [i for i in ids if i not in found]
        if missing and browser and (found or not state["throttled"]):
            run_pass(missing, None)              # cookies missed these: plain method

        if not found and state["throttled"]:
            # Plain lookups blocked. Fallback: use a browser's cookies.
            report("Checking browser cookies", None, None)
            browser = pick_cookie_browser(ids[0], base_dir)
            if browser:
                print(f"YouTube is throttling plain lookups; using your {browser} cookies instead.")
                state["empty_throttled"] = 0
                workers = WORKERS_WITH_COOKIES
                report("Looking up videos", 0, total)
                run_pass(ids, browser)

        if not found and state["throttled"]:
            raise Blocked(
                "YouTube is rate-limiting this connection (429 / 'confirm you're not a bot'). "
                "Nothing was changed. Wait a while and retry (browser cookies were "
                + ("used" if browser else "not available") + ")."
            )

        results = [(found.get(i), False) for i in ids]

        videos, raw, failed = [], [], []
        for f, (d, _throttled) in zip(flat, results):
            if d and d.get("view_count") is not None:
                title = d.get("title") or f.get("title", "")
                ts = to_timestamp(d)
                views = int(d["view_count"])
                raw.append({"id": f["id"], "title": title, "view_count": views,
                            "upload_date": d.get("upload_date"), "timestamp": ts})
                videos.append({"id": f["id"], "timestamp": ts, "caption": title,
                               "views": views, "precise": True})
            else:
                # not found: omitted so it is marked MISSING
                failed.append(f["id"])
                raw.append({"id": f["id"], "title": f.get("title", ""), "lookup_failed": True})

        if failed:
            print(f"WARNING: {len(failed)} video(s) didn't come up and will be marked MISSING this run.")
        return videos

    return fetch


def run(channel):
    base_dir = ch_lib.channel_dir(channel)
    # legacy_precise=False: history written before exact lookups holds rounded counts,
    # so those entries are re-baselined once
    return run_platform(ch_lib.label(channel), base_dir, make_fetch(channel, base_dir),
                        legacy_precise=False)


if __name__ == "__main__":
    sys.exit(run(ch_lib.default_for("youtube")))
