# -*- coding: utf-8 -*-
"""
Online4Tech Feeds Web Interface (v6.3 - Web Player with mpegts.js)
Serves on port 8776:
  /                 - services page (scanned services, M3U/VLC/HLS buttons)
  /player           - web player page (feeds list + in-browser player)
  /api/feeds        - feeds list as JSON
  /watch?idx=N      - request a zap to feed N (writes pending file for the
                      plugin's main-thread timer to pick up)
  /status?idx=N     - zap/stream state for feed N (tuning / ready)
  /mpegts.js        - bundled mpegts.js library (served locally, no CDN)
  /proxy?ref=...    - same-origin relay of the OpenWebif :8001 TS stream
  /m3u?id=...       - M3U playlist for a scanned service
  /hls?id=...       - HLS playlist for a scanned service

Pending-watch file format (consumed by the plugin screen's timer on the
Enigma2 main thread — the webserver thread must never call Enigma2
session code directly):
  /tmp/Online4TechFeeds_web_watch.json
  {"idx": <feed index in the feeds list>, "ts": <epoch seconds>}
"""

import os
import re
import json
import threading
import socket
import time
from datetime import datetime

try:
    from urllib import quote, unquote, urlencode
except ImportError:
    from urllib.parse import quote, unquote, urlencode

try:
    from urllib2 import urlopen as _urlopen
except ImportError:
    try:
        from urllib.request import urlopen as _urlopen
    except ImportError:
        _urlopen = None

# v1.0.15: unverified SSL context for the GitHub fallback fetch
# below — receiver clocks are often wrong, which breaks cert
# verification (same reason plugin.py uses verify=False).
try:
    import ssl
    _SSL_NO_VERIFY = ssl._create_unverified_context()
except Exception:
    _SSL_NO_VERIFY = None

try:
    import http.client as _http_client
except ImportError:
    import httplib as _http_client

PORT = 8776

# v1.0.14: all data files live in the shared storage dir
# (favorites.get_storage_dir) — the same directory the plugin
# and the favourites use, so the web player always reads what
# the plugin wrote. No more hardcoded /media/hdd.
try:
    from . import favorites as _o4t_favorites
except Exception:
    try:
        import favorites as _o4t_favorites
    except Exception:
        _o4t_favorites = None


def _storage_file(filename):
    try:
        if _o4t_favorites is not None:
            return _o4t_favorites.storage_path(filename)
    except Exception:
        pass
    try:
        _d = os.path.dirname(os.path.abspath(__file__))
    except Exception:
        _d = "/usr/lib/enigma2/python/Plugins/Extensions/Online4TechFeeds"
    return os.path.join(_d, filename)


def _services_path():
    """Scanned-services JSON in the storage dir (v1.0.14)."""
    return _storage_file("Online4TechFeeds_services.json")


def _feeds_path():
    """Downloaded feeds.txt copy in the storage dir (v1.0.14)."""
    return _storage_file("Online4TechFeeds_feeds.txt")
# v1.0.20: feeds are back on GitHub raw (off Cloudflare); the Worker
# stays live as a fallback for older installs.
FEEDS_URL = "https://o4t-feeds-api.o4t-feeds-mirror.workers.dev/"
WATCH_PATH = "/tmp/Online4TechFeeds_web_watch.json"
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
MPEGTS_PATH = os.path.join(WEB_DIR, "mpegts.min.js")

_running = False
_server_socket = None

def log_debug(msg):
    try:
        with open("/tmp/Online4TechFeeds_Web.log", "a") as f:
            f.write("[WebServer] %s\n" % msg)
    except:
        pass

def get_receiver_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except:
        return "127.0.0.1"

# ============================================================
# Feeds list (shared format with plugin.py)
# ============================================================
# Feed line: 10 "=" separated fields (v1.0.13; 9-field lines from
# older files still parse — the 10th field is then ""):
#   [0] "position freq pol sr"  [1] CW key  [2] title  [3] sat
#   [4] format (4:2:0 / 4:2:2)  [5] feed_id  ...  [8] datetime
#   [9] snapshot image URL (live-feed.net) or ""

def parse_feed_line(line, idx=0):
    try:
        parts = [p.strip() for p in line.split("=", 9)]
        while len(parts) < 9:
            parts.append("")
        freq_parts = parts[0].split()
        pos = freq_parts[0] if len(freq_parts) > 0 else ""
        freq = freq_parts[1] if len(freq_parts) > 1 else ""
        pol = freq_parts[2] if len(freq_parts) > 2 else ""
        sr = freq_parts[3] if len(freq_parts) > 3 else ""
        feed_id = parts[5].strip() if len(parts) > 5 else ""
        if not feed_id:
            feed_id = parts[4].strip() if len(parts) > 4 else ""
        if "4:2" in feed_id or "HD" in feed_id or "1920" in feed_id:
            feed_id = ""
        tfield = parts[4] if len(parts) > 4 else ""
        if "4:2:2" in tfield or "4.2.2" in tfield:
            fmt = "4:2:2"
        elif tfield:
            fmt = "4:2:0"
        elif "4:2:2" in line or "4.2.2" in line:
            fmt = "4:2:2"
        else:
            fmt = "4:2:0"
        return {
            "idx": idx,
            "position": pos,
            "freq": freq,
            "pol": pol,
            "sr": sr,
            "cw": parts[1] if len(parts) > 1 else "",
            "title": parts[2] if len(parts) > 2 else "",
            "sat": parts[3] if len(parts) > 3 else "",
            "format": fmt,
            "feed_id": feed_id,
            "datetime": parts[8] if len(parts) > 8 else "",
            # v1.0.13: 10th field = snapshot URL ("" if none).
            "image": parts[9].strip() if len(parts) > 9 else "",
        }
    except Exception:
        return None

FEED_MAX_AGE_HOURS = 12


def _parse_feed_dt(dt_str):
    s = (dt_str or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt)
        except Exception:
            continue
    return None


