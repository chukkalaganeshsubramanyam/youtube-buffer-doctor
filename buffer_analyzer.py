"""
YouTube Buffer Doctor  (v4)
===========================
Computer Networks case study: "Why Does YouTube Buffer? Delay, Packet Loss and
Throughput".

Tab 1  Live Monitor        - continuous ping to youtube.com (same as `ping -t`):
                             delay, jitter, packet loss, stability verdict, score.
Tab 2  Throughput          - real download-speed test, which YouTube qualities the
                             connection can sustain, and the theoretical TCP
                             throughput ceiling from delay + loss (Mathis model).
Tab 3  Buffer Simulator    - replays YOUR measured conditions through a video
                             buffer model for every quality (144p-4K): startup
                             delay, stalls, stall time, plus an automatic diagnosis.
Playback gate              - on Windows the app notices when a YouTube video is playing
                             in your browser and measures ONLY during playback.
Tab 4  Fix It              - WHERE is the problem (your Wi-Fi/router or the internet),
                             Wi-Fi + DNS checks, one-click fixes, a prioritised action
                             plan, and a BEFORE/AFTER comparison that proves a fix worked.
Export report              - text report + CSV, ready for your case study.

Run:  python buffer_analyzer.py      (Python 3 with tkinter; no pip installs)
"""
import csv
import math
import os
import platform
import queue
import re
import socket
import statistics
import subprocess
import threading
import time
import tkinter as tk
import urllib.request
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

HOST = "youtube.com"
IS_WINDOWS = platform.system() == "Windows"
WINDOW = 15          # verdict uses the last 15 pings
RECOVER = 5          # last 5 good pings -> "recovering"
GRAPH_POINTS = 60    # pings drawn on the live graph
SPEED_URL = "https://speed.cloudflare.com/__down?bytes=25000000"
SPEED_SECONDS = 8    # maximum duration of the speed test

# Approximate typical streaming bitrates (Mbps). Real values vary with the video,
# codec and frame rate - treat them as guideline figures, not official numbers.
RESOLUTIONS = [("144p", 0.2), ("240p", 0.4), ("360p", 0.8), ("480p", 1.2),
               ("720p", 2.5), ("1080p", 5.0), ("1440p", 10.0), ("2160p (4K)", 20.0)]
HEADROOM = 1.5       # connection should be 1.5x the video bitrate to be "smooth"
ACTIVE_MBPS = 0.15   # download rate (Mbps) that counts as "streaming activity"
PLAY_HOLD = 45       # seconds without activity before "playing" is cleared
DNS_CANDIDATES = [("Cloudflare", "1.1.1.1"), ("Google", "8.8.8.8"), ("Quad9", "9.9.9.9")]
SIM_SECONDS = 120    # simulated playback length
START_BUFFER = 5.0   # seconds of video buffered before (re)starting playback
MAX_BUFFER = 60.0    # player stops downloading beyond this much buffer

TIME_RE = re.compile(r"time\s*[=<]\s*([\d.]+)\s*ms", re.IGNORECASE)
FAIL_WORDS = ("timed out", "timeout", "unreachable", "general failure",
              "could not find host", "transmit failed", "100% packet loss")

# ---- colours (clean light theme) ----
NAVY, NAVY2 = "#0b2447", "#9db4d3"
BG, CARD, BORDER, GRID = "#f2f5fa", "#ffffff", "#d7e0ec", "#e6ecf4"
TEXT, MUTED = "#1b2a41", "#5f6f86"
ACCENT, GREEN, AMBER, RED = "#1f6feb", "#1a9f5a", "#d98a00", "#d64545"

VERDICTS = {
    "collecting": ("Collecting data... (need 10+ pings)", "#6b7a90"),
    "stable": ("STABLE CONNECTION - buffering is unlikely", "#1a9f5a"),
    "fair": ("FAIR CONNECTION - buffering is possible", "#d98a00"),
    "unstable": ("UNSTABLE CONNECTION - buffering is likely", "#d64545"),
    "recovering": ("RECOVERING - last 5 pings are good, re-checking...", "#b8860b"),
}


# ======================================================================= logic
def verdict(stats):
    if stats["sent"] < 10:
        return "collecting"
    loss, avg, jit = stats["loss"], stats["avg"], stats["jitter"]
    if loss < 1 and avg < 80 and jit < 10:
        return "stable"
    if loss < 5 and avg < 150 and jit < 30:
        return "fair"
    return "unstable"


def quality_score(stats):
    """0-100 heuristic score: penalises packet loss, high delay and jitter."""
    loss_pen = min(50, stats["loss"] * 8)
    delay_pen = min(25, max(0, stats["avg"] - 40) * 0.25)
    jitter_pen = min(25, stats["jitter"] * 0.8)
    return round(max(0, 100 - loss_pen - delay_pen - jitter_pen))


def analyse(rtts, sent, lost):
    """Return (stats dict, list of suggestion strings)."""
    stats = {"sent": sent, "lost": lost,
             "loss": (lost / sent * 100) if sent else 0.0,
             "min": min(rtts) if rtts else 0, "max": max(rtts) if rtts else 0,
             "avg": statistics.mean(rtts) if rtts else 0, "jitter": 0.0,
             "p95": sorted(rtts)[int(0.95 * (len(rtts) - 1))] if rtts else 0}
    if len(rtts) > 1:
        stats["jitter"] = statistics.mean(abs(a - b) for a, b in zip(rtts[1:], rtts[:-1]))

    tips = []
    if sent < 10:
        return stats, ["Collecting data... let the test run for at least 20 pings."]
    if stats["loss"] >= 5:
        tips.append("HIGH PACKET LOSS (%.1f%%): the most likely cause of buffering. Move "
                    "closer to the Wi-Fi router or use an Ethernet cable, restart the "
                    "router, and check for a faulty cable or weak signal." % stats["loss"])
    elif stats["loss"] >= 1:
        tips.append("Some packet loss (%.1f%%): switch to the 5 GHz Wi-Fi band or a wired "
                    "connection, and reduce interference (microwaves, thick walls)." % stats["loss"])
    if stats["avg"] > 150:
        tips.append("VERY HIGH DELAY (avg %.0f ms): try a different network, turn off any "
                    "VPN/proxy, or use a faster DNS (1.1.1.1 or 8.8.8.8)." % stats["avg"])
    elif stats["avg"] > 80:
        tips.append("Moderate delay (avg %.0f ms): close background downloads/updates and "
                    "other devices streaming on the same network." % stats["avg"])
    if stats["jitter"] > 30:
        tips.append("HIGH JITTER (%.0f ms): delay is unstable, which drains the buffer. "
                    "Use Ethernet or 5 GHz Wi-Fi and avoid peak hours." % stats["jitter"])
    elif stats["jitter"] > 10:
        tips.append("Slight jitter (%.0f ms): pause other online activity while watching." % stats["jitter"])
    if not tips:
        tips.append("Your connection to the server looks healthy (low delay, jitter and loss).")
        tips.append("If buffering still happens, the limit is probably bandwidth, not latency: "
                    "lower the video quality and check 'Stats for nerds'.")
    tips.append("General tips: lower the video quality, pause the video for a minute to let "
                "it pre-buffer, close extra tabs/apps, clear browser cache, update the "
                "browser, and disable VPN or heavy extensions.")
    return stats, tips


def mathis_mbps(rtt_ms, loss_pct, mss=1460):
    """Mathis et al. TCP throughput ceiling: (MSS/RTT) * (1.22/sqrt(p)), in Mbps.
    Returns None when no loss was observed (the formula has no upper bound then)."""
    if rtt_ms <= 0 or loss_pct <= 0:
        return None
    p = loss_pct / 100.0
    return (mss * 8 / (rtt_ms / 1000.0)) * (1.22 / math.sqrt(p)) / 1e6


def best_resolution(mbps):
    """Highest quality whose bitrate x HEADROOM fits in the measured speed."""
    best = None
    for name, need in RESOLUTIONS:
        if mbps >= need * HEADROOM:
            best = name
    return best


def network_factors(samples):
    """Per-second throughput factor (0-1) from recorded pings. Model: TCP rate is
    roughly proportional to 1/RTT, so slower-than-usual pings scale the rate down;
    a lost ping counts as 50% (assumption: timeout/retransmission)."""
    vals = sorted(x for x in samples if x is not None)
    if not vals:
        return [1.0]
    base = vals[int(0.1 * (len(vals) - 1))]       # "normal" delay = 10th percentile
    return [0.5 if x is None else min(1.0, base / max(x, 1e-6)) for x in samples]


