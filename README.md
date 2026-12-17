# YouTube Buffer Doctor

A Python desktop app that finds out **why YouTube buffers**, shows **where the problem is**, suggests **fixes**, and **proves** whether a fix worked.

Built for a Computer Networks case study: *"Why Does YouTube Buffer? A Case Study of Delay, Packet Loss and Throughput."*

> Diagnose  |  Locate  |  Fix  |  Verify

## The problem

When a video buffers, it is hard to tell the cause: weak Wi-Fi, a problem at the internet provider, too little bandwidth for the chosen quality, or something else. Tools like `ping` give raw numbers but do not explain them. This app turns those numbers into a diagnosis, an action plan and measurable proof.

## Features

| Tab | What it does |
|---|---|
| **Live Monitor** | Continuous ping to `youtube.com` (like `ping -t`). Shows packets sent/lost, min/avg/max delay, 95th percentile, jitter, a live graph, a stable / fair / unstable verdict and a 0-100 quality score. |
| **Throughput** | Real download speed test, the real download rate while a video plays, which qualities (144p-4K) the connection can sustain, and the theoretical TCP ceiling (Mathis formula) from your delay and loss. |
| **Buffer Simulator** | Replays your measured speed and ping conditions through a 120-second video buffer model for every quality: startup delay, stalls, time stalled, plus an automatic diagnosis. |
| **Fix It** | Pings your router and YouTube together to locate the fault (your Wi-Fi/router vs your internet provider), reads Wi-Fi signal and band, benchmarks DNS servers, gives a ranked action plan, and compares a BEFORE and AFTER snapshot. |

Other features:

- **Measures only while a YouTube video is playing** (Windows): detects an active YouTube tab plus streaming activity.
- **Export report**: saves a text report and a CSV of every ping.
- **Alert sound** when the connection turns unstable.
- Standard library only, no `pip install` needed.

## Requirements

- Windows 10/11 (recommended; the playback detector, router, Wi-Fi and DNS checks are Windows-specific)
- Python 3.8 or newer with `tkinter` (included in the standard Windows installer from python.org)

On other systems the ping monitor, speed test, simulator and DNS benchmark still work, but playback detection, Wi-Fi details and the DNS flush button do not.

## Run

```bash
git clone https://github.com/chukkalaganeshsubramanyam/youtube-buffer-doctor.git
cd youtube-buffer-doctor
python buffer_analyzer.py
```

If `python` is not recognised on Windows, use `py buffer_analyzer.py`. To use the **Flush DNS cache** button, start the app from a Command Prompt opened with **Run as administrator**.

## How to use

1. Click **Start monitoring**.
2. Play a YouTube video in your browser and keep that tab active. Let it run for 1-2 minutes.
3. On **Throughput**, pause the video and click **Run speed test**.
4. On **Fix It**, click **Run full check** and read the action plan.
5. To prove a fix worked: click **Save as BEFORE**, apply a fix, click **Refresh**, monitor again, then click **Save as AFTER**.
6. Click **Export report** to save your results.

## How it decides

| Verdict | Packet loss | Average delay | Jitter |
|---|---|---|---|
| Stable | below 1% | below 80 ms | below 10 ms |
| Fair | below 5% | below 150 ms | below 30 ms |
| Unstable | anything worse | | |

A video quality counts as "smooth" when the measured speed is at least 1.5 times its approximate bitrate. The router is considered unhealthy when its pings show loss above 1%, jitter above 15 ms or an average above 25 ms.

All thresholds, the quality score, the video bitrates and the buffer simulation are simplified rule-of-thumb models, not official standards.

## Limitations

- `ping` measures delay and loss of its own packets, not video throughput.
- The speed test measures speed to a Cloudflare server, not to YouTube itself. Compare with YouTube's **Stats for nerds**.
- Playback is inferred from the browser window title and network activity; a paused video can still count for up to about 45 seconds.
- Router, DNS and Wi-Fi detection depend on English Windows command output; the Wi-Fi reading may need location permission on newer Windows 11.
- Flushing or changing DNS mainly helps videos start faster; it rarely stops buffering mid-video.
- Results come from one computer and one connection.

## Screenshots

Add your screenshots to a `screenshots/` folder and link them here, for example:

```markdown
![Live Monitor](screenshots/live-monitor.png)
![Fix It](screenshots/fix-it.png)
```

## Project structure

```
youtube-buffer-doctor/
├── buffer_analyzer.py   # the whole application
├── README.md
└── .gitignore
```

## Author

GitHub: [@chukkalaganeshsubramanyam](https://github.com/chukkalaganeshsubramanyam)