def filter_expired_feed_lines(lines, max_age_hours=FEED_MAX_AGE_HOURS, now=None):
    """Drop feeds older than 12h unless repeated within that window."""
    if not lines:
        return []
    max_age_sec = float(max_age_hours) * 3600.0
    parsed = []
    valid_dts = []
    for line in lines:
        parts = [p.strip() for p in str(line).split("=")]
        dt = _parse_feed_dt(parts[8] if len(parts) > 8 else "")
        if dt is not None:
            valid_dts.append(dt)
        fp = parts[0].split() if parts else []
        pos = fp[0] if len(fp) > 0 else ""
        freq = fp[1] if len(fp) > 1 else ""
        pol = fp[2].upper() if len(fp) > 2 else ""
        sr = fp[3] if len(fp) > 3 else ""
        cw = re.sub(r'[^0-9A-Fa-f]', '', parts[1] if len(parts) > 1 else "").upper()
        fid = parts[5].strip() if len(parts) > 5 else ""
        if not fid:
            fid = parts[4].strip() if len(parts) > 4 else ""
        if "4:2" in fid or "HD" in fid or "1920" in fid:
            fid = ""
        if not fid:
            fid = parts[2].strip() if len(parts) > 2 else ""
        id_key = "%s|%s|%s|%s|%s" % (pos, freq, pol, sr, fid)
        tp_cw_key = ("%s|%s|%s|%s|%s" % (pos, freq, pol, sr, cw)) if cw else ""
        parsed.append((line, dt, id_key, tp_cw_key))
    if not valid_dts:
        return list(lines)
    newest_dt = max(valid_dts)
    sys_now = now if now is not None else datetime.now()
    if abs((sys_now - newest_dt).total_seconds()) <= 86400.0:
        ref_now = sys_now if sys_now > newest_dt else newest_dt
    else:
        ref_now = newest_dt
    latest_by_id = {}
    latest_by_tpcw = {}
    for _line, dt, id_key, tp_cw_key in parsed:
        if dt is None:
            continue
        if id_key and (id_key not in latest_by_id or dt > latest_by_id[id_key]):
            latest_by_id[id_key] = dt
        if tp_cw_key and (tp_cw_key not in latest_by_tpcw or dt > latest_by_tpcw[tp_cw_key]):
            latest_by_tpcw[tp_cw_key] = dt
    kept = []
    for line, dt, id_key, tp_cw_key in parsed:
        if dt is None:
            kept.append(line)
            continue
        best_dt = dt
        c1 = latest_by_id.get(id_key)
        if c1 is not None and c1 > best_dt:
            best_dt = c1
        c2 = latest_by_tpcw.get(tp_cw_key) if tp_cw_key else None
        if c2 is not None and c2 > best_dt:
            best_dt = c2
        if (ref_now - best_dt).total_seconds() <= max_age_sec:
            kept.append(line)
    return kept


def load_feeds():
    """Read the feeds list: local file written by plugin.py first,
    fall back to fetching FEEDS_URL directly."""
    lines = []
    try:
        feeds_path = _feeds_path()
        if os.path.exists(feeds_path):
            with open(feeds_path, "r") as f:
                lines = [l.strip() for l in f.read().splitlines() if l.strip()]
    except Exception as e:
        log_debug("feeds file read error: %s" % str(e))
    if not lines and _urlopen is not None:
        try:
            try:
                resp = _urlopen(FEEDS_URL, timeout=15, context=_SSL_NO_VERIFY)
            except TypeError:
                # Old urllib without context support — plain fetch.
                resp = _urlopen(FEEDS_URL, timeout=15)
            text = resp.read().decode("utf-8", "ignore")
            lines = [l.strip() for l in text.splitlines() if l.strip()]
        except Exception as e:
            log_debug("feeds fetch error: %s" % str(e))
    lines = filter_expired_feed_lines(lines, max_age_hours=FEED_MAX_AGE_HOURS)
    feeds = []
    for i, line in enumerate(lines):
        feed = parse_feed_line(line, i)
        if feed:
            feeds.append(feed)
    return feeds

def load_services():
    try:
        if os.path.exists(_services_path()):
            with open(_services_path(), "r") as f:
                services = json.load(f)
            if isinstance(services, dict):
                # v1.0.14: log what the web player actually read,
                # so an empty player can be told apart (no file /
                # 0 entries / N entries) from the next log.
                log_debug("web player: read %d services from %s" % (
                    len(services), _services_path()))
                return services
    except Exception as e:
        log_debug("services read error: %s" % str(e))
    return {}

def _legacy_feed_key_for(feed):
    """Legacy services.json key (feed_id or title only)."""
    key = (feed.get("feed_id", "") or "").strip()
    if not key:
        key = (feed.get("title", "") or feed.get("name", "") or "").strip()
    key = key.replace(" ", "_").replace("/", "_")
    key = re.sub(r'[^\w\-]', '_', key)
    return key[:80]


def feed_key_for(feed):
    """Unique services.json key: position_freq_pol_sr + feed_id/title,
    max 80 chars, so two feeds with the same feed_id on different
    transponders do not overwrite each other."""
    pos = str(feed.get("position", "") or "").strip()
    freq = str(feed.get("freq", "") or "").strip()
    pol = str(feed.get("pol", "") or "").strip().upper()
    sr = str(feed.get("sr", "") or "").strip()
    tp = "_".join(x for x in (pos, freq, pol, sr) if x)
    base = (feed.get("feed_id", "") or "").strip()
    if not base:
        base = (feed.get("title", "") or feed.get("name", "") or "").strip()
    key = ("%s_%s" % (tp, base)) if (tp and base) else (base or tp)
    key = key.replace(" ", "_").replace("/", "_")
    key = re.sub(r'[^\w\-]', '_', key)
    return key[:80]


def find_service_for_feed(feed, services):
    """Return (service_key, service_dict) for a feed, or (None, None).
    Matches by unique transponder+id key first, then legacy key, then
    by feed_id+freq."""
    key = feed_key_for(feed)
    if key and key in services:
        return key, services[key]
    legacy = _legacy_feed_key_for(feed)
    if legacy and legacy in services:
        v = services[legacy]
        if isinstance(v, dict):
            f_freq = str(feed.get("freq", "") or "").strip()
            v_freq = str(v.get("freq", "") or "").strip()
            if not f_freq or not v_freq or f_freq == v_freq:
                return legacy, v
    fid = (feed.get("feed_id", "") or "").strip()
    f_freq = str(feed.get("freq", "") or "").strip()
    if fid:
        for k, v in services.items():
            if isinstance(v, dict) and (v.get("feed_id", "") or "").strip() == fid:
                v_freq = str(v.get("freq", "") or "").strip()
                if not f_freq or not v_freq or f_freq == v_freq:
                    return k, v
    return None, None