def simulate_buffer(thr_mbps, bitrate_mbps, factors):
    """Second-by-second video buffer model. Returns dict with series and summary."""
    buf, playing, startup, stalls, stall_time, series = 0.0, False, None, 0, 0, []
    for sec in range(SIM_SECONDS):
        rate = thr_mbps * factors[sec % len(factors)]
        if buf < MAX_BUFFER:
            buf = min(MAX_BUFFER, buf + rate / bitrate_mbps)  # seconds of video fetched
        if not playing:
            if startup is not None:
                stall_time += 1                                # waiting = stalled
            if buf >= START_BUFFER:
                playing = True
                if startup is None:
                    startup = sec + 1
        else:
            buf -= 1.0
            if buf <= 0:
                buf, playing = 0.0, False
                stalls += 1
        series.append((buf, playing))
    return {"series": series, "stalls": stalls, "stall_time": stall_time,
            "startup": startup if startup is not None else SIM_SECONDS}


def sim_label(res):
    if res["startup"] >= SIM_SECONDS:
        return "Never starts"
    ratio = res["stall_time"] / SIM_SECONDS
    return "Smooth" if res["stall_time"] == 0 else "Minor buffering" if ratio < 0.05 else "Heavy buffering"


def diagnose(s, thr):
    """Plain-language conclusion for the case study."""
    lines = []
    unstable = s["sent"] >= 10 and (s["loss"] >= 1 or s["jitter"] >= 30 or s["avg"] >= 150)
    if s["sent"] < 10:
        lines.append("Path quality: not enough pings yet - run the Live Monitor for 20+ pings.")
    elif unstable:
        lines.append("Path quality: WEAK (loss %.1f%%, avg delay %.0f ms, jitter %.0f ms). Lost "
                     "packets and unstable delay make TCP retransmit and slow down, which "
                     "drains the playback buffer." % (s["loss"], s["avg"], s["jitter"]))
    else:
        lines.append("Path quality: GOOD (loss %.1f%%, avg delay %.0f ms, jitter %.0f ms). "
                     "Delay and loss are not the main problem." % (s["loss"], s["avg"], s["jitter"]))
    bw_issue = False
    if thr is None:
        lines.append("Throughput: not measured yet - run the speed test on the Throughput tab.")
    else:
        best = best_resolution(thr)
        names = [n for n, _ in RESOLUTIONS]
        bw_issue = best is None or names.index(best) < names.index("720p")
        if best is None:
            lines.append("Throughput: %.1f Mbps is too low even for 144p with headroom." % thr)
        else:
            lines.append("Throughput: %.1f Mbps can sustain up to %s smoothly (with %d%% headroom)."
                         % (thr, best, (HEADROOM - 1) * 100))
    if s["sent"] >= 10 and thr is not None:
        if unstable and bw_issue:
            lines.append("Likely cause of buffering: BOTH an unstable path and low bandwidth.")
        elif unstable:
            lines.append("Likely cause of buffering: NETWORK INSTABILITY (loss/delay variation), "
                         "not raw bandwidth. Improve the Wi-Fi signal or use Ethernet.")
        elif bw_issue:
            lines.append("Likely cause of buffering: INSUFFICIENT BANDWIDTH. Choose a lower "
                         "quality or free up capacity on the network.")
        else:
            lines.append("No network bottleneck found. Any buffering is more likely caused by "
                         "the server/CDN, the browser or device load.")
    return lines


# ========================================================================= UI
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
SEVERITY = {"HIGH": 0, "MED": 1, "LOW": 2, "OK": 3}
COMPARE_METRICS = [("Average delay (ms)", "avg", False, "%.0f"), ("Jitter (ms)", "jitter", False, "%.1f"),
                   ("Packet loss (%)", "loss", False, "%.1f"), ("Quality score (/100)", "score", True, "%.0f"),
                   ("Router delay (ms)", "gw", False, "%.1f"), ("Download speed (Mbps)", "thr", True, "%.1f")]


def run_cmd(cmd, timeout=8):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except Exception:
        return ""


def net_config():
    """(default gateway IPv4, DNS server IPv4) of the active adapter, from `ipconfig /all`."""
    blocks, cur, mode = [], None, None
    for line in run_cmd(["ipconfig", "/all"]).splitlines():
        if line and not line[0].isspace():              # adapter heading
            cur, mode = {"gw": None, "dns": None}, None
            blocks.append(cur)
            continue
        if cur is None:
            continue
        is_label = " : " in line or line.rstrip().endswith(" :")
        if is_label:
            low = line.lower()
            mode = "gw" if "default gateway" in low else "dns" if "dns servers" in low else None
            text = line.split(":", 1)[1]
        else:
            text = line.strip()
        if mode and cur[mode] is None:
            m = IPV4.search(text)
            if m:
                cur[mode] = m.group(0)
    for b in blocks:
        if b["gw"]:
            return b["gw"], b["dns"]
    return None, None


def wifi_info():
    """Wi-Fi details from `netsh wlan show interfaces` (Windows). None if not applicable."""
    if not IS_WINDOWS:
        return None
    info = {}
    for line in run_cmd(["netsh", "wlan", "show", "interfaces"]).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            k = k.strip().lower()
            if k and k not in info:
                info[k] = v.strip()
    sig = re.match(r"(\d+)", info.get("signal", ""))
    if not sig:
        return {"connected": False}
    channel, band = info.get("channel", ""), info.get("band", "")
    if not band and channel.isdigit():
        band = "2.4 GHz" if int(channel) <= 14 else "5 GHz"
    return {"connected": True, "signal": int(sig.group(1)), "band": band, "channel": channel,
            "radio": info.get("radio type", ""), "rate": info.get("receive rate (mbps)", ""),
            "ssid": info.get("ssid", "")}


def dns_query_ms(server, name="www.youtube.com", timeout=1.5):
    """Time one real DNS lookup (UDP port 53) in ms; None if no valid answer."""
    tid = os.urandom(2)
    qname = b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\x00"
    packet = tid + b"\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + qname + b"\x00\x01\x00\x01"
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        t = time.perf_counter()
        sock.sendto(packet, (server, 53))
        data, _ = sock.recvfrom(1024)
        ms = (time.perf_counter() - t) * 1000
        if data[:2] == tid and (data[3] & 0x0F) == 0:
            return ms
    except OSError:
        pass
    finally:
        sock.close()
    return None


def dns_benchmark(current):
    servers = [("Your current DNS", current)] if current else []
    servers += [(n, ip) for n, ip in DNS_CANDIDATES if ip != current]
    results = []
    for name, ip in servers:
        times, fails = [], 0
        for _ in range(5):
            ms = dns_query_ms(ip)
            if ms is None:
                fails += 1
                if fails >= 2:
                    break
            else:
                times.append(ms)
        results.append({"name": name, "ip": ip, "ms": statistics.median(times) if times else None})
    return results


