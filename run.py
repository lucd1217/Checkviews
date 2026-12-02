"""Entry point: choose channels, update them, rebuild the dashboard.

  python3 run.py           # show the picker
  python3 run.py --last    # skip the picker and use the last selection

Platforms run in parallel. Channels on the same platform run one after another to avoid rate limits.
"""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "tt"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "yt"))

import channels as ch_lib  # noqa: E402
import total_views  # noqa: E402
from trackerlib import PROGRESS_PREFIX  # noqa: E402

RUNNERS = {"tiktok": "ttviews", "youtube": "ytviews"}


def resolve_new(data, platform, raw):
    """Parse and validate a typed-in account and save it to the registry."""
    try:
        ch = ch_lib.parse_account(platform, raw)
    except ValueError as e:
        return None, str(e)
    if not ch_lib.by_id(data, ch["id"]):
        ok, err = ch_lib.validate(ch)
        if not ok:
            return None, f"Couldn't find {ch_lib.label(ch)}.\n\n{err}"
    ch = ch_lib.add(data, ch)
    ch_lib.save(data)
    return ch, ""


def choose(data, use_last):
    """Returns (selected channels or None, whether the picker worked)."""
    if use_last:
        return ch_lib.last_selected(data), False
    try:
        import dialog
        return dialog.pick_channels(data, lambda p, r: resolve_new(data, p, r)), True
    except Exception as e:  # no display or Tk failure: use the last selection
        last = ", ".join(ch_lib.label(c) for c in ch_lib.last_selected(data))
        print("\n" + "!" * 60)
        print(f"!!  COULD NOT SHOW THE CHANNEL PICKER: {e}")
        print(f"!!  Using the last selection instead: {last}")
        print("!" * 60 + "\n")
        time.sleep(5)  # pause so the message can be read
        return ch_lib.last_selected(data), False


def open_in_new_window(path):
    """Open a local file in a new browser window (first installed browser), else the default app."""
    url = Path(path).resolve().as_uri()
    apps = [("Google Chrome", ["--new-window"]), ("Brave Browser", ["--new-window"]),
            ("Microsoft Edge", ["--new-window"]), ("Firefox", ["-new-window"])]
    for app, flag in apps:
        if any((Path(root) / f"{app}.app").exists() for root in ("/Applications", str(Path.home() / "Applications"))):
            subprocess.Popen(["open", "-na", app, "--args", *flag, url])
            return
    if Path("/Applications/Safari.app").exists():
        script = f'tell application "Safari" to make new document with properties {{URL:"{url}"}}\n' \
                 'tell application "Safari" to activate'
        subprocess.Popen(["osascript", "-e", script])
        return
    subprocess.Popen(["open", str(path)])


def run_one(ch):
    """Update one channel in this process (used by --only child processes)."""
    module = __import__(RUNNERS[ch["platform"]])
    return module.run(ch)


def child_command(ch):
    return [sys.executable, str(Path(__file__).resolve()), "--only", ch["id"]]


def run_parallel(selected, build_cmd=child_command, on_event=None):
    """Run one worker per platform in parallel; channels within a platform run in order.

    Each channel runs in its own process so output can be prefixed per channel. If on_event is
    given, it is called as on_event(channel, payload) with progress updates, output lines and a
    final {"finished": True, "ok": ...}. Progress lines are not printed. Returns the number of
    channels that failed.
    """
    groups = {}
    for ch in selected:
        groups.setdefault(ch["platform"], []).append(ch)

    print_lock = threading.Lock()
    failures = []
    env = dict(os.environ, PYTHONUNBUFFERED="1")

    def emit(prefix, line):
        with print_lock:
            print(f"{prefix}{line}", flush=True)

    def worker(chs):
        for ch in chs:
            prefix = f"[{ch_lib.label(ch)}] "
            emit(prefix, "starting…")
            if on_event:
                on_event(ch, {"stage": "Starting…"})
            proc = subprocess.Popen(build_cmd(ch), stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, env=env,
                                    cwd=Path(__file__).resolve().parent)
            for line in proc.stdout:
                if line.startswith(PROGRESS_PREFIX):
                    if on_event:
                        try:
                            on_event(ch, json.loads(line[len(PROGRESS_PREFIX):]))
                        except json.JSONDecodeError:
                            pass
                    continue
                if line.strip():
                    emit(prefix, line.rstrip())
                    if on_event:
                        on_event(ch, {"line": line.rstrip()})
            ok = proc.wait() == 0
            if not ok:
                failures.append(ch["id"])
            if on_event:
                on_event(ch, {"finished": True, "ok": ok})

    threads = [threading.Thread(target=worker, args=(chs,)) for chs in groups.values()]
    started = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    print(f"\nAll channels finished in {time.time() - started:.0f}s.")
    return len(failures)


def main():
    data = ch_lib.load()

    if "--only" in sys.argv:  # child mode: update one channel only
        ch = ch_lib.by_id(data, sys.argv[sys.argv.index("--only") + 1])
        return run_one(ch) if ch else 2

    selected, gui = choose(data, "--last" in sys.argv)
    if not selected:
        print("Cancelled.")
        return 130

    data["last_selected"] = [c["id"] for c in selected]
    ch_lib.save(data)

    graph_file = [None]   # set by work() when graphs were built

    def work(post=None):
        """Update every selected channel, then build the sheet. Runs in a background thread when the
        progress window is shown."""
        on_event = (lambda ch, payload: post(ch["id"], payload)) if post else None
        failed = run_parallel(selected, on_event=on_event)
        if post:
            post("__all__", {"stage": "Building the sheet…"})
        print("\nAggregating total views...")
        total_views.main(selected)
        if data.get("show_graphs"):
            if post:
                post("__all__", {"stage": "Building the graphs…"})
            try:
                import graphs
                graph_file[0] = graphs.build(selected)
            except Exception as e:  # noqa: BLE001 - graphs are optional
                print(f"(Graphs not built: {e})")
        return failed

    window = None
    if gui:  # picker was used, so a display exists: show the progress window
        try:
            from progress import ProgressWindow
            window = ProgressWindow(selected)
        except Exception as e:  # noqa: BLE001 - the window is optional
            print(f"(No progress window: {e})")
    failures = window.run(work) if window else work()
    if graph_file[0]:
        open_in_new_window(graph_file[0])
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