def stream_url_for_ref(ref):
    return "http://%s:8001/%s" % (get_receiver_ip(), quote(str(ref), safe=''))

# ============================================================
# Shared Glassmorphic Web UI Theme
# ============================================================
def _common_web_css():
    return """
:root {
  --bg: #070b14;
  --surface: rgba(255, 255, 255, 0.04);
  --surface-hover: rgba(255, 255, 255, 0.065);
  --border: rgba(255, 255, 255, 0.10);
  --border-hi: rgba(255, 255, 255, 0.18);
  --text: #f8fafc;
  --muted: #94a3b8;
  --dim: #64748b;
  --sky: #38bdf8;
  --emerald: #34d399;
  --amber: #fbbf24;
  --rose: #f87171;
  --violet: #a78bfa;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  min-height: 100vh;
  background:
    radial-gradient(850px 500px at 15% 5%, rgba(56, 189, 248, 0.12), transparent 70%),
    radial-gradient(750px 500px at 85% 15%, rgba(16, 185, 129, 0.08), transparent 70%),
    radial-gradient(800px 600px at 50% 95%, rgba(99, 102, 241, 0.08), transparent 70%),
    linear-gradient(160deg, #070b14 0%, #0b1222 55%, #080e1b 100%);
  color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Outfit', Tahoma, Arial, sans-serif;
  padding: 20px 16px 48px;
  line-height: 1.5;
}
.container { max-width: 920px; margin: 0 auto; }

/* Glass Card */
.glass {
  background: linear-gradient(165deg, rgba(255,255,255,0.055) 0%, rgba(255,255,255,0.02) 100%);
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
  border: 1px solid var(--border);
  border-radius: 20px;
  box-shadow: inset 0 1px 0 rgba(255,255,255,0.12), 0 16px 36px rgba(0,0,0,0.40);
}

/* Header */
.topbar {
  padding: 20px 22px;
  margin-bottom: 18px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.topbar-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.brand-wrap { display: flex; flex-direction: column; gap: 3px; }
.brand-title {
  font-size: 22px;
  font-weight: 800;
  letter-spacing: -0.3px;
  color: var(--text);
  display: flex;
  align-items: center;
  gap: 10px;
}
.brand-dot {
  width: 10px; height: 10px; border-radius: 50%;
  background: var(--sky);
  box-shadow: 0 0 12px rgba(56, 189, 248, 0.9);
  display: inline-block;
}
.brand-sub { font-size: 13px; color: var(--muted); }
.brand-sub a { color: var(--sky); text-decoration: none; font-weight: 600; }
.brand-sub a:hover { text-decoration: underline; }

.nav-pills { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.url-chip {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
  color: #bae6fd;
  background: rgba(14, 165, 233, 0.10);
  border: 1px solid rgba(56, 189, 248, 0.28);
  padding: 7px 12px;
  border-radius: 999px;
  cursor: pointer;
  direction: ltr;
  transition: all 0.2s ease;
}
.url-chip:hover { background: rgba(14, 165, 233, 0.20); border-color: rgba(56, 189, 248, 0.5); }

.hint-bar {
  font-size: 13px;
  color: var(--muted);
  padding-top: 10px;
  border-top: 1px solid rgba(255, 255, 255, 0.07);
}
.hint-bar b { color: var(--amber); font-weight: 600; }

/* Glassmorphic Buttons */
.btn-group { display: flex; gap: 9px; flex-wrap: wrap; }
.btn {
  position: relative;
  overflow: hidden;
  flex: 1 1 120px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  padding: 10px 14px;
  border-radius: 13px;
  font-size: 13px;
  font-weight: 600;
  color: #f8fafc;
  text-decoration: none;
  cursor: pointer;
  backdrop-filter: blur(14px);
  -webkit-backdrop-filter: blur(14px);
  background: linear-gradient(165deg, rgba(255,255,255,0.10) 0%, rgba(255,255,255,0.03) 100%);
  border: 1px solid rgba(255,255,255,0.16);
  box-shadow:
    inset 0 1px 0 rgba(255,255,255,0.26),
    inset 0 -1px 0 rgba(0,0,0,0.25),
    0 6px 18px rgba(0,0,0,0.28);
  transition: transform 0.16s ease, box-shadow 0.2s ease, border-color 0.2s ease, background 0.2s ease;
}
.btn::before {
  content: "";
  position: absolute;
  left: 1px; right: 1px; top: 1px; height: 46%;
  border-radius: 12px 12px 45% 45%;
  background: linear-gradient(180deg, rgba(255,255,255,0.16) 0%, rgba(255,255,255,0.0) 100%);
  pointer-events: none;
}
.btn:hover {
  transform: translateY(-1px);
  box-shadow: inset 0 1px 0 rgba(255,255,255,0.34), 0 10px 24px rgba(0,0,0,0.38);
}
.btn:active { transform: translateY(0); }

.btn-sm { flex: 0 0 auto; padding: 7px 14px; font-size: 12.5px; border-radius: 11px; }
.btn-active { border-color: rgba(56, 189, 248, 0.55); background: linear-gradient(165deg, rgba(56, 189, 248, 0.25) 0%, rgba(14, 165, 233, 0.10) 100%); }

.btn-sky {
  background: linear-gradient(160deg, rgba(14, 165, 233, 0.28) 0%, rgba(3, 105, 161, 0.14) 100%);
  border-color: rgba(56, 189, 248, 0.42);
}
.btn-sky:hover { background: linear-gradient(160deg, rgba(14, 165, 233, 0.40) 0%, rgba(3, 105, 161, 0.22) 100%); border-color: rgba(125, 211, 252, 0.65); }

.btn-emerald {
  background: linear-gradient(160deg, rgba(16, 185, 129, 0.28) 0%, rgba(4, 120, 87, 0.14) 100%);
  border-color: rgba(52, 211, 153, 0.42);
}
.btn-emerald:hover { background: linear-gradient(160deg, rgba(16, 185, 129, 0.40) 0%, rgba(4, 120, 87, 0.22) 100%); border-color: rgba(110, 231, 183, 0.65); }

.btn-amber {
  background: linear-gradient(160deg, rgba(245, 158, 11, 0.28) 0%, rgba(180, 83, 9, 0.14) 100%);
  border-color: rgba(251, 191, 36, 0.42);
}
.btn-amber:hover { background: linear-gradient(160deg, rgba(245, 158, 11, 0.40) 0%, rgba(180, 83, 9, 0.22) 100%); border-color: rgba(252, 211, 77, 0.65); }

.btn-rose {
  background: linear-gradient(160deg, rgba(239, 68, 68, 0.26) 0%, rgba(153, 27, 27, 0.14) 100%);
  border-color: rgba(248, 113, 113, 0.42);
}
.btn-rose:hover { background: linear-gradient(160deg, rgba(239, 68, 68, 0.38) 0%, rgba(153, 27, 27, 0.22) 100%); border-color: rgba(252, 165, 165, 0.65); }

.btn-violet {
  background: linear-gradient(160deg, rgba(139, 92, 246, 0.26) 0%, rgba(91, 33, 182, 0.14) 100%);
  border-color: rgba(167, 139, 250, 0.42);
}
.btn-violet:hover { background: linear-gradient(160deg, rgba(139, 92, 246, 0.38) 0%, rgba(91, 33, 182, 0.22) 100%); border-color: rgba(196, 181, 253, 0.65); }

.btn-slate {
  background: linear-gradient(160deg, rgba(148, 163, 184, 0.16) 0%, rgba(51, 65, 85, 0.14) 100%);
  border-color: rgba(148, 163, 184, 0.28);
}

/* Filter / Toolbar */
.toolbar {
  display: flex;
  gap: 10px;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  margin-bottom: 16px;
}
.search-input {
  flex: 1 1 220px;
  background: rgba(255,255,255,0.04);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 9px 14px;
  color: var(--text);
  font-size: 13.5px;
  outline: none;
  backdrop-filter: blur(12px);
}
.search-input::placeholder { color: var(--dim); }
.search-input:focus { border-color: rgba(56, 189, 248, 0.55); background: rgba(255,255,255,0.06); }
.filter-pills { display: flex; gap: 6px; flex-wrap: wrap; }

/* Feed Cards */
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(380px, 1fr)); gap: 14px; }
@media (max-width: 520px) { .grid { grid-template-columns: 1fr; } }
.card {
  padding: 18px;
  transition: border-color 0.2s ease, transform 0.18s ease;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.card:hover { border-color: var(--border-hi); }
.snap { width: 100%; height: 170px; object-fit: cover; border-radius: 12px; border: 1px solid rgba(255,255,255,0.08); display: block; }
.card-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }
.title { font-size: 16px; font-weight: 700; color: var(--text); word-break: break-word; }
.card .btn-group { margin-top: auto; }
.feed-status:empty { display: none; }
.chk-badge {
  display: inline-flex; align-items: center; justify-content: center;
  width: 20px; height: 20px; border-radius: 50%;
  background: rgba(52, 211, 153, 0.20); border: 1px solid rgba(52, 211, 153, 0.55);
  color: var(--emerald); font-size: 12px; font-weight: 800;
  margin-inline-end: 6px; vertical-align: middle;
}
.badge {
  flex: 0 0 auto;
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 700;
  letter-spacing: 0.3px;
}
.fmt420 { background: rgba(52, 211, 153, 0.15); color: #6ee7b7; border: 1px solid rgba(52, 211, 153, 0.35); }
.fmt422 { background: rgba(245, 158, 11, 0.16); color: #fcd34d; border: 1px solid rgba(245, 158, 11, 0.38); }
.meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  direction: ltr;
}
.chip {
  font-size: 12px;
  color: var(--muted);
  background: rgba(255,255,255,0.04);
  border: 1px solid rgba(255,255,255,0.07);
  padding: 4px 9px;
  border-radius: 8px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.chip-sat { color: #7dd3fc; border-color: rgba(56, 189, 248, 0.22); }
.feed-status { color: var(--amber); font-size: 12.5px; min-height: 18px; }
.no-feeds { text-align: center; color: var(--muted); padding: 42px 20px; font-size: 15px; }

/* Player Box */
#player-box { display: none; padding: 18px; margin-bottom: 18px; }
#player-box h3 { margin-bottom: 10px; color: var(--text); font-size: 16px; }
#video { width: 100%; max-height: 480px; background: #03060d; border-radius: 14px; border: 1px solid rgba(255,255,255,0.10); }
#status-line { color: var(--amber); font-size: 13.5px; margin: 10px 0; min-height: 20px; }
#msg422 {
  display: none;
  background: rgba(245, 158, 11, 0.10);
  border: 1px solid rgba(251, 191, 36, 0.35);
  border-radius: 14px;
  padding: 14px;
  font-size: 13.5px;
  line-height: 1.8;
  margin: 10px 0;
}
#msg422 b { color: var(--amber); }

/* Toast */
#toast {
  position: fixed; bottom: 24px; left: 50%; transform: translateX(-50%) translateY(16px);
  background: rgba(15, 23, 42, 0.90);
  backdrop-filter: blur(14px);
  border: 1px solid rgba(56, 189, 248, 0.45);
  color: #f8fafc;
  padding: 10px 18px;
  border-radius: 999px;
  font-size: 13px;
  font-weight: 600;
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.2s ease, transform 0.2s ease;
  z-index: 999;
}
#toast.show { opacity: 1; transform: translateX(-50%) translateY(0); }
"""