def analyze_fix(s, g, wifi, dns, thr, gw_ip):
    """Locate the problem (Wi-Fi/router vs internet) and build a prioritised action plan."""
    inet_bad = s["sent"] >= 10 and (s["loss"] >= 1 or s["jitter"] >= 30 or s["avg"] >= 150)
    have_g = g is not None and g["sent"] >= 10
    g_bad = have_g and (g["loss"] >= 1 or g["jitter"] >= 15 or g["avg"] >= 25)
    plan = []
    if s["sent"] < 10:
        key, title, colour = "waiting", "Collecting data...", "#6b7a90"
    elif g_bad:
        key, title, colour = "local", "Your Wi-Fi / router", RED
        plan.append(("HIGH", "The problem is inside your home network. Pings to your router (%s) show "
                             "%.1f%% loss, %.0f ms average and %.0f ms jitter, so the video is already "
                             "disturbed before it even reaches the internet."
                     % (gw_ip, g["loss"], g["avg"], g["jitter"])))
        plan.append(("HIGH", "Move closer to the router (or remove walls/obstacles). If you can, use an "
                             "Ethernet cable - it removes Wi-Fi from the path completely."))
        plan.append(("MED", "Disconnect other devices that stream or download, then restart the router."))
    elif inet_bad and have_g:
        key, title, colour = "isp", "Your internet provider", AMBER
        plan.append(("HIGH", "Your link to the router is healthy, but delay/loss appears on the way to "
                             "YouTube (loss %.1f%%, avg %.0f ms, jitter %.0f ms). The problem is outside "
                             "your home: provider, route or congestion." % (s["loss"], s["avg"], s["jitter"])))
        plan.append(("HIGH", "Restart the modem/router - this re-establishes your connection and can "
                             "give a better route."))
        plan.append(("MED", "Confirm with a mobile hotspot: if YouTube is smooth there, send this report "
                            "to your provider."))
        plan.append(("LOW", "Try again at another time of day - evenings are usually the busiest."))
    elif inet_bad:
        key, title, colour = "unknown", "Unstable - location unknown", AMBER
        plan.append(("HIGH", "The connection to YouTube is unstable (loss %.1f%%, avg %.0f ms, jitter "
                             "%.0f ms), but the router could not be tested, so the location is unknown. "
                             "Run 'Run full check' and monitor again." % (s["loss"], s["avg"], s["jitter"])))
    else:
        key, title, colour = "ok", "No problem found", GREEN
        plan.append(("OK", "No delay or packet-loss problem was found. If buffering still happens, "
                           "bandwidth is the more likely cause - see the quality advice below."))

    if wifi is not None and not wifi.get("connected"):
        plan.append(("LOW", "Wi-Fi details are unavailable (wired connection, or Windows blocks the "
                            "reading), so Wi-Fi advice was skipped."))
    elif wifi:
        sig = wifi["signal"]
        if sig < 50:
            plan.append(("HIGH" if key == "local" else "MED",
                         "Wi-Fi signal is weak (%d%%). Move closer to the router or use a Wi-Fi "
                         "extender or Ethernet." % sig))
        elif sig < 70:
            plan.append(("LOW", "Wi-Fi signal is fair (%d%%); a closer position would be more reliable." % sig))
        if wifi.get("band", "").startswith("2.4"):
            plan.append(("MED", "You are on the 2.4 GHz band (crowded and slower). Connect to the 5 GHz "
                                "network if your router offers one."))

    valid = [r for r in (dns or []) if r["ms"] is not None]
    if valid:
        best = min(valid, key=lambda r: r["ms"])
        cur = next((r for r in dns if r["name"] == "Your current DNS"), None)
        how = ("Windows: Settings > Network & internet > your connection > DNS server assignment > "
               "Edit > Manual.")
        if cur and cur["ms"] is None:
            plan.append(("HIGH", "Your current DNS server (%s) did not answer. Switch to %s (%s). %s"
                         % (cur["ip"], best["name"], best["ip"], how)))
        elif cur and best is not cur and best["ms"] + 10 < cur["ms"] and best["ms"] < cur["ms"] * 0.7:
            plan.append(("MED", "DNS lookups are slow on your current server (%.0f ms). %s (%s) answered "
                                "in %.0f ms; switching helps videos START faster (it does not cure "
                                "mid-video buffering). %s" % (cur["ms"], best["name"], best["ip"], best["ms"], how)))
        else:
            plan.append(("LOW", "DNS is fine (fastest tested: %s, %.0f ms)." % (best["name"], best["ms"])))

    if thr is not None:
        best_q = best_resolution(thr)
        sev = "MED" if key in ("local", "isp", "unknown") or best_q in (None, "144p", "240p", "360p", "480p") else "LOW"
        plan.append((sev, "Your measured speed (%.1f Mbps) supports up to %s smoothly. In YouTube: gear icon > "
                          "Quality > %s or lower." % (thr, best_q or "below 144p", best_q or "144p")))
    else:
        plan.append(("LOW", "Run the speed test (Throughput tab) so the plan can recommend a safe video quality."))
    plan.append(("LOW", "Close background downloads/updates and extra tabs, keep the browser updated, and "
                        "avoid a VPN while streaming."))
    plan.sort(key=lambda x: SEVERITY[x[0]])
    return {"key": key, "title": title, "colour": colour, "plan": plan}


