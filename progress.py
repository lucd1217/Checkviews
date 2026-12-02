"""Progress window shown while channels update.

The work runs in a background thread and posts updates to a queue; the window (the only code
touching Tk) polls the queue, so the UI stays responsive.
"""
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk

import channels as ch_lib
import timing
from dialog import bring_to_front

ALL = "__all__"   # event key for whole-run messages


class ProgressWindow:
    def __init__(self, channels):
        self.root = tk.Tk()
        self.root.title("Checking channels")
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        frame = ttk.Frame(self.root, padding=18)
        frame.grid()

        ttk.Label(frame, text="Updating your channels…", font=("Helvetica", 14, "bold")).grid(
            row=0, column=0, sticky="w")
        ttk.Label(frame, text="This can take a minute. You can leave this window open.",
                  foreground="#666").grid(row=1, column=0, sticky="w", pady=(0, 12))

        self.rows = {}
        for i, ch in enumerate(channels):
            box = ttk.Frame(frame)
            box.grid(row=2 + i, column=0, sticky="ew", pady=(0, 10))
            ttk.Label(box, text=ch_lib.label(ch), font=("Helvetica", 12, "bold")).grid(row=0, column=0, sticky="w")
            bar = ttk.Progressbar(box, length=380, mode="determinate", maximum=100)
            bar.grid(row=1, column=0, sticky="ew", pady=(4, 2))
            status = ttk.Label(box, text="Waiting…", foreground="#666")
            status.grid(row=2, column=0, sticky="w")
            eta = ttk.Label(box, text="", foreground="#666")      # time-left label
            eta.grid(row=0, column=0, sticky="e")
            base_dir = ch_lib.channel_dir(ch)
            self.rows[ch["id"]] = {
                "bar": bar, "status": status, "eta": eta, "indeterminate": False, "finished": False,
                "platform": ch["platform"],
                "rate": timing.seconds_per_video(base_dir),       # typical seconds per video
                "expected": timing.expected_videos(base_dir),     # expected video count
                "started": None, "offset": None, "done": None, "total": None,
            }

        self.footer = ttk.Label(frame, text="", foreground="#666")
        self.footer.grid(row=2 + len(channels), column=0, sticky="w", pady=(2, 0))
        self.close_btn = ttk.Button(frame, text="Close", command=self.root.destroy)

        self.q = queue.Queue()
        self.building = False      # fetching finished; the sheet is being built
        self.finished = False      # worker thread has ended
        self.result = None
        self.error = None

    # ----- called from worker threads (only touches the queue) -----
    def post(self, key, payload):
        self.q.put((key, payload))

    # ----- runs on the main (Tk) thread -----
    def _on_close(self):
        if self.finished:
            self.root.destroy()
        # the window stays open until the work finishes

    def _set_progress(self, row, done, total):
        bar = row["bar"]
        if total:
            if row["indeterminate"]:
                bar.stop()
                bar.config(mode="determinate")
                row["indeterminate"] = False
            bar.config(value=min(100, 100 * (done or 0) / total))
        elif not row["indeterminate"]:
            bar.config(mode="indeterminate")
            bar.start(12)
            row["indeterminate"] = True

    def _apply(self, key, p):
        if key == ALL:
            self.building = True
            self.footer.config(text=p.get("stage", ""))
            return
        row = self.rows.get(key)
        if row is None or row["finished"]:
            return
        if row["started"] is None:
            row["started"] = time.monotonic()
        if p.get("finished"):
            row["eta"].config(text="")
            row["finished"] = True
            row["ok"] = bool(p.get("ok"))
            if row["indeterminate"]:
                row["bar"].stop()
                row["bar"].config(mode="determinate")
                row["indeterminate"] = False
            if p.get("ok"):
                row["bar"].config(value=100)
                row["status"].config(text=row.get("summary") or "Done")
            else:
                row["status"].config(text=row.get("summary") or "Failed", foreground="#c0392b")
            return
        if "line" in p:                     # output line: keep the final OK / ERROR message
            line = p["line"]
            if line.startswith("OK:") and "updated:" in line:
                row["summary"] = line.split("updated:", 1)[1].strip()
            elif line.startswith("ERROR:") and "failed:" in line:
                row["summary"] = line.split("failed:", 1)[1].strip()
            return
        stage, done, total = p.get("stage", ""), p.get("done"), p.get("total")
        if total:   # counted work has begun; earlier time is setup
            row["total"], row["done"] = total, done
            if row["offset"] is None:
                row["offset"] = time.monotonic() - row["started"]
        self._set_progress(row, done, total)
        if done is not None and total:
            text = f"{stage}: {done} of {total}"
        elif done:
            text = f"{stage}… {done} so far"
        else:
            text = stage if stage.endswith("…") else f"{stage}…"
        row["status"].config(text=text)

    def _row_remaining(self, row):
        """Seconds left for one channel, or None if there is no basis for an estimate."""
        if row["finished"]:
            return 0.0
        total = row["total"] or row["expected"]
        if row["started"] is None:                       # still queued: expect a full run
            return timing.remaining(row["rate"], total, 0.0)
        return timing.remaining(row["rate"], total, time.monotonic() - row["started"],
                                row["done"], row["offset"] or 0.0)

    def _tick(self):
        """Refresh each channel's countdown and the overall one once a second. Platforms run in
        parallel and a platform's channels run in turn, so the overall time is the slowest platform's."""
        if self.finished:
            return
        by_platform, unknown = {}, False
        for row in self.rows.values():
            left = self._row_remaining(row)
            running = row["started"] is not None and not row["finished"]
            row["eta"].config(text=timing.fmt(left) if running else "")
            if left is None:
                unknown = True
            else:
                by_platform[row["platform"]] = by_platform.get(row["platform"], 0.0) + left
        if not self.building:
            overall = None if unknown or not by_platform else max(by_platform.values())
            self.footer.config(text=timing.fmt(overall).capitalize())
        self.root.after(1000, self._tick)

    def _poll(self):
        try:
            while True:
                self._apply(*self.q.get_nowait())
        except queue.Empty:
            pass
        if self.finished and self.q.empty():
            self._finish()
        else:
            self.root.after(250, self._poll)   # poll interval (ms)

    def _finish(self):
        failed = self.error is not None or any(not r.get("ok") for r in self.rows.values())
        if self.error is not None:
            self.footer.config(text=f"Something went wrong: {self.error}", foreground="#c0392b")
        if failed:
            if self.error is None:
                self.footer.config(text="Some channels didn't update. Their last known numbers are kept.",
                                   foreground="#c0392b")
            self.close_btn.grid(row=3 + len(self.rows), column=0, sticky="e", pady=(10, 0))
        else:
            self.footer.config(text="All done")
            self.root.after(900, self.root.destroy)

    def run(self, work):
        """Run work(post) in a background thread while the window is shown. Returns work's result."""
        def target():
            try:
                self.result = work(self.post)
            except Exception as e:  # noqa: BLE001 - shown in the window
                self.error = e
            finally:
                self.finished = True

        self.root.update_idletasks()
        w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        self.root.geometry(f"+{(self.root.winfo_screenwidth() - w) // 2}+{(self.root.winfo_screenheight() - h) // 3}")
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(300, lambda: self.root.attributes("-topmost", False))
        self.root.after(50, bring_to_front)
        threading.Thread(target=target, daemon=True).start()
        self.root.after(250, self._poll)
        self.root.after(1000, self._tick)
        self.root.mainloop()
        if self.error is not None:
            raise self.error
        return self.result