def _toast_js():
    return """
function showToast(msg) {
  var t = document.getElementById("toast");
  if (!t) return;
  t.textContent = msg;
  t.classList.add("show");
  setTimeout(function() { t.classList.remove("show"); }, 2200);
}
function copyTextValue(val, label) {
  if (!val) return;
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(val).then(function() {
      showToast(label || "Copied!");
    }).catch(function() { _fallbackCopy(val, label); });
  } else {
    _fallbackCopy(val, label);
  }
}
function _fallbackCopy(val, label) {
  var inp = document.createElement("input");
  inp.value = val;
  document.body.appendChild(inp);
  inp.select();
  try { document.execCommand("copy"); showToast(label || "Copied!"); } catch(e) {}
  document.body.removeChild(inp);
}
"""


# ============================================================
# Services & M3U Exporter page (/)
# ============================================================
def generate_html():
    ip = get_receiver_ip()
    try:
        if os.path.exists(_services_path()):
            with open(_services_path(), "r") as f:
                services = json.load(f)
        else:
            services = {}
    except Exception:
        services = {}

    cards_html = ""
    if not services:
        cards_html = "<div class='glass no-feeds'>No scanned feeds yet. Scan a feed on your receiver first.</div>"
    else:
        items_html = []
        for key, data in services.items():
            ref = data.get("service_ref", "")
            if not ref:
                continue
            name = data.get("display_name", "").strip() or data.get("feed_id", "").strip() or data.get("name", key)
            sat = data.get("sat", "")
            freq = data.get("freq", "")
            pol = data.get("pol", "")
            sr = data.get("sr", "")
            img = data.get("image", "")
            img_html = ("<img class='snap' loading='lazy' src='%s' alt=''>" % _html_escape(img)) if img else ""
            m3u_url = "/m3u?id=%s" % quote(key)
            hls_url = "/hls?id=%s" % quote(key)
            raw_stream = "http://%s:8001/%s" % (ip, quote(str(ref), safe=''))
            vlc_url = "vlc://http://%s:8001/%s" % (ip, quote(str(ref), safe=''))
            vlc_ios = "vlc-x-callback://x-callback-url/stream?url=http://%s:8001/%s" % (ip, quote(str(ref), safe=''))

            items_html.append("""
            <div class="glass card">
                %s
                <div class="card-head">
                    <div class="title">%s</div>
                    <span class="badge fmt420">LIVE</span>
                </div>
                <div class="meta">
                    <span class="chip chip-sat">%s</span>
                    <span class="chip">%s %s %s</span>
                </div>
                <div class="btn-group">
                    <a href="%s" class="btn btn-sky" download="%s.m3u">Download M3U</a>
                    <button onclick="copyLink('%s')" class="btn btn-rose">Copy Stream</button>
                    <a href="%s" class="btn btn-amber">VLC iOS</a>
                    <a href="%s" class="btn btn-slate" target="_blank">Apple TV</a>
                    <a href="%s" class="btn btn-emerald">VLC Universal</a>
                </div>
            </div>
            """ % (
                img_html,
                _html_escape(name),
                _html_escape(sat or "SAT"),
                _html_escape(freq), _html_escape(pol), _html_escape(sr),
                _html_escape(m3u_url), _html_escape(quote(name)),
                _html_escape(raw_stream),
                _html_escape(vlc_ios),
                _html_escape(hls_url),
                _html_escape(vlc_url),
            ))
        if items_html:
            cards_html = "<div class='grid'>" + "".join(items_html) + "</div>"
        else:
            cards_html = "<div class='glass no-feeds'>No scanned feeds yet. Scan a feed on your receiver first.</div>"

    tpl = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Online4Tech Feeds — Panel</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>__CSS__</style>
