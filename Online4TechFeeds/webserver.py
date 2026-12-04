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
# Existing services page (unchanged)
# ============================================================
def generate_html():
    ip = get_receiver_ip()
    try:
        if os.path.exists(_services_path()):
            with open(_services_path(), "r") as f:
                services = json.load(f)
        else:
            services = {}
    except:
        services = {}

    html = """<!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <title>Online4Tech Feeds Web Panel</title>
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <style>
            body { background-color: #0f172a; color: #fff; font-family: 'Outfit', -apple-system, Arial, sans-serif; margin: 0; padding: 20px; }
            .container { max-width: 850px; margin: 0 auto; }
            
            /* Header & Branding Section */
            .header-box { background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08); border-radius: 16px; padding: 25px; margin-bottom: 20px; text-align: center; }
            
            /* NEW GRADIENT TITLE */
            .header-box .brand { 
                font-size: 32px; 
                font-weight: 900; 
                letter-spacing: 1.5px;
                background: linear-gradient(90deg, #00e676, #0066ff, #ec4899); 
                -webkit-background-clip: text; 
                -webkit-text-fill-color: transparent; 
                text-shadow: 0 0 15px rgba(0, 230, 118, 0.2);
                margin-bottom: 8px; 
            }
            
            .header-box .dev { color: #8b5cf6; font-size: 14px; margin-bottom: 15px; }
            .header-box .url-box { background: #000; color: #fbbf24; padding: 10px 15px; border-radius: 8px; font-family: monospace; font-size: 15px; display: inline-block; border: 1px dashed #fbbf24; }
            .header-box .channel { color: #3b82f6; text-decoration: none; font-weight: bold; }
            .header-box .channel:hover { text-decoration: underline; }

            .card { background: rgba(255,255,255,0.05); backdrop-filter: blur(10px); border: 1px solid rgba(255,255,255,0.1); border-radius: 16px; padding: 20px; margin-bottom: 15px; box-shadow: 0 8px 32px rgba(0,0,0,0.3); }
            .title { color: #10b981; font-size: 18px; font-weight: bold; margin-bottom: 8px; }
            .info { color: #94a3b8; font-size: 14px; margin-bottom: 15px; }
            
            .btn-group { display: flex; gap: 8px; flex-wrap: wrap; }
            .btn { flex: 1; text-align: center; padding: 10px; border-radius: 8px; font-weight: bold; text-decoration: none; font-size: 13px; transition: 0.2s; min-width: 100px; cursor: pointer; border: none; display: flex; align-items: center; justify-content: center;}
            
            /* Vibrant Colors */
            .btn-m3u { background: #0066ff; color: #fff; } /* Vibrant Blue */
            .btn-m3u:hover { background: #0052cc; }
            
            .btn-copy { background: #ff0033; color: #fff; } /* Vibrant Red */
            .btn-copy:hover { background: #cc0029; }
            
            .btn-vlc-ios { background: #ff8800; color: #000; } /* Vibrant Orange */
            .btn-vlc-ios:hover { background: #cc6d00; }
            
            .btn-apple { background: #ffffff; color: #000; } /* Pure White */
            .btn-apple:hover { background: #e5e5e5; }
            
            .btn-vlc-universal { background: #00e676; color: #000; } /* Neon Green */
            .btn-vlc-universal:hover { background: #00b85e; }
            
            .no-feeds { text-align: center; color: #ef4444; margin-top: 50px; font-size: 18px; }
            .snap { width: 100%%; max-height: 180px; object-fit: cover; border-radius: 10px; margin-bottom: 12px; display: block; }
        </style>
    </head>
    <body>
    <div class="container">
        
        <!-- HEADER / BRANDING -->
        <div class="header-box">
            <div class="brand">Online4Tech Feeds Panel</div>
            <div class="dev">Developed by Online4Tech — أحمد رميح</div>
            <div style="margin-bottom: 10px; font-size: 13px; color: #94a3b8;">
                Join our Telegram Channel:<br>
                <a href="https://t.me/Online4tech" class="channel" target="_blank">https://t.me/Online4tech</a>
            </div>
            <div class="url-box">
                Web Access: http://%s:8776
            </div>
        </div>

        <h2 style="text-align: center; margin-bottom: 20px; color: #94a3b8; font-size: 16px;">Live Feeds & M3U Exporter</h2>
    """ % ip
    
    if not services:
        html += "<div class='card no-feeds'>No feeds found. Scan some feeds on receiver!</div>"
    else:
        for key, data in services.items():
            ref = data.get("service_ref", "")
            if not ref: continue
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
            
            html += """
            <div class="card">
                %s
                <div class="title">%s</div>
                <div class="info">Sat: %s | Freq: %s %s %s</div>
                <div class="btn-group">
                    <a href="%s" class="btn btn-m3u" download="%s.m3u">Download M3U</a>
                    <button onclick="copyLink('%s')" class="btn btn-copy">Copy Stream Link</button>
                    <a href="%s" class="btn btn-vlc-ios">VLC for iOS</a>
                    <a href="%s" class="btn btn-apple" target="_blank">Apple TV (HLS)</a>
                    <a href="%s" class="btn btn-vlc-universal">VLC Universal</a>
                </div>
            </div>
            """ % (img_html, _html_escape(name), _html_escape(sat), _html_escape(freq), _html_escape(pol), _html_escape(sr), _html_escape(m3u_url), _html_escape(quote(name)), _html_escape(raw_stream), _html_escape(vlc_ios), _html_escape(hls_url), _html_escape(vlc_url))
            
    html += """
    </div>
    <script>
    function copyLink(url) {
        var tempInput = document.createElement("input");
        tempInput.value = url;
        document.body.appendChild(tempInput);
        tempInput.select();
        document.execCommand("copy");
        document.body.removeChild(tempInput);
        alert("Stream link copied to clipboard!");
    }
    </script>
    </body></html>
    """
    return html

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
        rows = ("<div class='card no-feeds'>لا توجد فيدات حالياً — افتح إضافة "
                "Online4Tech Feeds على الريسيفر وحدّث القائمة أولاً.</div>")
    else:
        for feed in feeds:
            fmt = feed["format"]
            fmt_class = "fmt422" if fmt == "4:2:2" else "fmt420"
            title = _html_escape(feed["title"] or feed["feed_id"] or "Feed")
            _sk_found, _sv_found = find_service_for_feed(feed, services)
            chk_badge = "<span class='chk-badge' title='تم البحث ونزل في قائمة القنوات'>✓</span>" if (_sv_found and _sv_found.get("service_ref")) else ""
            sat = _html_escape(feed["sat"])
            freq_line = _html_escape("%s %s %s" % (feed["freq"], feed["pol"], feed["sr"]))
            fid = _html_escape(feed["feed_id"])
            dt = _html_escape(feed["datetime"])
            img = feed.get("image", "")
            img_html = ("<img class='snap' loading='lazy' src='%s' alt=''>"
                        % _html_escape(img)) if img else ""
            rows += (
                "<div class='card' id='feed-%d'>%s"
                "<div class='title'>%s %s</div>"
                "<div class='info'>%s | %s</div>"
                "<div class='info'>%s &nbsp; %s</div>"
                "<span class='fmt %s'>%s</span>"
                "<div class='btn-group'>"
                "<button class='btn btn-watch' onclick='watchFeed(%d)'>▶ مشاهدة</button>"
                "</div>"
                "<div class='feed-status' id='st-%d'></div>"
                "</div>"
            ) % (feed["idx"], img_html, chk_badge, title, sat, freq_line, fid, dt,
                 fmt_class, fmt, feed["idx"], feed["idx"])
    tpl = """<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<title>Online4Tech Feeds — مشغل الويب</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body { background:#0f172a; color:#fff; font-family:'Outfit',-apple-system,Arial,sans-serif; margin:0; padding:16px; }
.container { max-width:850px; margin:0 auto; }
.header-box { background:rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.08); border-radius:16px; padding:20px; margin-bottom:16px; text-align:center; }
.brand { font-size:28px; font-weight:900; letter-spacing:1px; background:linear-gradient(90deg,#00e676,#0066ff,#ec4899); -webkit-background-clip:text; -webkit-text-fill-color:transparent; margin-bottom:6px; }
.dev { color:#8b5cf6; font-size:13px; margin-bottom:12px; }
.url-box { background:#000; color:#fbbf24; padding:10px 14px; border-radius:8px; font-family:monospace; font-size:14px; display:inline-block; border:1px dashed #fbbf24; direction:ltr; }
.hint { color:#94a3b8; font-size:14px; line-height:1.8; margin-top:12px; }
.hint b { color:#fbbf24; }
.card { background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1); border-radius:16px; padding:18px; margin-bottom:14px; box-shadow:0 8px 32px rgba(0,0,0,0.3); }
.title { color:#10b981; font-size:17px; font-weight:bold; margin-bottom:6px; }
.chk-badge { display:inline-flex; align-items:center; justify-content:center; width:20px; height:20px; border-radius:50%; background:#10dc73; color:#fff; font-size:13px; font-weight:900; margin-left:6px; vertical-align:middle; }
.info { color:#94a3b8; font-size:13px; margin-bottom:4px; direction:ltr; text-align:right; }
.fmt { display:inline-block; padding:3px 10px; border-radius:6px; font-size:12px; font-weight:bold; margin:6px 0 10px 0; }
.fmt420 { background:#00e676; color:#000; }
.fmt422 { background:#ff8800; color:#000; }
.btn-group { display:flex; gap:8px; flex-wrap:wrap; }
.btn { flex:1; text-align:center; padding:12px; border-radius:8px; font-weight:bold; font-size:15px; cursor:pointer; border:none; min-width:120px; text-decoration:none; display:inline-block; }
.btn-watch { background:#0066ff; color:#fff; }
.btn-watch:hover { background:#0052cc; }
.btn-vlc { background:#ff8800; color:#000; }
.btn-copy { background:#ff0033; color:#fff; }
.btn-stop { background:#334155; color:#fff; }
.no-feeds { text-align:center; color:#ef4444; margin-top:40px; font-size:17px; }
#player-box { display:none; background:#000; border:1px solid rgba(255,255,255,0.15); border-radius:16px; padding:14px; margin-bottom:16px; }
#player-box h3 { margin:0 0 8px 0; color:#10b981; font-size:16px; }
#video { width:100%; background:#000; border-radius:8px; }
#status-line { color:#fbbf24; font-size:14px; margin:10px 0; min-height:20px; }
#msg422 { display:none; background:#3a2400; border:1px solid #ff8800; border-radius:10px; padding:14px; font-size:14px; line-height:1.9; margin:10px 0; }
#msg422 b { color:#ff8800; }
.feed-status { color:#fbbf24; font-size:13px; margin-top:8px; min-height:18px; }
.snap { width:100%; max-height:180px; object-fit:cover; border-radius:10px; margin-bottom:10px; display:block; }
</style>
</head>
<body>
<div class="container">
  <div class="header-box">
    <div class="brand">Online4Tech Feeds — مشغل الويب</div>
    <div class="dev">Developed by Online4Tech — أحمد رميح</div>
    <div class="url-box">http://__IP__:8776/player</div>
    <div class="hint">افتح هذه الصفحة من الموبايل أو الكمبيوتر على نفس شبكة الريسيفر،
    واضغط <b>مشاهدة</b> بجانب أي فيد.<br>
    فيدات <b>4:2:2</b> لا تعمل في المتصفح — افتحها في VLC من الزر البرتقالي.</div>
  </div>

  <div id="player-box">
    <h3 id="player-title"></h3>
    <video id="video" controls autoplay playsinline></video>
    <div id="status-line"></div>
    <div id="msg422">
      <b>هذا الفيد 4:2:2</b> — المتصفح والريسيفر لا يستطيعان فك تشفير صورة 4:2:2،
      لذلك لا يمكن تشغيله هنا مباشرة.<br>
      افتحه في برنامج <b>VLC</b> (يفك التشفير بالبرنامج ويعرض الصورة):
      <div class="btn-group" style="margin-top:10px;">
        <a id="vlc-btn" class="btn btn-vlc" href="#">▶ افتح في VLC</a>
        <button class="btn btn-copy" onclick="copyStreamLink()">نسخ رابط البث</button>
      </div>
    </div>
    <div class="btn-group">
      <button class="btn btn-stop" onclick="stopPlayer()">إيقاف</button>
    </div>
  </div>

  __FEEDS_HTML__

</div>
<script src="/mpegts.js"></script>
<script>
var player = null;
var pollTimer = null;
var pollCount = 0;
var currentIdx = -1;
var currentStreamUrl = "";
var currentProxyUrl = "";
var currentTitle = "";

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
  var inp = document.createElement("input");
  inp.value = currentStreamUrl;
  document.body.appendChild(inp);
  inp.select();
  document.execCommand("copy");
  document.body.removeChild(inp);
  alert("تم نسخ رابط البث");
}

function show422(title, streamUrl) {
  currentStreamUrl = streamUrl;
  document.getElementById("player-title").textContent = title;
  document.getElementById("player-box").style.display = "block";
  document.getElementById("video").style.display = "none";
  document.getElementById("msg422").style.display = "block";
  document.getElementById("vlc-btn").href = "vlc://" + streamUrl;
  setStatus("جاهز — افتح في VLC");
  document.getElementById("player-box").scrollIntoView();
}

function startMpegts(title, streamUrl, proxyUrl) {
  currentStreamUrl = streamUrl;
  currentProxyUrl = proxyUrl;
  document.getElementById("player-title").textContent = title;
  document.getElementById("player-box").style.display = "block";
  document.getElementById("video").style.display = "block";
  document.getElementById("msg422").style.display = "none";
  if (typeof mpegts === "undefined" || !mpegts.isSupported()) {
    setStatus("متصفحك لا يدعم التشغيل المباشر (MSE غير متوفر — iOS قديم مثلاً). افتح في VLC:");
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
  document.getElementById("player-box").scrollIntoView();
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
  if (pollCount > 90) { // ~3 minutes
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
    return tpl.replace("__IP__", ip).replace("__FEEDS_HTML__", rows)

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