def youtube_windows():
    """Titles of visible windows that look like a YouTube page (Windows only).
    A browser shows the title of its ACTIVE tab, so the YouTube tab must be active."""
    if not IS_WINDOWS:
        return []
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    titles = []

    def callback(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if " - YouTube" in buf.value and "Buffer Analyzer" not in buf.value:
                    titles.append(buf.value)
        return True

    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows(enum_proc(callback), 0)
    return titles


def read_rx_bytes():
    """Total bytes received by the network interfaces, from the built-in `netstat -e`."""
    try:
        out = subprocess.run(["netstat", "-e"], capture_output=True, text=True, timeout=4,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except Exception:
        return None
    for line in out.splitlines():
        nums = [t.replace(",", "").replace(".", "") for t in line.split()
                if re.fullmatch(r"[\d.,]+", t)]
        if len(nums) >= 2 and nums[0].isdigit():
            return int(nums[0])            # first number = bytes received
    return None


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("YouTube Buffer Doctor")
        self.geometry("1060x780")
        self.minsize(960, 700)
        self.configure(bg=BG)
        self.q, self.sq, self.dq = queue.Queue(), queue.Queue(), queue.Queue()
        self.playing, self.title_ok = False, False
        self.play_secs, self.play_rates = 0, []
        self.fq = queue.Queue()
        self.gw, self.gproc = None, None
        self.g_rtts, self.g_sent, self.g_lost = [], 0, 0
        self.wifi, self.dns_res, self.fix_result, self.last_plan = None, None, None, None
        self.snap_before, self.snap_after = None, None
        self.proc = None
        self.rtts, self.sent, self.lost = [], 0, 0
        self.samples, self.stamps = [], []
        self.t0, self.shown_secs, self.prev_key = None, -1, "collecting"
        self.thr = None
        self.ready_for = "unset"
        self.sim_results, self.sim_name = {}, None
        self.cards, self.tcards, self.fcards = {}, {}, {}
        self.build_ui()
        self.refresh()
        if IS_WINDOWS:
            threading.Thread(target=self.detector, daemon=True).start()
        self.after(150, self.poll)

    # ---------------------------------------------------------- widgets
    def button(self, parent, text, command, colour):
        return tk.Button(parent, text=text, command=command, bg=colour, fg="white",
                         activebackground=colour, activeforeground="white", relief="flat",
                         font=("Segoe UI", 10, "bold"), padx=16, pady=6, cursor="hand2", bd=0)

    def card(self, parent, title, col, store, note=""):
        f = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1,
                     padx=12, pady=9)
        f.grid(row=0, column=col, sticky="nsew", padx=3)
        parent.columnconfigure(col, weight=1)
        tk.Label(f, text=title.upper(), font=("Segoe UI", 8, "bold"), bg=CARD,
                 fg=MUTED).pack(anchor="w")
        value = tk.Label(f, text="-", font=("Segoe UI", 17, "bold"), bg=CARD, fg=TEXT)
        value.pack(anchor="w")
        if note:
            tk.Label(f, text=note, font=("Segoe UI", 8), bg=CARD, fg=MUTED).pack(anchor="w")
        return value

    def textbox(self, parent, height, font=("Segoe UI", 10)):
        return tk.Text(parent, height=height, wrap="word", font=font, bg=CARD, fg=TEXT,
                       relief="flat", highlightbackground=BORDER, highlightthickness=1,
                       padx=8, pady=6)

    def build_ui(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", padding=(20, 9), font=("Segoe UI", 10, "bold"),
                        background="#dde5f0", foreground=MUTED)
        style.map("TNotebook.Tab", background=[("selected", CARD)],
                  foreground=[("selected", ACCENT)])
        style.configure("Treeview", rowheight=27, font=("Segoe UI", 10), background=CARD,
                        fieldbackground=CARD, foreground=TEXT, borderwidth=0)
        style.configure("Treeview.Heading", font=("Segoe UI", 10, "bold"),
                        background="#e8eef7", foreground=TEXT, relief="flat")
        style.map("Treeview", background=[("selected", "#cfe2ff")],
                  foreground=[("selected", TEXT)])

        # header
        head = tk.Frame(self, bg=NAVY, padx=18, pady=12)
        head.pack(fill="x")
        left = tk.Frame(head, bg=NAVY)
        left.pack(side="left")
        tk.Label(left, text="YouTube Buffer Doctor", font=("Segoe UI", 17, "bold"),
                 bg=NAVY, fg="white").pack(anchor="w")
        tk.Label(left, text="Diagnose  |  Locate  |  Fix  |  Verify        "
                            "Computer Networks case study   -   Target: " + HOST,
                 font=("Segoe UI", 9), bg=NAVY, fg=NAVY2).pack(anchor="w")
        self.elapsed = tk.Label(head, text="00:00", font=("Consolas", 14, "bold"),
                                bg=NAVY, fg="white")
        self.elapsed.pack(side="right")
        self.status = tk.Label(head, text="Idle", font=("Segoe UI", 10), bg=NAVY, fg=NAVY2)
        self.status.pack(side="right", padx=16)

        # toolbar
        bar = tk.Frame(self, bg=BG, padx=14, pady=10)
        bar.pack(fill="x")
        self.btn = self.button(bar, "Start monitoring", self.toggle, GREEN)
        self.btn.pack(side="left")
        self.button(bar, "Refresh", self.reset, ACCENT).pack(side="left", padx=8)
        self.button(bar, "Export report", self.export, "#6d4aff").pack(side="left")
        self.alert = tk.BooleanVar(value=True)
        tk.Checkbutton(bar, text="Alert sound when unstable", variable=self.alert, bg=BG,
                       fg=MUTED, selectcolor=CARD, activebackground=BG,
                       font=("Segoe UI", 9)).pack(side="right")

        bar2 = tk.Frame(self, bg=BG, padx=14)
        bar2.pack(fill="x", pady=(0, 8))
        self.gate = tk.BooleanVar(value=IS_WINDOWS)
        tk.Checkbutton(bar2, text="Measure only while a YouTube video is playing",
                       variable=self.gate, bg=BG, fg=TEXT, selectcolor=CARD,
                       activebackground=BG, font=("Segoe UI", 9, "bold")).pack(side="left")
        self.play_lbl = tk.Label(bar2, font=("Segoe UI", 9, "bold"), bg="#dde5f0", fg=MUTED,
                                 padx=12, pady=4,
                                 text="Waiting for a YouTube video..." if IS_WINDOWS
                                 else "Playback detection works on Windows only")
        self.play_lbl.pack(side="left", padx=12)

        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        pages = []
        for title in ("Live Monitor", "Throughput", "Buffer Simulator", "Fix It"):
            page = tk.Frame(nb, bg=BG, padx=12, pady=12)
            nb.add(page, text=title)
            pages.append(page)
        self.build_monitor(pages[0])
        self.build_throughput(pages[1])
        self.build_simulator(pages[2])
        self.build_fix(pages[3])

    def build_monitor(self, page):
        self.banner = tk.Label(page, text="", font=("Segoe UI", 14, "bold"), fg="white",
                               bg="#6b7a90", pady=11)
        self.banner.pack(fill="x", pady=(0, 10))
        row = tk.Frame(page, bg=BG)
        row.pack(fill="x")
        for i, (key, title) in enumerate([
                ("sent", "Pings sent"), ("lost", "Lost"), ("loss", "Packet loss"),
                ("min", "Min delay"), ("avg", "Avg delay"), ("max", "Max delay"),
                ("p95", "95th percentile"), ("jitter", "Jitter")]):
            self.cards[key] = self.card(row, title, i, self.cards)
        self.recent = tk.Label(page, text="", font=("Consolas", 10), bg=BG, fg=MUTED, anchor="w")
        self.recent.pack(fill="x", pady=(8, 4))
        self.canvas = tk.Canvas(page, bg=CARD, height=220, highlightbackground=BORDER,
                                highlightthickness=1)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda e: self.draw())
        bottom = tk.Frame(page, bg=BG, pady=8)
        bottom.pack(fill="x")
        bottom.columnconfigure(0, weight=1)
        bottom.columnconfigure(1, weight=1)
        for col, title in enumerate(("Ping log", "Suggestions to reduce buffering")):
            tk.Label(bottom, text=title, bg=BG, fg=MUTED, font=("Segoe UI", 9, "bold")
                     ).grid(row=0, column=col, sticky="w", padx=(0 if col == 0 else 8, 0))
        self.log = self.textbox(bottom, 8, ("Consolas", 9))
        self.log.grid(row=1, column=0, sticky="nsew")
        self.tips = self.textbox(bottom, 8)
        self.tips.grid(row=1, column=1, sticky="nsew", padx=(8, 0))

    def build_throughput(self, page):
        row = tk.Frame(page, bg=BG)
        row.pack(fill="x")
        self.tcards["speed"] = self.card(row, "Download speed", 0, self.tcards,
                                         "measured by the speed test")
        self.tcards["best"] = self.card(row, "Best smooth quality", 1, self.tcards,
                                        "with 50% safety headroom")
        self.tcards["mathis"] = self.card(row, "TCP ceiling (Mathis)", 2, self.tcards,
                                          "from your delay + packet loss")
        self.tcards["play"] = self.card(row, "During YouTube playback", 3, self.tcards,
                                        "avg / peak download rate")
        ctl = tk.Frame(page, bg=BG, pady=10)
        ctl.pack(fill="x")
        self.speed_btn = self.button(ctl, "Run speed test", self.start_speed_test, ACCENT)
        self.speed_btn.pack(side="left")
        self.speed_lbl = tk.Label(ctl, text="Downloads test data for up to %d s to measure real "
                                  "throughput." % SPEED_SECONDS, bg=BG, fg=MUTED,
                                  font=("Segoe UI", 10))
        self.speed_lbl.pack(side="left", padx=12)
        tk.Label(page, text="Playback readiness by video quality", bg=BG, fg=TEXT,
                 font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(4, 4))
        self.ready_tree = ttk.Treeview(page, columns=("q", "need", "status"), show="headings",
                                       height=8)
        for col, text, w in (("q", "Quality", 160), ("need", "Needs (approx.)", 160),
                             ("status", "Status on your connection", 320)):
            self.ready_tree.heading(col, text=text)
            self.ready_tree.column(col, width=w, anchor="w")
        for tag, colour in (("ok", GREEN), ("marginal", AMBER), ("slow", RED)):
            self.ready_tree.tag_configure(tag, foreground=colour)
        self.ready_tree.pack(fill="x")
        note = self.textbox(page, 6)
        note.pack(fill="both", expand=True, pady=(10, 0))
        note.insert("end",
                    "How to read this tab\n"
                    "- Ping shows delay and loss but NOT bandwidth. The speed test fills that gap, so "
                    "your case study covers all three: delay, packet loss and throughput.\n"
                    "- The speed test downloads from Cloudflare's public test server, not from YouTube "
                    "itself; use 'Stats for nerds' in YouTube to confirm the real YouTube speed.\n"
                    "- Mathis model: TCP throughput <= (MSS / RTT) x (1.22 / sqrt(loss)). It shows "
                    "mathematically why more delay and more loss lower the achievable speed. It is "
                    "an estimate (ping loss is not exactly TCP loss) and needs some loss to be > 0.\n"
                    "- 'During YouTube playback' is the real download rate of this PC (via netstat) "
                    "while a video was playing, so keep other downloads closed. Don't run the speed "
                    "test while a video plays - it would compete with it.\n"
                    "- Required bitrates per quality are approximate typical values.")
        note.config(state="disabled")

    def build_simulator(self, page):
        top = tk.Frame(page, bg=BG)
        top.pack(fill="x")
        self.sim_btn = self.button(top, "Run simulation", self.run_sim, "#6d4aff")
        self.sim_btn.pack(side="left")
        self.sim_note = tk.Label(top, text="Replays your measured speed + ping conditions through "
                                 "a %d-second video buffer model." % SIM_SECONDS, bg=BG, fg=MUTED,
                                 font=("Segoe UI", 10))
        self.sim_note.pack(side="left", padx=12)
        cols = ("q", "need", "startup", "stalls", "stall", "result")
        self.sim_tree = ttk.Treeview(page, columns=cols, show="headings", height=8)
        for col, text, w in (("q", "Quality", 130), ("need", "Needs", 100),
                             ("startup", "Startup delay", 120), ("stalls", "Stalls", 90),
                             ("stall", "Time stalled", 120), ("result", "Result", 180)):
            self.sim_tree.heading(col, text=text)
            self.sim_tree.column(col, width=w, anchor="w")
        for tag, colour in (("ok", GREEN), ("marginal", AMBER), ("slow", RED)):
            self.sim_tree.tag_configure(tag, foreground=colour)
        self.sim_tree.pack(fill="x", pady=(10, 8))
        self.sim_tree.bind("<<TreeviewSelect>>", self.on_sim_select)
        self.sim_canvas = tk.Canvas(page, bg=CARD, height=190, highlightbackground=BORDER,
                                    highlightthickness=1)
        self.sim_canvas.pack(fill="both", expand=True)
        self.sim_canvas.bind("<Configure>", lambda e: self.draw_sim())
        tk.Label(page, text="Automatic diagnosis (for your conclusion)", bg=BG, fg=TEXT,
                 font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(8, 4))
        self.diag = self.textbox(page, 6)
        self.diag.pack(fill="x")
        self.show_diagnosis()

    # ---------------------------------------------------------- Fix It tab
    def build_fix(self, page):
        row = tk.Frame(page, bg=BG)
        row.pack(fill="x")
        self.fcards["where"] = self.card(row, "Where is the problem?", 0, self.fcards, "router test vs internet test")
        self.fcards["router"] = self.card(row, "Router delay", 1, self.fcards, "pings to your own router")
        self.fcards["wifi"] = self.card(row, "Wi-Fi signal", 2, self.fcards, "from Windows netsh")
        self.fcards["dns"] = self.card(row, "Fastest DNS", 3, self.fcards, "speed of 4 DNS servers")
        ctl = tk.Frame(page, bg=BG, pady=8)
        ctl.pack(fill="x")
        self.check_btn = self.button(ctl, "Run full check", self.run_check, ACCENT)
        self.check_btn.pack(side="left")
        self.button(ctl, "Flush DNS cache", self.flush_dns, GREEN).pack(side="left", padx=8)
        self.button(ctl, "Open Wi-Fi settings", self.open_wifi, "#475569").pack(side="left")
        self.fix_lbl = tk.Label(ctl, text="'Run full check' tests your Wi-Fi and compares DNS servers.",
                                bg=BG, fg=MUTED, font=("Segoe UI", 10))
        self.fix_lbl.pack(side="left", padx=12)
        tk.Label(page, text="Action plan (most important first)", bg=BG, fg=TEXT,
                 font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(2, 4))
        self.plan = self.textbox(page, 4)
        self.plan.pack(fill="both", expand=True)
        for tag, colour in (("HIGH", RED), ("MED", AMBER), ("LOW", MUTED), ("OK", GREEN)):
            self.plan.tag_configure(tag, foreground=colour, font=("Segoe UI", 10, "bold"))
        tk.Label(page, text="Prove it worked: before vs after", bg=BG, fg=TEXT,
                 font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(10, 4))
        ctl2 = tk.Frame(page, bg=BG)
        ctl2.pack(fill="x", pady=(0, 6))
        self.button(ctl2, "Save as BEFORE", lambda: self.save_snapshot("before"), "#475569").pack(side="left")
        self.button(ctl2, "Save as AFTER", lambda: self.save_snapshot("after"), GREEN).pack(side="left", padx=8)
        self.snap_lbl = tk.Label(ctl2, bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w",
                                 text="1) monitor 1-2 min, Save BEFORE  2) apply a fix  3) click Refresh, "
                                      "monitor again, Save AFTER")
        self.snap_lbl.pack(side="left", padx=8)
        self.cmp_tree = ttk.Treeview(page, columns=("m", "b", "a", "c"), show="headings", height=6)
        for col, text, w in (("m", "Metric", 240), ("b", "Before", 140), ("a", "After", 140),
                             ("c", "Change", 220)):
            self.cmp_tree.heading(col, text=text)
            self.cmp_tree.column(col, width=w, anchor="w")
        for tag, colour in (("ok", GREEN), ("slow", RED)):
            self.cmp_tree.tag_configure(tag, foreground=colour)
        self.cmp_tree.pack(fill="x")

    def run_check(self):
        self.check_btn.config(state="disabled")
        self.fix_lbl.config(text="Checking Wi-Fi and benchmarking DNS servers (about 10-20 s)...", fg=MUTED)
        threading.Thread(target=self.check_worker, daemon=True).start()

    def check_worker(self):
        try:
            gw, dns_ip = net_config() if IS_WINDOWS else (None, None)
            self.fq.put(("check", gw, wifi_info(), dns_benchmark(dns_ip)))
        except Exception as err:
            self.fq.put(("error", str(err)))

    def on_fix_event(self, ev):
        self.check_btn.config(state="normal")
        if ev[0] == "check":
            self.gw = self.gw or ev[1]
            self.wifi, self.dns_res = ev[2], ev[3]
            self.fix_lbl.config(text="Check finished.", fg=GREEN)
            self.update_fix_view()
        else:
            self.fix_lbl.config(text="Check failed (%s)." % ev[1], fg=RED)

    def flush_dns(self):
        if not IS_WINDOWS:
            self.fix_lbl.config(text="Flushing DNS from here works on Windows only.", fg=RED)
            return
        ok = "success" in run_cmd(["ipconfig", "/flushdns"]).lower()
        self.fix_lbl.config(text="DNS cache flushed." if ok else
                            "Flushing DNS needs administrator rights: close the app, open CMD with Run as administrator, start it again.",
                            fg=GREEN if ok else RED)

    def open_wifi(self):
        try:
            os.startfile("ms-settings:network-wifi")
        except (AttributeError, OSError):
            self.fix_lbl.config(text="Opening Windows settings works on Windows only.", fg=RED)

    def update_fix_view(self):
        s, _ = analyse(self.rtts, self.sent, self.lost)
        g = analyse(self.g_rtts, self.g_sent, self.g_lost)[0] if self.g_sent else None
        res = analyze_fix(s, g, self.wifi, self.dns_res, self.thr, self.gw)
        self.fix_result = res
        f = self.fcards
        f["where"].config(text=res["title"], fg=res["colour"], font=("Segoe UI", 14, "bold"))
        if g and self.g_rtts:
            bad = g["loss"] >= 1 or g["jitter"] >= 15 or g["avg"] >= 25
            f["router"].config(text="%.1f ms | %.1f%% loss" % (g["avg"], g["loss"]),
                               fg=RED if bad else GREEN, font=("Segoe UI", 14, "bold"))
        else:
            f["router"].config(text="-", fg=TEXT)
        if self.wifi and self.wifi.get("connected"):
            f["wifi"].config(text="%d%%  %s" % (self.wifi["signal"], self.wifi["band"]),
                             fg=self.colour(100 - self.wifi["signal"], 30, 50), font=("Segoe UI", 15, "bold"))
        else:
            f["wifi"].config(text="-" if self.wifi is None else "Not available", fg=TEXT)
        valid = [r for r in (self.dns_res or []) if r["ms"] is not None]
        if valid:
            b = min(valid, key=lambda r: r["ms"])
            f["dns"].config(text="%s %.0f ms" % (b["name"], b["ms"]), font=("Segoe UI", 14, "bold"))
        else:
            f["dns"].config(text="-")
        if res["plan"] != self.last_plan:
            self.last_plan = res["plan"]
            self.plan.delete("1.0", "end")
            for sev, text in res["plan"]:
                self.plan.insert("end", sev + "  ", sev)
                self.plan.insert("end", text + "\n\n")

    def snapshot(self):
        s, _ = analyse(self.rtts, self.sent, self.lost)
        g = analyse(self.g_rtts, self.g_sent, self.g_lost)[0] if self.g_sent >= 10 else None
        return {"avg": s["avg"], "jitter": s["jitter"], "loss": s["loss"], "score": quality_score(s),
                "gw": g["avg"] if g else None, "thr": self.thr, "time": datetime.now().strftime("%H:%M:%S")}

    def save_snapshot(self, which):
        if self.sent < 10:
            self.snap_lbl.config(text="Collect at least 10 pings first (monitoring on, video playing).", fg=RED)
            return
        if which == "before":
            self.snap_before = self.snapshot()
        else:
            self.snap_after = self.snapshot()
        desc = lambda x: "not saved" if not x else "saved %s (score %d)" % (x["time"], x["score"])
        self.snap_lbl.config(text="BEFORE: %s   |   AFTER: %s" % (desc(self.snap_before), desc(self.snap_after)),
                             fg=TEXT)
        self.update_compare()

    def compare_rows(self):
        b, a, rows = self.snap_before, self.snap_after, []
        for label, key, higher, fmt in COMPARE_METRICS:
            bv = b.get(key) if b else None
            av = a.get(key) if a else None
            bt = fmt % bv if bv is not None else "-"
            at = fmt % av if av is not None else "-"
            change, tag = "-", ""
            if bv is not None and av is not None:
                d = av - bv
                pct = (" (%+.0f%%)" % (d / bv * 100)) if bv else ""
                change = (fmt.replace("%", "%+") % d) + pct
                if abs(d) > 1e-9:
                    tag = "ok" if (d > 0) == higher else "slow"
            rows.append((label, bt, at, change, tag))
        return rows

    def update_compare(self):
        for item in self.cmp_tree.get_children():
            self.cmp_tree.delete(item)
        for label, bt, at, change, tag in self.compare_rows():
            self.cmp_tree.insert("", "end", values=(label, bt, at, change), tags=(tag,))

    # ---------------------------------------------------------- ping control
    def toggle(self):
        self.stop() if self.proc else self.start()

    def start(self):
        self.clear_data()
        cmd = ["ping", "-t", HOST] if IS_WINDOWS else ["ping", HOST]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0
        try:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         text=True, creationflags=flags)
        except FileNotFoundError:
            self.status.config(text="'ping' command not found")
            return
        threading.Thread(target=self.reader, args=(self.proc,), daemon=True).start()
        self.gw = net_config()[0] if IS_WINDOWS else None   # also ping the router to locate faults
        if self.gw:
            try:
                self.gproc = subprocess.Popen(["ping", "-t", self.gw], stdout=subprocess.PIPE,
                                              stderr=subprocess.STDOUT, text=True, creationflags=flags)
                threading.Thread(target=self.reader, args=(self.gproc,), daemon=True).start()
            except OSError:
                self.gproc = None
        self.btn.config(text="Stop monitoring", bg=RED, activebackground=RED)
        self.status.config(text="Monitoring...", fg="#7ee2a8")
        self.refresh()

    def stop(self, message="Stopped"):
        if self.gproc:
            try:
                self.gproc.terminate()
            except OSError:
                pass
            self.gproc = None
        if self.proc:
            try:
                self.proc.terminate()
            except OSError:
                pass
            self.proc = None
        self.btn.config(text="Start monitoring", bg=GREEN, activebackground=GREEN)
        self.status.config(text=message, fg=NAVY2)

    def reader(self, proc):
        for line in proc.stdout:
            self.q.put((proc, line.rstrip()))
        self.q.put((proc, None))

    def clear_data(self):
        self.rtts, self.sent, self.lost = [], 0, 0
        self.samples, self.stamps = [], []
        self.t0, self.shown_secs, self.prev_key = time.time(), -1, "collecting"
        self.play_secs, self.play_rates = 0, []
        self.g_rtts, self.g_sent, self.g_lost = [], 0, 0
        self.log.delete("1.0", "end")

    def reset(self):
        """Refresh: clear ping statistics, graph and log. A running test keeps going."""
        while not self.q.empty():
            try:
                self.q.get_nowait()
            except queue.Empty:
                break
        self.clear_data()
        self.refresh()

    # ---------------------------------------------------------- speed test
    def start_speed_test(self):
        if IS_WINDOWS and self.playing:
            self.speed_lbl.config(text="A video is playing - pause it first, the test would "
                                       "compete with it.", fg=RED)
            return
        self.speed_btn.config(state="disabled")
        self.speed_lbl.config(text="Testing... (this takes up to %d seconds)" % SPEED_SECONDS,
                              fg=MUTED)
        threading.Thread(target=self.speed_worker, daemon=True).start()

    def speed_worker(self):
        try:
            req = urllib.request.Request(SPEED_URL, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                start, total = time.time(), 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    el = time.time() - start
                    self.sq.put(("progress", total * 8 / max(el, 1e-6) / 1e6, el))
                    if el >= SPEED_SECONDS:
                        break
            el = max(time.time() - start, 1e-6)
            self.sq.put(("done", total * 8 / el / 1e6, total, el))
        except Exception as err:                      # no internet, blocked, timeout...
            self.sq.put(("error", str(err)))

    def on_speed_event(self, ev):
        if ev[0] == "progress":
            self.speed_lbl.config(text="Testing... %.1f Mbps so far" % ev[1], fg=MUTED)
        elif ev[0] == "done":
            self.thr = ev[1]
            self.speed_btn.config(state="normal")
            self.speed_lbl.config(text="Done: %.1f MB downloaded in %.1f s" % (ev[2] / 1e6, ev[3]),
                                  fg=GREEN)
            self.update_throughput_view()
            self.run_sim()
        else:
            self.speed_btn.config(state="normal")
            self.speed_lbl.config(text="Speed test failed (%s). Check your internet connection." % ev[1],
                                  fg=RED)

    # ---------------------------------------------------------- playback detection
    def detector(self):
        """Background thread: is a YouTube tab open AND is data streaming in?"""
        prev, last_active = None, 0.0
        while True:
            now = time.time()
            try:
                title_ok = bool(youtube_windows())
            except Exception:
                title_ok = False
            rx, rate = read_rx_bytes(), 0.0
            if rx is not None:
                if prev is not None and rx >= prev[0]:
                    rate = (rx - prev[0]) * 8 / max(now - prev[1], 1e-3) / 1e6
                prev = (rx, now)
            if rate >= ACTIVE_MBPS:
                last_active = now
            playing = title_ok and (now - last_active) <= PLAY_HOLD
            self.dq.put((playing, title_ok, rate))
            time.sleep(1.0)

    def on_detect(self, ev):
        playing, title_ok, rate = ev
        changed = playing != self.playing
        self.playing, self.title_ok = playing, title_ok
        if playing and self.proc:
            self.play_secs += 1
            self.play_rates = (self.play_rates + [rate])[-3600:]
        if playing:
            self.play_lbl.config(bg=GREEN, fg="white", text="\u25cf PLAYING  %.1f Mbps   |   measured %02d:%02d"
                                 % (rate, *divmod(self.play_secs, 60)))
        elif title_ok:
            self.play_lbl.config(bg="#f3e3b8", fg="#6b4b00", text="YouTube is open - no streaming detected")
        else:
            self.play_lbl.config(bg="#dde5f0", fg=MUTED, text="Waiting for a YouTube video...")
        if changed:
            self.refresh()

    # ---------------------------------------------------------- data flow
    def poll(self):
        changed = False
        try:
            while True:
                proc, line = self.q.get_nowait()
                if proc is self.gproc and line is not None:
                    self.handle_gw(line)
                    continue
                if proc is not self.proc:
                    continue
                if line is None:
                    self.stop("Ping ended - check your connection")
                    break
                changed |= self.handle(line)
        except queue.Empty:
            pass
        try:
            while True:
                self.on_speed_event(self.sq.get_nowait())
        except queue.Empty:
            pass
        try:
            while True:
                self.on_fix_event(self.fq.get_nowait())
        except queue.Empty:
            pass
        try:
            while True:
                self.on_detect(self.dq.get_nowait())
        except queue.Empty:
            pass
        if changed:
            self.refresh()
        if self.proc and self.t0:
            secs = int(time.time() - self.t0)
            if secs != self.shown_secs:
                self.shown_secs = secs
                self.elapsed.config(text="%02d:%02d" % divmod(secs, 60))
        self.after(150, self.poll)

    def handle(self, line):
        m = TIME_RE.search(line)
        failed = (not m) and any(w in line.lower() for w in FAIL_WORDS) \
            and "statistics" not in line.lower()
        if not m and not failed:
            return False
        if self.gate.get() and IS_WINDOWS and not self.playing:
            self.log.insert("end", "(idle, not counted) " + line + "\n")
            self.log.see("end")
            return False
        self.sent += 1
        if m:
            rtt = float(m.group(1))
            self.rtts.append(rtt)
            self.samples.append(rtt)
        else:
            self.lost += 1
            self.samples.append(None)
        self.stamps.append(time.time())
        self.log.insert("end", line + "\n")
        if int(self.log.index("end-1c").split(".")[0]) > 400:
            self.log.delete("1.0", "50.0")
        self.log.see("end")
        return True

    def handle_gw(self, line):
        """Count a ping to the router (same playback gate as the YouTube ping)."""
        m = TIME_RE.search(line)
        failed = (not m) and any(w in line.lower() for w in FAIL_WORDS) \
            and "statistics" not in line.lower()
        if (not m and not failed) or (self.gate.get() and IS_WINDOWS and not self.playing):
            return
        self.g_sent += 1
        if m:
            self.g_rtts.append(float(m.group(1)))
        else:
            self.g_lost += 1

    # ---------------------------------------------------------- evaluation / views
    def evaluate(self):
        s, _ = analyse(self.rtts, self.sent, self.lost)
        recent = self.samples[-WINDOW:]
        r_rtts = [x for x in recent if x is not None]
        r, tips = analyse(r_rtts, len(recent), len(recent) - len(r_rtts))
        key = verdict(r)
        last = recent[-RECOVER:]
        if (key in ("fair", "unstable") and len(last) == RECOVER
                and all(x is not None and x < 80 for x in last)):
            key = "recovering"
            tips.insert(0, "The connection has just recovered (the last %d pings are fast and "
                           "none were lost). Keep it running for ~%d more pings for a stable "
                           "verdict." % (RECOVER, WINDOW - RECOVER))
        return s, r, tips, key, quality_score(r)

    @staticmethod
    def colour(value, good, warn):
        return GREEN if value < good else AMBER if value < warn else RED

    def refresh(self):
        s, r, tips, key, score = self.evaluate()
        text, colour = VERDICTS[key]
        if key == "collecting" and self.proc and self.gate.get() and IS_WINDOWS and not self.playing:
            text, colour = ("WAITING FOR A YOUTUBE VIDEO - play one in your browser; "
                            "measuring starts automatically"), "#3b4a63"
        if key != "collecting":
            text += "     |     Quality score: %d/100" % score
        self.banner.config(text=text, bg=colour)
        if key == "unstable" and self.prev_key != "unstable" and self.alert.get():
            try:
                self.bell()
            except tk.TclError:
                pass
        self.prev_key = key

        has, c = bool(self.rtts), self.cards
        c["sent"].config(text=str(s["sent"]))
        c["lost"].config(text=str(s["lost"]), fg=GREEN if s["lost"] == 0 else RED)
        c["loss"].config(text="%.1f%%" % s["loss"], fg=self.colour(s["loss"], 1, 5))
        c["min"].config(text="%.0f ms" % s["min"] if has else "-")
        c["avg"].config(text="%.0f ms" % s["avg"] if has else "-", fg=self.colour(s["avg"], 80, 150))
        c["max"].config(text="%.0f ms" % s["max"] if has else "-")
        c["p95"].config(text="%.0f ms" % s["p95"] if has else "-")
        c["jitter"].config(text="%.1f ms" % s["jitter"] if has else "-",
                           fg=self.colour(s["jitter"], 10, 30))
        n = min(len(self.samples), WINDOW)
        self.recent.config(text=(f"Last {n} pings:  loss {r['loss']:.1f}%   avg {r['avg']:.0f} ms   "
                                 f"max {r['max']:.0f} ms   jitter {r['jitter']:.1f} ms"))
        self.tips.delete("1.0", "end")
        for t in tips:
            self.tips.insert("end", "\u2022 " + t + "\n\n")
        self.draw()
        self.update_throughput_view()
        self.update_fix_view()

    def update_throughput_view(self):
        s, _ = analyse(self.rtts, self.sent, self.lost)
        t = self.tcards
        t["speed"].config(text="%.1f Mbps" % self.thr if self.thr else "-")
        t["best"].config(text=(best_resolution(self.thr) or "Below 144p") if self.thr else "-")
        if s["sent"] >= 10 and self.rtts:
            m = mathis_mbps(s["avg"], s["loss"])
            t["mathis"].config(text="%.1f Mbps" % m if m else "No loss seen")
        else:
            t["mathis"].config(text="-")
        if self.play_rates:
            t["play"].config(text="%.1f / %.1f Mbps" % (statistics.mean(self.play_rates),
                                                         max(self.play_rates)), font=("Segoe UI", 15, "bold"))
        else:
            t["play"].config(text="-")
        if self.ready_for != self.thr:
            self.ready_for = self.thr
            for item in self.ready_tree.get_children():
                self.ready_tree.delete(item)
            for name, need in RESOLUTIONS:
                if self.thr is None:
                    status, tag = "Run the speed test", ""
                elif self.thr >= need * HEADROOM:
                    status, tag = "Smooth", "ok"
                elif self.thr >= need:
                    status, tag = "Marginal - may buffer", "marginal"
                else:
                    status, tag = "Too slow - will buffer", "slow"
                self.ready_tree.insert("", "end", values=(name, "%.1f Mbps" % need, status),
                                       tags=(tag,))

    def draw(self):
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 120 or h < 80:
            return
        left, right, top, bottom = 48, 14, 28, 22
        pw, ph = w - left - right, h - top - bottom
        data = self.samples[-GRAPH_POINTS:]
        vals = [d for d in data if d is not None]
        ymax = max(vals + [100]) * 1.1
        offset = GRAPH_POINTS - len(data)
        px = lambda i: left + (offset + i) / (GRAPH_POINTS - 1) * pw
        py = lambda v: top + ph - v / ymax * ph

        c.create_text(left, 13, anchor="w", fill=TEXT, font=("Segoe UI", 10, "bold"),
                      text="Round-trip time to %s (ms) - last %d pings" % (HOST, GRAPH_POINTS))
        for k in range(5):
            v = ymax * k / 4
            c.create_line(left, py(v), w - right, py(v), fill=GRID)
            c.create_text(left - 6, py(v), anchor="e", fill=MUTED, text="%.0f" % v,
                          font=("Segoe UI", 8))
        if ymax > 80:
            c.create_line(left, py(80), w - right, py(80), fill=AMBER, dash=(4, 4))
            c.create_text(w - right - 2, py(80) - 8, anchor="e", fill=AMBER,
                          text="80 ms (good limit)", font=("Segoe UI", 8))
        if vals:
            avg = statistics.mean(vals)
            c.create_line(left, py(avg), w - right, py(avg), fill=ACCENT, dash=(2, 4))
            c.create_text(left + 4, py(avg) - 8, anchor="w", fill=ACCENT,
                          text="avg %.0f ms" % avg, font=("Segoe UI", 8))
        prev = None
        for i, d in enumerate(data):
            x = px(i)
            if d is None:
                c.create_line(x, top, x, top + ph, fill=RED, width=2)
                prev = None
                continue
            y = py(d)
            if prev:
                c.create_line(prev[0], prev[1], x, y, fill=ACCENT, width=2)
            dot = GREEN if d < 80 else AMBER if d < 150 else RED
            c.create_oval(x - 3, y - 3, x + 3, y + 3, fill=dot, outline=dot)
            prev = (x, y)
        c.create_text(w - right, h - 9, anchor="e", fill=MUTED, font=("Segoe UI", 8),
                      text="green < 80 ms   amber < 150 ms   red >= 150 ms   red bar = lost packet")

    # ---------------------------------------------------------- simulator
    def run_sim(self):
        if self.thr is None:
            self.sim_note.config(text="Run the speed test on the Throughput tab first.", fg=RED)
            return
        factors = network_factors(self.samples[-SIM_SECONDS:])
        self.sim_results = {n: simulate_buffer(self.thr, need, factors) for n, need in RESOLUTIONS}
        self.sim_note.config(text="Used %.1f Mbps measured speed and %d recorded pings."
                             % (self.thr, len(self.samples)), fg=MUTED)
        for item in self.sim_tree.get_children():
            self.sim_tree.delete(item)
        for name, need in RESOLUTIONS:
            res = self.sim_results[name]
            label = sim_label(res)
            tag = "ok" if label == "Smooth" else "marginal" if label == "Minor buffering" else "slow"
            self.sim_tree.insert("", "end", iid=name, tags=(tag,), values=(
                name, "%.1f Mbps" % need, "%d s" % res["startup"], res["stalls"],
                "%d s" % res["stall_time"], label))
        self.sim_name = self.sim_name if self.sim_name in self.sim_results else "1080p"
        try:
            self.sim_tree.selection_set(self.sim_name)
        except tk.TclError:
            pass
        self.draw_sim()
        self.show_diagnosis()

    def on_sim_select(self, _event):
        sel = self.sim_tree.selection()
        if sel:
            self.sim_name = sel[0]
            self.draw_sim()

    def draw_sim(self):
        c = self.sim_canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        res = self.sim_results.get(self.sim_name)
        if w < 120 or h < 80:
            return
        if not res:
            c.create_text(w / 2, h / 2, fill=MUTED, font=("Segoe UI", 11),
                          text="Run the speed test, then the simulation, to see the buffer level here.")
            return
        left, right, top, bottom = 48, 14, 28, 22
        pw, ph = w - left - right, h - top - bottom
        series = res["series"]
        ymax = max(10.0, max(b for b, _ in series) * 1.1)
        px = lambda i: left + i / (SIM_SECONDS - 1) * pw
        py = lambda v: top + ph - v / ymax * ph
        c.create_text(left, 13, anchor="w", fill=TEXT, font=("Segoe UI", 10, "bold"),
                      text="Video buffer level (seconds of video) - %s    stalls: %d   time stalled: %d s"
                      % (self.sim_name, res["stalls"], res["stall_time"]))
        for k in range(5):
            v = ymax * k / 4
            c.create_line(left, py(v), w - right, py(v), fill=GRID)
            c.create_text(left - 6, py(v), anchor="e", fill=MUTED, text="%.0f" % v,
                          font=("Segoe UI", 8))
        step = pw / (SIM_SECONDS - 1)
        for i, (_, playing) in enumerate(series):
            if not playing:                      # shaded = waiting / stalled
                c.create_rectangle(px(i) - step / 2, top, px(i) + step / 2, top + ph,
                                   fill="#fde4e4", outline="")
        pts = []
        for i, (b, _) in enumerate(series):
            pts += [px(i), py(b)]
        c.create_line(*pts, fill=ACCENT, width=2)
        c.create_text(w - right, h - 9, anchor="e", fill=MUTED, font=("Segoe UI", 8),
                      text="x-axis: 0-%d s of playback     pink area = video paused (startup or stall)"
                      % SIM_SECONDS)

    def show_diagnosis(self):
        s, _ = analyse(self.rtts, self.sent, self.lost)
        self.diag.delete("1.0", "end")
        for line in diagnose(s, self.thr):
            self.diag.insert("end", "\u2022 " + line + "\n")

    # ---------------------------------------------------------- export
    def export(self):
        if not self.sent:
            messagebox.showinfo("Nothing to export", "Run the live monitor first, then export.")
            return
        s, r, tips, key, score = self.evaluate()
        default = "buffer_report_%s.txt" % datetime.now().strftime("%Y%m%d_%H%M%S")
        path = filedialog.asksaveasfilename(defaultextension=".txt", initialfile=default,
                                            filetypes=[("Text report", "*.txt")])
        if not path:
            return
        duration = int(time.time() - self.t0) if self.t0 else 0
        m = mathis_mbps(s["avg"], s["loss"]) if self.rtts else None
        lines = [
            "YOUTUBE BUFFER ANALYZER - REPORT",
            "Generated : " + datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "Target    : " + HOST,
            "Duration  : %02d:%02d" % divmod(duration, 60),
            "", "1. DELAY, JITTER AND PACKET LOSS (ping)",
            "  Pings sent   : %d" % s["sent"],
            "  Packets lost : %d (%.1f%%)" % (s["lost"], s["loss"]),
            "  Delay min/avg/max : %.0f / %.0f / %.0f ms" % (s["min"], s["avg"], s["max"]),
            "  95th percentile   : %.0f ms" % s["p95"],
            "  Jitter            : %.1f ms" % s["jitter"],
            "  Last %d pings: loss %.1f%%, avg %.0f ms, jitter %.1f ms"
            % (min(len(self.samples), WINDOW), r["loss"], r["avg"], r["jitter"]),
            "  Verdict : %s" % VERDICTS[key][0],
            "  Quality score (last %d pings): %d/100" % (WINDOW, score),
            "", "2. THROUGHPUT",
        ]
        if self.thr is None:
            lines.append("  Speed test not run.")
        else:
            lines += ["  Measured download speed : %.1f Mbps (Cloudflare test server)" % self.thr,
                      "  Best smooth quality     : %s (with %.0f%% headroom)"
                      % (best_resolution(self.thr) or "below 144p", (HEADROOM - 1) * 100)]
        lines.append("  Mathis TCP ceiling      : %s" %
                     ("%.1f Mbps  [(MSS/RTT) x 1.22/sqrt(loss)]" % m if m else "n/a (no packet loss seen)"))
        if self.play_rates:
            lines.append("  Observed during YouTube playback: avg %.1f Mbps, peak %.1f Mbps (%02d:%02d measured)"
                         % (statistics.mean(self.play_rates), max(self.play_rates), *divmod(self.play_secs, 60)))
        lines.append("  Measured only while a video played: %s" % ("yes" if self.gate.get() and IS_WINDOWS else "no"))
        lines += ["", "3. BUFFER SIMULATION (%d s playback, %.0f s start buffer)" % (SIM_SECONDS, START_BUFFER)]
        if not self.sim_results:
            lines.append("  Simulation not run.")
        else:
            lines.append("  %-12s %-10s %-9s %-7s %-8s %s" % ("Quality", "Needs", "Startup", "Stalls", "Stalled", "Result"))
            for name, need in RESOLUTIONS:
                x = self.sim_results[name]
                lines.append("  %-12s %-10s %-9s %-7d %-8s %s" % (
                    name, "%.1f Mbps" % need, "%d s" % x["startup"], x["stalls"],
                    "%d s" % x["stall_time"], sim_label(x)))
        lines += ["", "4. DIAGNOSIS"] + ["  - " + d for d in diagnose(s, self.thr)]
        fx = self.fix_result
        lines += ["", "5. WHERE IS THE PROBLEM AND HOW TO FIX IT",
                  "  Location : " + (fx["title"] if fx else "n/a")]
        if self.g_sent:
            g, _ = analyse(self.g_rtts, self.g_sent, self.g_lost)
            lines.append("  Router (%s): avg %.1f ms, jitter %.1f ms, loss %.1f%% (%d pings)"
                         % (self.gw, g["avg"], g["jitter"], g["loss"], g["sent"]))
        if self.wifi and self.wifi.get("connected"):
            lines.append("  Wi-Fi: signal %d%%, band %s, channel %s, %s" % (
                self.wifi["signal"], self.wifi["band"], self.wifi["channel"], self.wifi["radio"]))
        for r in self.dns_res or []:
            lines.append("  DNS %-17s %-15s %s" % (r["name"], r["ip"],
                         "%.0f ms" % r["ms"] if r["ms"] is not None else "no answer"))
        if fx:
            lines.append("  Action plan:")
            lines += ["    [%s] %s" % (sev, t) for sev, t in fx["plan"]]
        n = 6
        if self.snap_before and self.snap_after:
            lines += ["", "6. BEFORE vs AFTER (%s -> %s)" % (self.snap_before["time"], self.snap_after["time"])]
            lines += ["  %-26s %-10s %-10s %s" % row[:4] for row in self.compare_rows()]
            n = 7
        lines += ["", "%d. SUGGESTIONS" % n] + ["  - " + t for t in tips]
        lines += ["", "Notes: ping measures delay/loss of its own probes, not video throughput. The speed",
                  "test measures speed to Cloudflare, not YouTube. Verdict limits, the score, video",
                  "bitrates and the buffer simulation are simplified, rule-of-thumb models."]
        csv_path = os.path.splitext(path)[0] + "_pings.csv"
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            with open(csv_path, "w", newline="", encoding="utf-8") as f:
                wr = csv.writer(f)
                wr.writerow(["ping_no", "time", "rtt_ms", "lost"])
                for n, (ts, rtt) in enumerate(zip(self.stamps, self.samples), 1):
                    wr.writerow([n, datetime.fromtimestamp(ts).strftime("%H:%M:%S"),
                                 "" if rtt is None else rtt, 1 if rtt is None else 0])
        except OSError as err:
            messagebox.showerror("Export failed", str(err))
            return
        messagebox.showinfo("Report saved", "Saved:\n%s\n%s" % (path, csv_path))


if __name__ == "__main__":
    app = App()
    app.protocol("WM_DELETE_WINDOW", lambda: (app.stop(), app.destroy()))
    app.mainloop()