</head>
<body>
<div class="container">
  <div class="glass topbar">
    <div class="topbar-row">
      <div class="brand-wrap">
        <div class="brand-title"><span class="brand-dot"></span> Online4Tech Feeds</div>
        <div class="brand-sub">Developed by أحمد رميح &middot; <a href="https://t.me/Online4tech" target="_blank">@Online4tech</a></div>
      </div>
      <div class="nav-pills">
        <a href="/player" class="btn btn-sm btn-sky">Web Player</a>
        <a href="/" class="btn btn-sm btn-active">M3U &amp; Streams</a>
        <button class="url-chip" onclick="copyTextValue('http://__IP__:8776', 'Panel URL copied')">http://__IP__:8776</button>
      </div>
    </div>
    <div class="hint-bar">Scanned receiver feeds ready for M3U export, VLC playback, or direct TS streaming.</div>
  </div>
  __CARDS__
</div>
<div id="toast"></div>
<script>
__TOAST_JS__
function copyLink(url) { copyTextValue(url, "Stream link copied to clipboard"); }
</script>
</body>
</html>"""
    return (tpl.replace("__CSS__", _common_web_css())
               .replace("__TOAST_JS__", _toast_js())
               .replace("__IP__", ip)
               .replace("__CARDS__", cards_html))

def generate_m3u(feed_id):
    ip = get_receiver_ip()
    try:
        with open(_services_path(), "r") as f:
            services = json.load(f)
        if feed_id in services:
            data = services[feed_id]
            ref = data.get("service_ref", "")
            name = data.get("display_name", "").strip() or data.get("feed_id", "").strip() or data.get("name", feed_id)
            stream = "http://%s:8001/%s" % (ip, quote(str(ref), safe=''))
            return "#EXTM3U\n#EXTINF:-1 group-title=\"Online4TechFeeds\",%s\n#EXTVLCOPT:http-reconnect=true\n#EXTVLCOPT:network-caching=1000\n%s\n" % (name, stream)
    except:
        pass
    return "#EXTM3U\n"

def generate_hls(feed_id):
    ip = get_receiver_ip()
    try:
        with open(_services_path(), "r") as f:
            services = json.load(f)
        if feed_id in services:
            data = services[feed_id]
            ref = data.get("service_ref", "")
            stream = "http://%s:8001/%s" % (ip, quote(str(ref), safe=''))
            return "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-STREAM-INF:BANDWIDTH=1000000\n%s\n" % stream
    except:
        pass
    return "#EXTM3U\n"

# ============================================================
# Web player page (/player)
# ============================================================
def _html_escape(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
               .replace(">", "&gt;").replace('"', "&quot;")
               .replace("'", "&#39;"))

def generate_player_html():
    ip = get_receiver_ip()
    feeds = load_feeds()
    services = load_services()
    rows = ""
    if not feeds:
        rows = ("<div class='glass no-feeds'>لا توجد فيدات حالياً — افتح إضافة "
                "Online4Tech Feeds على الريسيفر وحدّث القائمة أولاً.</div>")
    else:
        cards = []
        for feed in feeds:
            fmt = feed["format"]
            fmt_class = "fmt422" if fmt == "4:2:2" else "fmt420"
            title = _html_escape(feed["title"] or feed["feed_id"] or "Feed")
            _sk_found, _sv_found = find_service_for_feed(feed, services)
            is_scanned = bool(_sv_found and _sv_found.get("service_ref"))
            chk_badge = "<span class='chk-badge' title='تم البحث ونزل في قائمة القنوات'>✓</span>" if is_scanned else ""
            sat = _html_escape(feed["sat"])
            freq_line = _html_escape("%s %s %s" % (feed["freq"], feed["pol"], feed["sr"]))
            fid = _html_escape(feed["feed_id"])
            dt = _html_escape(feed["datetime"])
            img = feed.get("image", "")
            img_html = ("<img class='snap' loading='lazy' src='%s' alt=''>"
                        % _html_escape(img)) if img else ""
            search_blob = _html_escape(("%s %s %s %s" % (title, sat, freq_line, fid)).lower())
            fid_chip = ("<span class='chip'>%s</span>" % fid) if fid else ""
            dt_chip = ("<span class='chip'>%s</span>" % dt) if dt else ""
            cards.append(
                "<div class='glass card feed-card' id='feed-%d' data-fmt='%s' data-scanned='%s' data-search='%s'>%s"
                "<div class='card-head'>"
                "<div class='title' dir='auto'>%s%s</div>"
                "<span class='badge %s'>%s</span>"
                "</div>"
                "<div class='meta'>"
                "<span class='chip chip-sat'>%s</span>"
                "<span class='chip'>%s</span>"
                "%s%s"
                "</div>"
                "<div class='btn-group'>"
                "<button class='btn btn-sky' onclick='watchFeed(%d)'>▶ مشاهدة الآن</button>"
                "</div>"
                "<div class='feed-status' id='st-%d'></div>"
                "</div>"
                % (
                    feed["idx"], fmt, "1" if is_scanned else "0", search_blob, img_html,
                    chk_badge, title, fmt_class, fmt,
                    sat, freq_line, fid_chip, dt_chip,
                    feed["idx"], feed["idx"],
                )
            )
        rows = "<div class='grid' id='feeds-grid'>" + "".join(cards) + "</div>"

    tpl = """<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<title>Online4Tech Feeds — مشغل الويب</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>__CSS__</style>
