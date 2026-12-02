# Checkviews

Tracks view counts for your TikTok and YouTube channels, shows how much each channel grew since the
last check, and works out earnings from a per-channel RPM. Results go to simple spreadsheets.

## Requirements

- macOS
- Python 3 with Tk 8.6 or newer (the python.org installer includes it)
- [`yt-dlp`](https://github.com/yt-dlp/yt-dlp) on your PATH (`brew install yt-dlp`)

## Run it

Double-click `checkviews.command`, or from a terminal:

```bash
python3 run.py          # pick which channels to check, then update them
python3 run.py --last   # skip the picker and re-check the last selection
```

The picker also lets you add a new account, set each channel's RPM, and choose a "since" date. A
progress window shows each channel's progress and an estimate of the time left.

## What you get

- `total_views.csv`: every selected channel side by side, with totals, growth and earnings.
- `<channel folder>/dashboard.csv`: the same for one channel, plus its per-video table.
- `<channel folder>/history.csv`: total views after every run.
- `graphs.html`: charts for the selected channels (growth, top videos, growth curves, views against age,
  posting cadence, heatmap, run times). Built only when "Open graphs in the browser" is ticked in the picker.

## How it works

1. TikTok and YouTube are checked at the same time. Channels on the same platform go one after another
   to avoid rate limits.
2. Each fetch is checked before it is saved. If it comes back empty, or with far fewer videos than
   usual, nothing is changed and that channel is marked stale.
3. Every successful run is appended to a log; growth, new uploads and "since" figures are all worked
   out from that log.

## Where things are stored

Each channel has its own folder (`tt/`, `yt/`, or under `channels/`):

| File | What it holds |
|---|---|
| `video_history.json` | Current state of every video |
| `view_log.jsonl` | Append-only history of view counts, one line per run |
| `run_meta.json` | Last run, last success, recent run durations (used for the time-left estimate) |
| `backups/` | The last 10 copies of `video_history.json` |

`channels.json` in the project root lists your channels and their RPMs. All data files are
git-ignored.

## Files

| File | Purpose |
|---|---|
| `run.py` | Entry point: picker, parallel updates, progress window |
| `channels.py` | Channel list, RPM and earnings math |
| `trackerlib.py` | Shared fetch, validation, merge and save logic |
| `tt/ttviews.py`, `yt/ytviews.py` | Platform-specific fetching |
| `history.py` | Everything time-based, derived from the log |
| `total_views.py` | Builds the dashboards and the combined sheet |
| `graphs.py` | Builds `graphs.html` (inline SVG charts, no libraries) |
| `timing.py` | Run timing and the time-left estimate |
| `dialog.py`, `progress.py` | The picker and progress windows |

## Troubleshooting

- **Picker doesn't appear:** your Python's Tk is too old. `checkviews.command` looks for a newer one;
  install Python from python.org.
- **A channel shows STALE:** its last fetch failed. The numbers shown are from the last good run. Check
  `ERROR:` lines in the output.
- **YouTube is rate-limiting you:** wait a while and run again. The tool tries your browser's cookies
  as a last resort.