</head>
<body>
<div class="container">
  <div class="glass topbar">
    <div class="topbar-row">
      <div class="brand-wrap">
        <div class="brand-title"><span class="brand-dot"></span> Online4Tech Feeds — مشغل الويب</div>
        <div class="brand-sub">تطوير أحمد رميح &middot; <a href="https://t.me/Online4tech" target="_blank">@Online4tech</a></div>
      </div>
      <div class="nav-pills">
        <a href="/player" class="btn btn-sm btn-active">المشغل المباشر</a>
        <a href="/" class="btn btn-sm btn-slate">روابط M3U</a>
        <button class="url-chip" onclick="copyTextValue('http://__IP__:8776/player', 'تم نسخ رابط المشغل')">http://__IP__:8776/player</button>
      </div>
    </div>
    <div class="hint-bar">افتح هذه الصفحة على نفس شبكة الريسيفر واضغط <b>مشاهدة الآن</b> &middot; فيدات <b>4:2:2</b> تعمل عبر VLC مباشرة.</div>
  </div>

  <div class="glass" id="player-box">
    <h3 id="player-title"></h3>
    <video id="video" controls autoplay playsinline></video>
    <div id="status-line"></div>
    <div id="msg422">
      <b>هذا الفيد 4:2:2</b> — المتصفح لا يدعم فك تشفير 4:2:2 مباشرة؛ افتحه في تطبيق <b>VLC</b>:
      <div class="btn-group" style="margin-top:10px;">
        <a id="vlc-btn" class="btn btn-amber" href="#">▶ افتح في VLC</a>
        <button class="btn btn-sky" onclick="copyStreamLink()">نسخ رابط البث</button>
      </div>
    </div>
    <div class="btn-group" style="margin-top:10px;">
      <button class="btn btn-rose" onclick="stopPlayer()">إيقاف البث</button>
    </div>
  </div>

  <div class="toolbar">
    <input type="search" id="search-box" class="search-input" placeholder="ابحث بالقمر، التردد، أو اسم الفيد…" oninput="applyFeedFilter()">
    <div class="filter-pills">
      <button class="btn btn-sm btn-active" data-filter="all" onclick="setFilter('all', this)">الكل</button>
      <button class="btn btn-sm btn-slate" data-filter="4:2:0" onclick="setFilter('4:2:0', this)">4:2:0</button>
      <button class="btn btn-sm btn-slate" data-filter="4:2:2" onclick="setFilter('4:2:2', this)">4:2:2</button>
      <button class="btn btn-sm btn-slate" data-filter="scanned" onclick="setFilter('scanned', this)">ممسوح ✓</button>
    </div>
  </div>

  __FEEDS_HTML__
</div>
<div id="toast"></div>
<script src="/mpegts.js"></script>
<script>
__TOAST_JS__
var player = null;
var pollTimer = null;
var pollCount = 0;
var currentIdx = -1;
var currentStreamUrl = "";
var currentProxyUrl = "";
var currentTitle = "";
var activeFilter = "all";

function setFilter(mode, btn) {
  activeFilter = mode;
  var btns = document.querySelectorAll(".filter-pills .btn");
  for (var i = 0; i < btns.length; i++) {
    btns[i].classList.remove("btn-active");
    btns[i].classList.add("btn-slate");
  }
  if (btn) {
    btn.classList.remove("btn-slate");
    btn.classList.add("btn-active");
  }
  applyFeedFilter();
}

function applyFeedFilter() {
  var q = (document.getElementById("search-box").value || "").toLowerCase().trim();
  var cards = document.querySelectorAll(".feed-card");
  for (var i = 0; i < cards.length; i++) {
    var c = cards[i];
    var fmt = c.getAttribute("data-fmt");
    var sc = c.getAttribute("data-scanned");
    var blob = c.getAttribute("data-search") || "";
    var okFilter = (activeFilter === "all") ||
                   (activeFilter === "scanned" && sc === "1") ||
                   (activeFilter === fmt);
    var okSearch = !q || blob.indexOf(q) !== -1;
    c.style.display = (okFilter && okSearch) ? "flex" : "none";
  }
}

function setStatus(t) { document.getElementById("status-line").textContent = t; }
function setFeedStatus(idx, t) {
  var el = document.getElementById("st-" + idx);
  if (el) el.textContent = t;
}

function stopPlayer() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  if (player) { try { player.unload(); player.detachMediaElement(); player.destroy(); } catch(e){} player = null; }
  var v = document.getElementById("video");
  try { v.pause(); v.removeAttribute("src"); v.load(); } catch(e){}
  document.getElementById("player-box").style.display = "none";
  document.getElementById("msg422").style.display = "none";
  setStatus("");
}

function copyStreamLink() {
  if (!currentStreamUrl) return;
  copyTextValue(currentStreamUrl, "تم نسخ رابط البث");
}

function show422(title, streamUrl) {
  currentStreamUrl = streamUrl;
  document.getElementById("player-title").textContent = title;
  document.getElementById("player-box").style.display = "block";
  document.getElementById("video").style.display = "none";
  document.getElementById("msg422").style.display = "block";
  document.getElementById("vlc-btn").href = "vlc://" + streamUrl;
  setStatus("جاهز — افتح في VLC");
  document.getElementById("player-box").scrollIntoView({ behavior: "smooth" });
}

function startMpegts(title, streamUrl, proxyUrl) {
  currentStreamUrl = streamUrl;
  currentProxyUrl = proxyUrl;
  document.getElementById("player-title").textContent = title;
  document.getElementById("player-box").style.display = "block";
  document.getElementById("video").style.display = "block";
  document.getElementById("msg422").style.display = "none";
  if (typeof mpegts === "undefined" || !mpegts.isSupported()) {
    setStatus("متصفحك لا يدعم التشغيل المباشر (MSE غير متوفر). افتح في VLC:");
    document.getElementById("msg422").style.display = "block";
    document.getElementById("vlc-btn").href = "vlc://" + streamUrl;
    document.getElementById("video").style.display = "none";
    return;
  }
  stopPlayerKeepBox();
  var video = document.getElementById("video");
  player = mpegts.createPlayer({ type: "mse", isLive: true, url: proxyUrl });
  player.attachMediaElement(video);
  player.on(mpegts.Events.ERROR, function(type, detail) {
    setStatus("خطأ في التشغيل (" + type + ") — جرّب VLC");
    document.getElementById("msg422").style.display = "block";
    document.getElementById("vlc-btn").href = "vlc://" + streamUrl;
  });
  player.on(mpegts.Events.METADATA_ARRIVED, function() { setStatus("يعمل الآن ▶"); });
  try { player.load(); player.play(); } catch(e) { setStatus("تعذر التشغيل — جرّب VLC"); }
  setStatus("جاري التحميل…");
  document.getElementById("player-box").scrollIntoView({ behavior: "smooth" });
}

function stopPlayerKeepBox() {
  if (player) { try { player.unload(); player.detachMediaElement(); player.destroy(); } catch(e){} player = null; }
}

function watchFeed(idx) {
  currentIdx = idx;
  pollCount = 0;
  if (pollTimer) clearInterval(pollTimer);
  var card = document.getElementById("feed-" + idx);
  var title = card ? card.querySelector(".title").textContent : ("Feed " + idx);
  currentTitle = title;
  setFeedStatus(idx, "جارٍ ضبط الريسيفر…");
  fetch("/watch?idx=" + idx).then(function(r){ return r.json(); }).then(function(d) {
    if (d.status === "error") { setFeedStatus(idx, "خطأ: " + (d.error || "؟")); return; }
    pollTimer = setInterval(function() { pollStatus(idx, title); }, 2000);
    pollStatus(idx, title);
  }).catch(function(e) { setFeedStatus(idx, "تعذر الاتصال بالريسيفر"); });
}

function pollStatus(idx, title) {
  pollCount++;
  if (pollCount > 90) {
    clearInterval(pollTimer); pollTimer = null;
    setFeedStatus(idx, "انتهت المهلة — تأكد أن الريسيفر يعمل وحاول مجدداً");
    return;
  }
  fetch("/status?idx=" + idx).then(function(r){ return r.json(); }).then(function(d) {
    if (d.status === "ready") {
      clearInterval(pollTimer); pollTimer = null;
      setFeedStatus(idx, "جاهز ▶");
      if (d.format === "4:2:2") {
        show422(title, d.stream_url);
      } else {
        startMpegts(title, d.stream_url, d.proxy_url);
      }
    } else if (d.status === "tuning") {
      setFeedStatus(idx, "جارٍ ضبط الريسيفر… (" + pollCount + ")");
    } else {
      setFeedStatus(idx, "بانتظار الريسيفر…");
    }
  }).catch(function(e) { setFeedStatus(idx, "تعذر الاتصال بالريسيفر"); });
}
</script>
</body></html>
"""
    return (tpl.replace("__CSS__", _common_web_css())
               .replace("__TOAST_JS__", _toast_js())
               .replace("__IP__", ip)
               .replace("__FEEDS_HTML__", rows))

# ============================================================
# JSON helpers
# ============================================================
def json_response(data):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    return body

def _send(conn, status, content_type, body, extra_headers=None):
    if isinstance(body, str):
        body = body.encode("utf-8")
    headers = ("HTTP/1.1 %s\r\nContent-Type: %s\r\n"
               "Content-Length: %d\r\nConnection: close\r\n"
               % (status, content_type, len(body)))
    if extra_headers:
        for k, v in extra_headers:
            headers += "%s: %s\r\n" % (k, v)
    headers += "\r\n"
    conn.sendall(headers.encode("utf-8") + body)

def _parse_query(request_line):
    """Return (path, {param: value}) for a GET request line."""
    try:
        parts = request_line.split(" ")
        if len(parts) < 2:
            return "/", {}
        raw = parts[1]
        if "?" in raw:
            path, qs = raw.split("?", 1)
        else:
            path, qs = raw, ""
        params = {}
        for pair in qs.split("&"):
            if not pair:
                continue
            if "=" in pair:
                k, v = pair.split("=", 1)
                params[unquote(k)] = unquote(v)
            else:
                params[unquote(pair)] = ""
        return path, params
    except Exception:
        return "/", {}

# ============================================================
# /proxy — same-origin relay of the OpenWebif :8001 TS stream
# ============================================================
_VALID_REF_RE = re.compile(r'^[0-9A-Fa-f]+(?::[0-9A-Fa-f]*)+$')


def _handle_proxy(conn, params):
    ref = params.get("ref", "").strip()
    if not ref or not _VALID_REF_RE.match(ref):
        _send(conn, "400 Bad Request", "text/plain; charset=utf-8",
              "invalid or missing ref")
        return
    try:
        conn.settimeout(None)
        upstream = _http_client.HTTPConnection("127.0.0.1", 8001, timeout=10)
        upstream.request("GET", "/" + quote(ref, safe=':'))
        resp = upstream.getresponse()
        if resp.status != 200:
            _send(conn, "502 Bad Gateway", "text/plain; charset=utf-8",
                  "upstream status %s" % resp.status)
            upstream.close()
            return
        headers = ("HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n"
                   "Cache-Control: no-cache\r\nConnection: close\r\n\r\n")
        conn.sendall(headers.encode("utf-8"))
        try:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                conn.sendall(chunk)
        except Exception:
            pass
        try:
            upstream.close()
        except Exception:
            pass
    except Exception as e:
        log_debug("proxy error: %s" % str(e))
        try:
            _send(conn, "502 Bad Gateway", "text/plain; charset=utf-8",
                  "proxy error: %s" % str(e))
        except Exception:
            pass

# ============================================================
# Request handler
# ============================================================
_CONN_SEM = threading.BoundedSemaphore(20)


def _handle(conn):
    try:
        conn.settimeout(15)
        request = conn.recv(4096).decode('utf-8', 'ignore')
        if not request:
            return
        request_line = request.split("\r\n")[0]
        path, params = _parse_query(request_line)

        if path == "/player":
            _send(conn, "200 OK", "text/html; charset=utf-8",
                  generate_player_html())

        elif path == "/api/feeds":
            feeds = load_feeds()
            _send(conn, "200 OK", "application/json; charset=utf-8",
                  json_response({"count": len(feeds), "feeds": feeds}))

        elif path == "/watch":
            try:
                idx = int(params.get("idx", "-1"))
            except ValueError:
                idx = -1
            feeds = load_feeds()
            if idx < 0 or idx >= len(feeds):
                _send(conn, "200 OK", "application/json; charset=utf-8",
                      json_response({"status": "error",
                                     "error": "invalid idx"}))
                return
            try:
                with open(WATCH_PATH, "w") as f:
                    json.dump({"idx": idx, "ts": int(time.time())}, f)
                log_debug("web watch request idx=%d" % idx)
                _send(conn, "200 OK", "application/json; charset=utf-8",
                      json_response({"status": "tuning", "idx": idx}))
            except Exception as e:
                _send(conn, "200 OK", "application/json; charset=utf-8",
                      json_response({"status": "error", "error": str(e)}))

        elif path == "/status":
            try:
                idx = int(params.get("idx", "-1"))
            except ValueError:
                idx = -1
            feeds = load_feeds()
            if idx < 0 or idx >= len(feeds):
                _send(conn, "200 OK", "application/json; charset=utf-8",
                      json_response({"status": "error",
                                     "error": "invalid idx"}))
                return
            feed = feeds[idx]
            services = load_services()
            _key, svc = find_service_for_feed(feed, services)
            if svc and svc.get("service_ref"):
                ref = svc["service_ref"]
                _send(conn, "200 OK", "application/json; charset=utf-8",
                      json_response({
                          "status": "ready",
                          "idx": idx,
                          "format": feed["format"],
                          "stream_url": stream_url_for_ref(ref),
                          "proxy_url": "/proxy?ref=" + quote(str(ref), safe=''),
                          "ref": ref,
                          "title": feed["title"],
                      }))
            else:
                _send(conn, "200 OK", "application/json; charset=utf-8",
                      json_response({"status": "tuning", "idx": idx}))

        elif path == "/mpegts.js":
            try:
                with open(MPEGTS_PATH, "rb") as f:
                    data = f.read()
                _send(conn, "200 OK", "application/javascript",
                      data, extra_headers=[("Cache-Control",
                                            "max-age=86400")])
            except Exception as e:
                _send(conn, "404 Not Found", "text/plain; charset=utf-8",
                      "mpegts.js not found: %s" % str(e))

        elif path == "/proxy":
            _handle_proxy(conn, params)

        elif path == "/hls":
            feed_id = params.get("id", "")
            content = generate_hls(feed_id)
            _send(conn, "200 OK", "application/vnd.apple.mpegurl",
                  content)

        elif path == "/m3u":
            feed_id = params.get("id", "")
            content = generate_m3u(feed_id)
            _send(conn, "200 OK", "audio/x-mpegurl", content,
                  extra_headers=[("Content-Disposition",
                                  'inline; filename="play.m3u"')])

        else:
            _send(conn, "200 OK", "text/html; charset=utf-8",
                  generate_html())
    except Exception as e:
        log_debug("Handle error: %s" % str(e))
    finally:
        try:
            conn.close()
        except Exception:
            pass
        try:
            _CONN_SEM.release()
        except Exception:
            pass

def _server_loop():
    global _running, _server_socket
    try:
        _server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        _server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        _server_socket.bind(('0.0.0.0', PORT))
        _server_socket.listen(10)
        log_debug("Socket server started on port %d" % PORT)
        
        while _running:
            try:
                conn, addr = _server_socket.accept()
                if not _CONN_SEM.acquire(False):
                    try:
                        conn.close()
                    except Exception:
                        pass
                    continue
                t = threading.Thread(target=_handle, args=(conn,))
                t.daemon = True
                t.start()
            except:
                pass
    except Exception as e:
        log_debug("Server loop error: %s" % str(e))

def start_server():
    global _running, _thread
    if _running:
        return
    _running = True
    _thread = threading.Thread(target=_server_loop)
    _thread.daemon = True
    _thread.start()
