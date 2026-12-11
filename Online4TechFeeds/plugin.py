#!/usr/bin/python
# -*- coding: utf-8 -*-
"""
Online4Tech Feeds Plugin for Enigma2 v1.0.26
Sports Feed Viewer - Final Step-by-Step Fixes
"""

from __future__ import print_function

try:
    from . import _
except:
    pass

from Plugins.Plugin import PluginDescriptor
from Screens.Screen import Screen
from Screens.MessageBox import MessageBox
from Screens.Standby import TryQuitMainloop
from Components.Label import Label
from Components.Pixmap import Pixmap
from Components.ActionMap import ActionMap
from enigma import getDesktop, eTimer, ePoint, gRGB
from Tools.Directories import resolveFilename, SCOPE_PLUGINS

import requests

# v1.0.15: verify=False on the GitHub fetches below makes requests
# emit an InsecureRequestWarning on every call — silence it so the
# receiver log stays clean.
try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass
import time
import os
import glob
import signal
import subprocess
import shutil
import threading
import json
import re
from datetime import datetime

try:
    from urllib import quote
except:
    from urllib.parse import quote

plugin_dir = resolveFilename(SCOPE_PLUGINS, "Extensions/Online4TechFeeds")
# v1.0.20: feeds are back on GitHub raw (off Cloudflare) — the bot pushes
# the merged list to online4tech/online4Tech feeds/feeds.txt every 5 min.
# The Cloudflare Worker stays live as a fallback for older installs.
FEEDS_URL = "https://o4t-feeds-api.o4t-feeds-mirror.workers.dev/"

# v1.0.14 automatic plugin updates + rollback.
# Canonical latest-version source: a plain-text file on GitHub
# (just the version number, e.g. "1.0.14"). The plugin compares it
# with PLUGIN_VERSION on open and once an hour while open.
VERSION_URL = "https://raw.githubusercontent.com/online4tech/Online4Tech-Feeds/main/Online4TechFeeds/version.txt"
DOWNLOADS_BASE_URL = "https://raw.githubusercontent.com/online4tech/Online4Tech-Feeds/main/downloads"
UPDATE_CHECK_TIMEOUT = 5
BACKUP_DIR_NAME = "Online4TechFeeds_backup"
BACKUP_VERSION_FILE = "version.txt"
SUPPRESSED_VERSION_FILE = "suppressed_version.txt"

# Clock font shipped inside the plugin (falls back to Regular if missing)
O4T_CLOCK_FONT = "Regular"
try:
    from enigma import addFont
    _o4t_font_file = os.path.join(plugin_dir, "fonts", "ChakraPetch-Bold.ttf")
    if os.path.exists(_o4t_font_file):
        try:
            addFont(_o4t_font_file, "O4THead", 100, False)
        except TypeError:
            addFont(_o4t_font_file, "O4THead", 100, False, 0)
        O4T_CLOCK_FONT = "O4THead"
except Exception:
    O4T_CLOCK_FONT = "Regular"

try:
    from . import signalfinder
    from . import webserver
    from . import softcam_keys as _sk
except ImportError:
    # Standalone load (e.g. the offline test harness loads plugin.py
    # as a top-level module, so relative imports fail): fall back to
    # plain imports with the plugin folder on sys.path.
    import signalfinder
    import webserver
    import softcam_keys as _sk

# v1.0.7 favourites (guarded: the list works without it).
try:
    from . import favorites
except Exception:
    try:
        import favorites
    except Exception:
        favorites = None

from Components.config import config, ConfigSubsection, ConfigInteger, ConfigSelection
try:
    from Components.NimManager import nimmanager
except ImportError:
    # Not available in the offline test harness; default to Tuner 0.
    nimmanager = None

config.plugins.Online4TechFeeds = ConfigSubsection()
config.plugins.Online4TechFeeds.feedfreq = ConfigInteger(default=11020, limits=(0, 13000))
config.plugins.Online4TechFeeds.feedsr = ConfigInteger(default=7200, limits=(0, 100000))
config.plugins.Online4TechFeeds.feedpol = ConfigInteger(default=0, limits=(0, 1))
config.plugins.Online4TechFeeds.feedpos = ConfigInteger(default=130, limits=(0, 3600))

_nimchoices = []
if nimmanager is not None:
    try:
        for slot in nimmanager.nim_slots:
            if slot.isCompatible('DVB-S'):
                _nimchoices.append((str(slot.slot), "Tuner %d" % slot.slot))
    except Exception:
        pass
if not _nimchoices:
    _nimchoices = [("0", "Tuner 0")]

config.plugins.Online4TechFeeds.nimnum = ConfigSelection(
    default=_nimchoices[0][0],
    choices=_nimchoices
)

FULLHD = False
if getDesktop(0).size().width() > 1800:
    FULLHD = True


def log_debug(msg):
    try:
        with open("/tmp/Online4TechFeedsSatfinder.log", "a") as f:
            f.write("[Online4TechFeeds] %s\n" % msg)
    except:
        pass


_online4techfeeds_list_instance = None
_restart_timer = None

RESTART_FLAG = "/tmp/online4techfeeds_need_restart"

# v1.0.14: data dir from the shared storage helper (favorites) —
# first candidate that exists, is writable AND has > 1 MB free.
# On Liam's receiver /media/hdd is a 64 KB mount with 0 bytes
# free, so the helper picks /media/mmcblk1p5 (or /media/hdd
# itself once his bind-mount is in place). M3U, services JSON
# and the feeds.txt copy all live in this ONE directory, so the
# plugin, the webserver and the favourites always agree.
def _get_m3u_dir():
    try:
        if favorites is not None:
            return favorites.get_storage_dir()
    except Exception:
        pass
    return "/media/hdd"


def _get_services_path():
    return os.path.join(_get_m3u_dir(), "Online4TechFeeds_services.json")


def _get_feeds_file():
    return os.path.join(_get_m3u_dir(), "Online4TechFeeds_feeds.txt")


M3U_DIR = _get_m3u_dir()
M3U_PREFIX = "Online4TechFeeds_M3U"
M3U_PATH = os.path.join(M3U_DIR, "Online4TechFeeds_M3U.m3u")
SERVICES_PATH = _get_services_path()
# Plain-text copy of the downloaded feeds list, for the web player
# (webserver.py reads it; same order as self.allfeeds so the web
# /watch?idx=N index matches the on-screen list index).
FEEDS_FILE = _get_feeds_file()
# Pending Watch request written by the web player (/watch?idx=N).
# The webserver runs in a thread and must never touch Enigma2
# session code — the list screen polls this file on the main
# thread and runs the fast-open itself.
WEB_WATCH_FILE = "/tmp/Online4TechFeeds_web_watch.json"
LAST_M3U_FILE = "/tmp/.online4techfeeds_last_m3u"

# v1.0.7 auto-refresh: re-download feeds.txt every 5 minutes while
# the plugin is open. 5 minutes matches the feeds bot's publish
# interval — do not refresh more often (no server hammering).
AUTO_REFRESH_MS = 300000

AUTO_CLEAN_HOURS = 24
FEED_MAX_AGE_HOURS = 12


def _parse_feed_datetime(dt_str):
    """Parse feeds.txt parts[8] timestamp ('YYYY-MM-DD HH:MM[:SS]') -> datetime or None."""
    s = (dt_str or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt)
        except Exception:
            continue
    return None


def filter_expired_feeds(lines, max_age_hours=FEED_MAX_AGE_HOURS, now=None):
    """Drop feeds older than `max_age_hours` (12h) UNLESS the same feed
    was repeated/reposted within that window.

    Uses a clock-safe reference time so a receiver with a wrong RTC clock
    never wipes the entire list. When the same feed appears multiple times,
    the newest entry wins and keeps the feed alive if within 12h.
    """
    if not lines:
        return []
    max_age_sec = float(max_age_hours) * 3600.0
    parsed = []
    valid_dts = []
    for line in lines:
        parts = [p.strip() for p in str(line).split("=")]
        dt = _parse_feed_datetime(parts[8] if len(parts) > 8 else "")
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
        if id_key:
            prev = latest_by_id.get(id_key)
            if prev is None or dt > prev:
                latest_by_id[id_key] = dt
        if tp_cw_key:
            prev = latest_by_tpcw.get(tp_cw_key)
            if prev is None or dt > prev:
                latest_by_tpcw[tp_cw_key] = dt

    kept = []
    for line, dt, id_key, tp_cw_key in parsed:
        if dt is None:
            kept.append(line)
            continue
        best_dt = dt
        cand1 = latest_by_id.get(id_key)
        if cand1 is not None and cand1 > best_dt:
            best_dt = cand1
        cand2 = latest_by_tpcw.get(tp_cw_key) if tp_cw_key else None
        if cand2 is not None and cand2 > best_dt:
            best_dt = cand2
        age_sec = (ref_now - best_dt).total_seconds()
        if age_sec <= max_age_sec:
            kept.append(line)
    return kept


# ============================================================
# Auto-cleanup
# ============================================================
def check_and_auto_cleanup():
    """v1.0.13: NO-OP. The services file is the user's scanned-feeds
    history (web player + M3U) — it ACCUMULATES and is never deleted.
    The old behaviour deleted the whole file when its mtime was
    older than 24h, which wiped previously scanned feeds from the
    web player every time the list was opened a day later, and
    contradicted the "accumulate, never delete" promise. Kept as a
    function so the callers (M3U Manager, feed list) need no change;
    it always reports "nothing cleaned"."""
    return False


# ============================================================
# v1.0.14 automatic plugin updates + rollback
# ============================================================
def _parse_version(v):
    """Dotted version string -> list of ints ("1.0.10" -> [1, 0, 10]).
    Non-numeric parts stop the parse; empty/invalid -> []."""
    parts = []
    try:
        for p in str(v).strip().split("."):
            parts.append(int(p))
    except (ValueError, AttributeError, TypeError):
        pass
    return parts


def _is_newer_version(remote, local):
    """True if dotted version `remote` is strictly newer than `local`.
    Numeric per-component compare, so 1.0.10 > 1.0.9."""
    r = _parse_version(remote)
    l = _parse_version(local)
    if not r or not l:
        return False
    n = max(len(r), len(l))
    r = r + [0] * (n - len(r))
    l = l + [0] * (n - len(l))
    return r > l


def _fetch_remote_version(timeout=UPDATE_CHECK_TIMEOUT):
    """Fetch the latest plugin version from GitHub. Returns the
    version string, or None on ANY failure (no internet, timeout,
    HTTP error, bad content) — the caller treats None as "no
    update available" and never shows an error for it."""
    try:
        # v1.0.15: verify=False — receiver clocks are often wrong
        # (transponder time overrides NTP; no RTC), and GitHub's
        # cert expires Dec 29 2026, so verification fails on a
        # wrong clock and the check silently returns "no update".
        # The installer already skips verification
        # (--no-check-certificate).
        resp = requests.get(VERSION_URL, timeout=timeout, verify=False)
        if resp.status_code != 200:
            return None
        text = resp.text.strip()
        if not text:
            return None
        v = text.split()[0]
        if not re.match(r"^\d+(\.\d+)*$", v):
            return None
        return v
    except Exception:
        return None


def _is_dreamos():
    """DreamOS image? Same test as install-feeds.sh: grep
    "opendreambox" in /etc/issue, /etc/os-release, /etc/image-version."""
    try:
        for path in ("/etc/issue", "/etc/os-release", "/etc/image-version"):
            try:
                with open(path, "r", errors="ignore") as f:
                    if "opendreambox" in f.read().lower():
                        return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def _backup_bases():
    """Candidate base dirs for the plugin backup (v1.0.14):
    the storage dir first (writable, > 1 MB free), then /tmp.
    Never /media/hdd blindly — it may be a full 64 KB mount."""
    _bases = []
    try:
        if favorites is not None:
            _bases.append(favorites.get_storage_dir())
    except Exception:
        pass
    if "/tmp" not in _bases:
        _bases.append("/tmp")
    return _bases


def _backup_base_dir(create=True):
    """Directory that holds the plugin backup. Prefers the storage
    dir (persistent across reboots); falls back to /tmp. NEVER the
    plugin dir itself — the package install wipes it (prerm
    `rm -rf` the plugin dir), which would delete the backup too.
    Returns the dir path, or None when neither location works."""
    for base in _backup_bases():
        try:
            d = os.path.join(base, BACKUP_DIR_NAME)
            if create and not os.path.isdir(d):
                os.makedirs(d)
            if not os.path.isdir(d):
                continue
            probe = os.path.join(d, ".writetest")
            with open(probe, "w") as f:
                f.write("ok")
            try:
                os.remove(probe)
            except Exception:
                pass
            return d
        except Exception:
            continue
    return None


def _find_backup_dir():
    """Existing backup dir (do not create). Storage dir first, then /tmp."""
    for base in _backup_bases():
        cand = os.path.join(base, BACKUP_DIR_NAME)
        try:
            if os.path.isfile(os.path.join(cand, "plugin.py")):
                return cand
        except Exception:
            continue
    return None


def _backup_plugin(version):
    """Copy the current plugin dir to the backup location (excluding
    __pycache__) and record the backed-up version next to it.
    Returns (True, backup_dir) or (False, error_message)."""
    bdir = _backup_base_dir(create=True)
    if not bdir:
        return False, "No writable backup location (storage or /tmp)"
    try:
        if os.path.isdir(bdir):
            shutil.rmtree(bdir, ignore_errors=True)
        shutil.copytree(
            plugin_dir, bdir,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        with open(os.path.join(bdir, BACKUP_VERSION_FILE), "w") as f:
            f.write(str(version))
        if not os.path.isfile(os.path.join(bdir, "plugin.py")):
            return False, "Backup verification failed (plugin.py missing)"
        log_debug("plugin backup OK: %s (v%s)" % (bdir, version))
        return True, bdir
    except Exception as e:
        log_debug("plugin backup error: %s" % str(e))
        # v1.0.14: a full disk aborts the update HERE with a clear
        # message — the update worker never proceeds to install
        # when the backup failed.
        if isinstance(e, OSError) and e.errno == 28:
            return False, ("Disk full — cannot back up the plugin. "
                           "Free space on the hard disk (recordings, "
                           "timeshift, picons) and try again.")
        return False, "Backup failed: %s" % str(e)


def _restore_backup():
    """Restore the backed-up plugin dir over the current one.
    Returns (True, restored_version) or (False, error_message)."""
    bdir = _find_backup_dir()
    if not bdir:
        return False, "No previous version saved"
    try:
        with open(os.path.join(bdir, BACKUP_VERSION_FILE), "r") as f:
            bver = f.read().strip().split()[0]
    except Exception:
        bver = "?"
    try:
        shutil.rmtree(plugin_dir, ignore_errors=True)
        shutil.copytree(
            bdir, plugin_dir,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        if not os.path.isfile(os.path.join(plugin_dir, "plugin.py")):
            return False, "Restore verification failed (plugin.py missing)"
        log_debug("plugin rollback OK: restored v%s from %s" % (bver, bdir))
        return True, bver
    except Exception as e:
        log_debug("plugin rollback error: %s" % str(e))
        return False, "Rollback failed: %s" % str(e)


def _suppressed_version_path():
    """Path of the rollback-suppression file (next to the backup)."""
    bdir = _find_backup_dir()
    if bdir:
        return os.path.join(bdir, SUPPRESSED_VERSION_FILE)
    return None


def _read_suppressed_version():
    """Version the user rolled back FROM (its update notice is
    suppressed). "" when nothing is suppressed."""
    try:
        p = _suppressed_version_path()
        if p and os.path.isfile(p):
            with open(p, "r") as f:
                return f.read().strip().split()[0]
    except Exception:
        pass
    return ""


def _write_suppressed_version(v):
    try:
        p = _suppressed_version_path()
        if not p:
            bdir = _backup_base_dir(create=True)
            if not bdir:
                return False
            p = os.path.join(bdir, SUPPRESSED_VERSION_FILE)
        with open(p, "w") as f:
            f.write(str(v))
        return True
    except Exception:
        return False


def _clear_suppressed_version():
    try:
        p = _suppressed_version_path()
        if p and os.path.isfile(p):
            os.remove(p)
    except Exception:
        pass


def _download_package(version):
    """Download the matching package for this image (.deb on
    DreamOS, .ipk on open-source). Returns (True, path) or
    (False, error_message)."""
    dreamos = _is_dreamos()
    ext = "deb" if dreamos else "ipk"
    fname = "enigma2-plugin-extensions-online4techfeeds_%s_all.%s" % (version, ext)
    url = "%s/%s" % (DOWNLOADS_BASE_URL, fname)
    path = os.path.join("/tmp", fname)
    try:
        # v1.0.15: verify=False — see _fetch_remote_version: a wrong
        # receiver clock breaks SSL verification, so the update
        # package could never download; the installer already
        # skips it (--no-check-certificate).
        resp = requests.get(url, timeout=30, stream=True, verify=False)
        if resp.status_code != 200:
            return False, "Download failed: HTTP %s" % resp.status_code
        with open(path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=8192):
                if chunk:
                    f.write(chunk)
        size = os.path.getsize(path)
        if size < 1000:
            try:
                os.remove(path)
            except Exception:
                pass
            return False, "Download failed: file too small (%d bytes)" % size
        log_debug("update download OK: %s (%d bytes)" % (fname, size))
        return True, path
    except Exception as e:
        log_debug("update download error: %s" % str(e))
        return False, "Download failed: %s" % str(e)


def _install_package(path, dreamos):
    """Install a downloaded package. Returns (True, "") or
    (False, error_message). Same commands as install-feeds.sh."""
    try:
        if dreamos:
            rc1 = subprocess.call(["dpkg", "-i", path], timeout=120)
            log_debug("update dpkg -i rc=%s" % rc1)
            rc = subprocess.call(["apt-get", "install", "-f", "-y"], timeout=180)
            log_debug("update apt-get install -f rc=%s" % rc)
        else:
            rc = subprocess.call(["opkg", "install", "--force-reinstall",
                                  "--force-overwrite", path], timeout=180)
            log_debug("update opkg install rc=%s" % rc)
        if rc != 0:
            return False, "Install failed (exit code %s)" % rc
        return True, ""
    except Exception as e:
        log_debug("update install error: %s" % str(e))
        return False, "Install failed: %s" % str(e)


# ============================================================
# M3U Helpers
# ============================================================
def get_timestamped_m3u_path():
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    filename = "%s_%s.m3u" % (M3U_PREFIX, timestamp)
    return os.path.join(_get_m3u_dir(), filename)


def cleanup_old_m3u_files(keep=3):
    try:
        pattern = os.path.join(_get_m3u_dir(), "%s_*.m3u" % M3U_PREFIX)
        files = glob.glob(pattern)
        
        if len(files) <= keep:
            return len(files)
        
        files.sort(key=lambda x: os.path.getmtime(x), reverse=True)
        
        for f in files[keep:]:
            try:
                os.remove(f)
                log_debug("Old M3U removed: %s" % f)
            except:
                pass
        
        return len(files)
    except Exception as e:
        log_debug("cleanup_old_m3u_files error: %s" % str(e))
        return 0


def get_last_m3u_path():
    try:
        if os.path.exists(LAST_M3U_FILE):
            with open(LAST_M3U_FILE, "r") as f:
                path = f.read().strip()
            if os.path.exists(path):
                return path
    except:
        pass
    return None


def get_all_m3u_files():
    try:
        pattern = os.path.join(_get_m3u_dir(), "%s*.m3u" % M3U_PREFIX)
        files = glob.glob(pattern)
        files.sort(key=lambda x: os.path.getmtime(x), reverse=True)
        return files
    except:
        return []


def count_services():
    try:
        sp = _get_services_path()
        if os.path.exists(sp):
            with open(sp, "r") as f:
                return len(json.load(f))
    except:
        pass
    return 0


def get_json_age_hours():
    try:
        sp = _get_services_path()
        if os.path.exists(sp):
            return (time.time() - os.path.getmtime(sp)) / 3600.0
    except:
        pass
    return 0


# ============================================================
# Clear Online4TechFeeds Keys
# ============================================================
def _find_softcam_key_for_clear():
    # v1.0.21: shared finder -- the running emulator's own SoftCam.Key first.
    return _sk.primary_key_file()


def _restart_emulator_after_clear():
    # v1.0.21: shared, faster restart (0.6 s SIGTERM window, no wait on
    # kernel threads, py2/py3 safe).
    return _sk.restart_emulator()


def _clear_online4techfeeds_keys():
    # v1.0.21: keys are written to EVERY SoftCam.Key (v1.0.12), so they
    # must be cleared from every one too -- the old code only cleaned the
    # primary file and left the keys in the others.
    try:
        if not _sk.find_key_files():
            return False, 0, "SoftCam.Key not found: %s" % _find_softcam_key_for_clear()
        removed, nfiles = _sk.remove_marked_lines(
            ["Edited by Online4Tech Feeds", "added by LIVE FEED"])
        if removed == 0:
            return True, 0, "No Online4TechFeeds or Live Feed keys found"
        log_debug("Cleared %d keys in %d file(s)" % (removed, nfiles))
        return True, removed, "OK"
    except Exception as e:
        log_debug("clear error: %s" % str(e))
        return False, 0, "Error: %s" % str(e)


POSITION_FIX = {
    "31": "Eutelsat 3C ( 3.1E )",
    "216": "Eutelsat 21C ( 21.6E )",
}

# (comment text was corrupted in the uploaded file - replaced)
# v1.0.18: the orbital position in parentheses wins — the old
# first-match regex caught the "2E" in "Astra 2E/2F/2G ( 28.2E )"
# and showed "2.0E". A trailing dot in the number ("100.5.E")
# is stripped before float() (Python 3 rejects "100.5.").
# The position token is tenths of a degree (282 = 28.2E,
# 1005 = 100.5E); values over 180 are West (3300 = 30.0W).
def _pos_token_short_name(pos_str):
    try:
        val = float(str(pos_str).strip()) / 10.0
    except Exception:
        return ""
    if val > 180:
        return "%.1fW" % (360.0 - val)
    return "%.1fE" % val


def get_short_sat_name(sat_str, pos_str):
    if not sat_str or sat_str.strip() == "0":
        return _pos_token_short_name(pos_str) or "-"

    for _pat in (r'\(\s*([\d\.]+)\s*([EW])',
                 r'([\d\.]+)\s*([EW])'):
        try:
            _m = re.search(_pat, sat_str, re.IGNORECASE)
        except Exception:
            _m = None
        if _m:
            try:
                val = float(_m.group(1).rstrip("."))
                if val <= 180:
                    return "%.1f%s" % (val, _m.group(2).upper())
            except Exception:
                pass

    return _pos_token_short_name(pos_str) or sat_str

# ============================================================
# CONTACT US SCREEN
# ============================================================
class Online4TechFeedsContactScreen(Screen):
    skin = '''
<screen name="Online4TechFeedsContact" position="center,center" size="1200,980"
        title="Online4Tech Feeds Contact" flags="wfNoBorder" backgroundColor="#090f1d">

    <widget name="line_top" position="48,22" size="1104,2"
            font="Regular;1" transparent="0" backgroundColor="#1e3a5f" />

    <widget name="title" position="48,34" size="1104,54"
            font="Regular;34" transparent="1" foregroundColor="#f8fafc"
            halign="center" valign="center" />

    <widget name="line_title" position="48,98" size="1104,2"
            font="Regular;1" transparent="0" backgroundColor="#38bdf8" />

    <widget name="dev_label" position="80,118" size="1040,30"
            font="Regular;19" transparent="1" foregroundColor="#94a3b8"
            halign="center" valign="center" />
    <widget name="dev_id" position="80,150" size="1040,34"
            font="Regular;25" transparent="1" foregroundColor="#f8fafc"
            halign="center" valign="center" />
    <widget name="dev_url" position="80,186" size="1040,26"
            font="Regular;19" transparent="1" foregroundColor="#38bdf8"
            halign="center" valign="center" />

    <widget name="line1" position="180,224" size="840,1"
            font="Regular;1" transparent="0" backgroundColor="#1e293b" />

    <widget name="main_label" position="80,236" size="1040,30"
            font="Regular;19" transparent="1" foregroundColor="#94a3b8"
            halign="center" valign="center" />
    <widget name="main_id" position="80,268" size="1040,34"
            font="Regular;25" transparent="1" foregroundColor="#f8fafc"
            halign="center" valign="center" />
    <widget name="main_url" position="80,304" size="1040,26"
            font="Regular;19" transparent="1" foregroundColor="#38bdf8"
            halign="center" valign="center" />

    <widget name="line2" position="180,342" size="840,1"
            font="Regular;1" transparent="0" backgroundColor="#1e293b" />

    <widget name="sup_label" position="80,354" size="1040,30"
            font="Regular;19" transparent="1" foregroundColor="#94a3b8"
            halign="center" valign="center" />
    <widget name="sup_id" position="80,386" size="1040,34"
            font="Regular;25" transparent="1" foregroundColor="#f8fafc"
            halign="center" valign="center" />
    <widget name="sup_url" position="80,422" size="1040,26"
            font="Regular;19" transparent="1" foregroundColor="#38bdf8"
            halign="center" valign="center" />

    <widget name="line3" position="180,460" size="840,1"
            font="Regular;1" transparent="0" backgroundColor="#1e293b" />

    <widget name="feed_label" position="80,472" size="1040,30"
            font="Regular;19" transparent="1" foregroundColor="#94a3b8"
            halign="center" valign="center" />
    <widget name="feed1_id" position="80,504" size="1040,32"
            font="Regular;24" transparent="1" foregroundColor="#34d399"
            halign="center" valign="center" />
    <widget name="feed1_url" position="80,538" size="1040,26"
            font="Regular;18" transparent="1" foregroundColor="#38bdf8"
            halign="center" valign="center" />
    <widget name="feed2_id" position="80,572" size="1040,32"
            font="Regular;24" transparent="1" foregroundColor="#f8fafc"
            halign="center" valign="center" />
    <widget name="feed2_url" position="80,606" size="1040,26"
            font="Regular;18" transparent="1" foregroundColor="#38bdf8"
            halign="center" valign="center" />

    <widget name="line4" position="180,644" size="840,1"
            font="Regular;1" transparent="0" backgroundColor="#1e293b" />

    <widget name="yt_label" position="80,656" size="1040,30"
            font="Regular;19" transparent="1" foregroundColor="#94a3b8"
            halign="center" valign="center" />
    <widget name="yt_id" position="80,688" size="1040,34"
            font="Regular;25" transparent="1" foregroundColor="#f8fafc"
            halign="center" valign="center" />
    <widget name="yt_url" position="80,724" size="1040,26"
            font="Regular;19" transparent="1" foregroundColor="#38bdf8"
            halign="center" valign="center" />

    <widget name="line5" position="180,762" size="840,1"
            font="Regular;1" transparent="0" backgroundColor="#1e293b" />

    <widget name="gh_label" position="80,774" size="1040,30"
            font="Regular;19" transparent="1" foregroundColor="#94a3b8"
            halign="center" valign="center" />
    <widget name="gh_id" position="80,806" size="1040,34"
            font="Regular;25" transparent="1" foregroundColor="#f8fafc"
            halign="center" valign="center" />
    <widget name="gh_url" position="80,842" size="1040,26"
            font="Regular;19" transparent="1" foregroundColor="#38bdf8"
            halign="center" valign="center" />

    <widget name="line_bot" position="48,890" size="1104,1"
            font="Regular;1" transparent="0" backgroundColor="#1e293b" />

    <widget name="help" position="48,908" size="1104,40"
            font="Regular;20" transparent="1" foregroundColor="#94a3b8"
            halign="center" valign="center" />

</screen>'''

    def __init__(self, session):
        Screen.__init__(self, session)
        self.session = session

        self.links = [
            "https://t.me/ARomeh",
            "https://t.me/Online4tech",
            "https://t.me/O4TSUPPORT_BOT",
            "https://o4t-feeds-api.o4t-feeds-mirror.workers.dev/",
            "https://sllr.co/online4tech",
            "https://online4tech.github.io/online4Tech/",
            "https://github.com/online4tech/online4Tech",
        ]
        self.current_index = 0

        self["line_top"] = Label("")
        self["title"] = Label("Online4Tech Feeds — Contact Us")
        self["line_title"] = Label("")

        self["dev_label"] = Label("DEVELOPER")
        self["dev_id"] = Label("@ARomeh")
        self["dev_url"] = Label("https://t.me/ARomeh")

        self["line1"] = Label("")

        self["main_label"] = Label("MAIN CHANNEL")
        self["main_id"] = Label("@Online4tech")
        self["main_url"] = Label("https://t.me/Online4tech")

        self["line2"] = Label("")

        self["sup_label"] = Label("SUPPORT GROUP")
        self["sup_id"] = Label("@O4TSUPPORT_BOT")
        self["sup_url"] = Label("https://t.me/O4TSUPPORT_BOT")

        self["line3"] = Label("")

        self["feed_label"] = Label("FEEDS & STORE")
        self["feed1_id"] = Label("feeds.txt")
        self["feed1_url"] = Label("https://o4t-feeds-api.o4t-feeds-mirror.workers.dev/")
        self["feed2_id"] = Label("sllr.co/online4tech")
        self["feed2_url"] = Label("https://sllr.co/online4tech")

        self["line4"] = Label("")

        self["yt_label"] = Label("WEBSITE")
        self["yt_id"] = Label("online4tech.github.io")
        self["yt_url"] = Label("https://online4tech.github.io/online4Tech/")

        self["line5"] = Label("")

        self["gh_label"] = Label("GITHUB")
        self["gh_id"] = Label("online4tech")
        self["gh_url"] = Label("https://github.com/online4tech/online4Tech")

        self["line_bot"] = Label("")
        self["help"] = Label("Link 1/7  |  GREEN: Copy  |  RED: Close")

        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions", "DirectionActions", "MenuActions"],
            {
                "ok": self.copy_current,
                "green": self.copy_current,
                "cancel": self.close,
                "red": self.close,
                "menu": self.close,
                "up": self.prev_link,
                "down": self.next_link,
            },
            -1
        )

        self._highlight_current()

    def _highlight_current(self):
        reset_titles = [
            ("dev_label",  "DEVELOPER"),
            ("main_label", "MAIN CHANNEL"),
            ("sup_label",  "SUPPORT GROUP"),
            ("feed_label", "FEEDS & STORE"),
            ("yt_label",   "WEBSITE"),
            ("gh_label",   "GITHUB"),
        ]
        for key, text in reset_titles:
            try:
                self[key].setText(text)
            except:
                pass

        current_title_map = {
            0: ("dev_label",  "DEVELOPER"),
            1: ("main_label", "MAIN CHANNEL"),
            2: ("sup_label",  "SUPPORT GROUP"),
            3: ("feed_label", "FEEDS & STORE"),
            4: ("feed_label", "FEEDS & STORE"),
            5: ("yt_label",   "WEBSITE"),
            6: ("gh_label",   "GITHUB"),
        }

        try:
            key, text = current_title_map[self.current_index]
            self[key].setText("> " + text + " <")
        except:
            pass

        self["help"].setText("Link %d/7  |  GREEN: Copy  |  RED: Close" % (self.current_index + 1))

    def prev_link(self):
        self.current_index = (self.current_index - 1) % len(self.links)
        self._highlight_current()

    def next_link(self):
        self.current_index = (self.current_index + 1) % len(self.links)
        self._highlight_current()

    def copy_current(self):
        try:
            link = self.links[self.current_index]
            with open("/tmp/.online4techfeeds_clipboard", "w") as f:
                f.write(link)
            self.session.open(
                MessageBox,
                "Link copied!\n\n%s" % link,
                MessageBox.TYPE_INFO,
                timeout=3
            )
        except Exception as e:
            self.session.open(
                MessageBox,
                "Copy error:\n%s" % str(e),
                MessageBox.TYPE_ERROR,
                timeout=4
            )


# ============================================================
# M3U MANAGER SCREEN
# ============================================================
class Online4TechFeedsM3UManager(Screen):
    skin = '''
<screen name="Online4TechFeedsM3UManager" position="center,center" size="960,760"
        title="Online4Tech Feeds M3U Manager" flags="wfNoBorder" backgroundColor="#090f1d">

    <widget name="line_top" position="48,22" size="864,2"
            font="Regular;1" transparent="0" backgroundColor="#1e3a5f" />

    <widget name="title" position="48,36" size="864,54"
            font="Regular;34" transparent="1" foregroundColor="#f8fafc"
            halign="center" valign="center" />

    <widget name="line_title" position="48,100" size="864,2"
            font="Regular;1" transparent="0" backgroundColor="#38bdf8" />

    <widget name="status_label" position="80,124" size="240,38"
            font="Regular;22" transparent="1" foregroundColor="#94a3b8"
            halign="left" valign="center" />
    <widget name="status_value" position="340,124" size="540,38"
            font="Regular;22" transparent="1" foregroundColor="#34d399"
            halign="left" valign="center" />

    <widget name="feeds_label" position="80,170" size="240,38"
            font="Regular;22" transparent="1" foregroundColor="#94a3b8"
            halign="left" valign="center" />
    <widget name="feeds_value" position="340,170" size="540,38"
            font="Regular;22" transparent="1" foregroundColor="#f8fafc"
            halign="left" valign="center" />

    <widget name="files_label" position="80,216" size="240,38"
            font="Regular;22" transparent="1" foregroundColor="#94a3b8"
            halign="left" valign="center" />
    <widget name="files_value" position="340,216" size="540,38"
            font="Regular;22" transparent="1" foregroundColor="#38bdf8"
            halign="left" valign="center" />

    <widget name="lastfile_label" position="80,262" size="240,38"
            font="Regular;22" transparent="1" foregroundColor="#94a3b8"
            halign="left" valign="center" />
    <widget name="lastfile_value" position="340,262" size="540,38"
            font="Regular;20" transparent="1" foregroundColor="#fbbf24"
            halign="left" valign="center" />

    <widget name="age_label" position="80,308" size="240,38"
            font="Regular;22" transparent="1" foregroundColor="#94a3b8"
            halign="left" valign="center" />
    <widget name="age_value" position="340,308" size="540,38"
            font="Regular;20" transparent="1" foregroundColor="#cbd5e1"
            halign="left" valign="center" />

    <widget name="line_info_bot" position="48,360" size="864,1"
            font="Regular;1" transparent="0" backgroundColor="#1e293b" />

    <widget name="desc_title" position="48,376" size="864,38"
            font="Regular;23" transparent="1" foregroundColor="#f1f5f9"
            halign="center" valign="center" />

    <widget name="desc_green" position="80,424" size="800,36"
            font="Regular;20" transparent="1" foregroundColor="#34d399"
            halign="left" valign="center" />
    <widget name="desc_yellow" position="80,466" size="800,36"
            font="Regular;20" transparent="1" foregroundColor="#fbbf24"
            halign="left" valign="center" />
    <widget name="desc_blue" position="80,508" size="800,36"
            font="Regular;20" transparent="1" foregroundColor="#38bdf8"
            halign="left" valign="center" />
    <widget name="desc_red" position="80,550" size="800,36"
            font="Regular;20" transparent="1" foregroundColor="#f87171"
            halign="left" valign="center" />

    <widget name="line_bot" position="48,600" size="864,1"
            font="Regular;1" transparent="0" backgroundColor="#1e293b" />

    <ePixmap name="glass_m3u_green" position="110,620" size="170,60"
             pixmap="''' + plugin_dir + '''/picon/btn_glass_green.png" alphatest="blend" zPosition="0" />
    <widget name="btn_green_bg" position="110,620" size="170,60"
            font="Regular;1" transparent="1" />
    <widget name="btn_green" position="110,620" size="170,60"
            font="Regular;22" transparent="1" foregroundColor="#f8fafc"
            halign="center" valign="center" zPosition="2" />

    <ePixmap name="glass_m3u_yellow" position="300,620" size="170,60"
             pixmap="''' + plugin_dir + '''/picon/btn_glass_yellow.png" alphatest="blend" zPosition="0" />
    <widget name="btn_yellow_bg" position="300,620" size="170,60"
            font="Regular;1" transparent="1" />
    <widget name="btn_yellow" position="300,620" size="170,60"
            font="Regular;22" transparent="1" foregroundColor="#f8fafc"
            halign="center" valign="center" zPosition="2" />

    <ePixmap name="glass_m3u_blue" position="490,620" size="170,60"
             pixmap="''' + plugin_dir + '''/picon/btn_glass_blue.png" alphatest="blend" zPosition="0" />
    <widget name="btn_blue_bg" position="490,620" size="170,60"
            font="Regular;1" transparent="1" />
    <widget name="btn_blue" position="490,620" size="170,60"
            font="Regular;22" transparent="1" foregroundColor="#f8fafc"
            halign="center" valign="center" zPosition="2" />

    <ePixmap name="glass_m3u_red" position="680,620" size="170,60"
             pixmap="''' + plugin_dir + '''/picon/btn_glass_red.png" alphatest="blend" zPosition="0" />
    <widget name="btn_red_bg" position="680,620" size="170,60"
            font="Regular;1" transparent="1" />
    <widget name="btn_red" position="680,620" size="170,60"
            font="Regular;22" transparent="1" foregroundColor="#f8fafc"
            halign="center" valign="center" zPosition="2" />

    <widget name="files_list" position="48,695" size="864,50"
            font="Regular;18" transparent="1" foregroundColor="#64748b"
            halign="center" valign="center" />

</screen>'''
    
    def __init__(self, session, parent=None):
        Screen.__init__(self, session)
        self.session = session
        self.parent = parent
        
        try:
            if check_and_auto_cleanup():
                log_debug("Auto-cleanup done at M3U Manager open")
        except Exception as e:
            log_debug("auto-cleanup error: %s" % str(e))
        
        self["line_top"] = Label("")
        self["title"] = Label("Online4Tech Feeds M3U Manager")
        self["line_title"] = Label("")
        
        self["status_label"] = Label("Status:")
        self["status_value"] = Label("")
        self["feeds_label"] = Label("Feeds:")
        self["feeds_value"] = Label("")
        self["files_label"] = Label("Files:")
        self["files_value"] = Label("")
        self["lastfile_label"] = Label("Last File:")
        self["lastfile_value"] = Label("")
        self["age_label"] = Label("Age:")
        self["age_value"] = Label("")
        
        self["line_info_bot"] = Label("")
        self["desc_title"] = Label("Select an action:")
        self["desc_green"] = Label("")
        self["desc_yellow"] = Label("")
        self["desc_blue"] = Label("")
        self["desc_red"] = Label("")
        self["line_bot"] = Label("")
        
        self["btn_green_bg"] = Label("")
        self["btn_green"] = Label("")
        self["btn_yellow_bg"] = Label("")
        self["btn_yellow"] = Label("")
        self["btn_blue_bg"] = Label("")
        self["btn_blue"] = Label("")
        self["btn_red_bg"] = Label("")
        self["btn_red"] = Label("")
        
        self["files_list"] = Label("")
        
        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions"],
            {
                "green": self._rebuild_m3u,
                "yellow": self._view_m3u,
                "blue": self._delete_m3u,
                "red": self.close,
                "cancel": self.close,
            },
            -1
        )
        
        self._refresh_status()
    
    def _refresh_status(self):
        try:
            self.has_services = os.path.exists(_get_services_path())
            
            self.feeds_count = count_services()
            
            all_files = get_all_m3u_files()
            self.files_count = len(all_files)
            self.has_m3u = self.files_count > 0            
            self.file_size = 0
            self.file_mtime = "-"
            self.last_filename = "-"
            
            if self.has_m3u:
                try:
                    last_file = all_files[0]
                    self.file_size = os.path.getsize(last_file)
                    mtime = datetime.fromtimestamp(os.path.getmtime(last_file))
                    self.file_mtime = mtime.strftime("%Y-%m-%d %H:%M:%S")
                    self.last_filename = os.path.basename(last_file)
                except:
                    pass
            
            if self.has_m3u:
                self["status_value"].setText("Files exist")
                try:
                    self["status_value"].instance.setForegroundColor(gRGB(0x34d399))
                except:
                    pass
            else:
                self["status_value"].setText("No M3U files")
                try:
                    self["status_value"].instance.setForegroundColor(gRGB(0xf87171))
                except:
                    pass
            
            self["feeds_value"].setText(str(self.feeds_count))
            self["files_value"].setText(str(self.files_count))
            self["lastfile_value"].setText(self.last_filename)
            
            if self.has_services:
                age_hours = get_json_age_hours()
                if age_hours < 1:
                    age_str = "%.0f min" % (age_hours * 60)
                else:
                    age_str = "%.1f hours" % age_hours
                self["age_value"].setText(age_str)
            else:
                self["age_value"].setText("-")
            
            self["btn_green"].setText("REBUILD")
            self["btn_yellow"].setText("VIEW")
            self["btn_blue"].setText("DELETE ALL")
            self["btn_red"].setText("CLOSE")
            
            self["desc_green"].setText(
                "GREEN:  Create new M3U (timestamped)")
            self["desc_yellow"].setText(
                "YELLOW: View latest M3U content")
            self["desc_blue"].setText(
                "BLUE:   Delete ALL (M3U + services.json)")
            self["desc_red"].setText(
                "RED:    Close (no change)")
            
            if all_files:
                if len(all_files) <= 3:
                    names = [os.path.basename(f) for f in all_files]
                    self["files_list"].setText("Files: " + " | ".join(names))
                else:
                    names = [os.path.basename(f) for f in all_files[:3]]
                    self["files_list"].setText(
                        "Files: " + " | ".join(names) + " ... (+%d more)" % (len(all_files) - 3))
            else:
                self["files_list"].setText("")
            
        except Exception as e:
            log_debug("_refresh_status error: %s" % str(e))
    
    def _rebuild_m3u(self):
        log_debug("=== M3U Rebuild (timestamped) ===")
        
        if not self.has_services:
            self.session.open(
                MessageBox,
                "No searched feeds!\n\n"
                "First search feeds using SCAN button\n"
                "in the main plugin.",
                MessageBox.TYPE_ERROR,
                timeout=5
            )
            return
        
        try:
            m3u_dir = _get_m3u_dir()
            with open(_get_services_path(), "r") as f:
                services = json.load(f)
            
            if not services:
                self.session.open(MessageBox, "No services found",
                                  MessageBox.TYPE_ERROR, timeout=5)
                return
            
            if not os.path.exists(m3u_dir):
                os.makedirs(m3u_dir)
            
            receiver_ip = self._get_receiver_ip()
            log_debug("receiver_ip = %s" % receiver_ip)
            
            new_path = get_timestamped_m3u_path()
            log_debug("New M3U path: %s" % new_path)
            
            count = 0
            with open(new_path, "w") as f:
                f.write("#EXTM3U\n")
                f.write("# Online4Tech Feeds\n")
                f.write("# Date: %s\n" % datetime.now())
                f.write("# Telegram: https://t.me/Online4tech\n\n")
                
                for key, data in services.items():
                    service_ref = data.get("service_ref", "")
                    if not service_ref:
                        log_debug("SKIP: no service_ref for %s" % key)
                        continue
                    
                    encoded_ref = quote(str(service_ref), safe='')
                    
                    stream_url = "http://%s:8001/%s" % (receiver_ip, encoded_ref)
                    
                    feed_name = (data.get("display_name", "").strip() or 
                                 data.get("feed_id", "").strip() or 
                                 data.get("name", key))
                    feed_name = str(feed_name).strip()
                    
                    f.write('#EXTINF:-1 group-title="Online4Tech Feeds",%s\n' % feed_name)
                    f.write("#EXTVLCOPT:http-reconnect=true\n")
                    f.write("#EXTVLCOPT:network-caching=1000\n")
                    f.write("%s\n\n" % stream_url)
                    count += 1
                    log_debug("M3U entry %d: %s -> %s" % (count, feed_name, stream_url))
            
            try:
                with open(LAST_M3U_FILE, "w") as f:
                    f.write(new_path)
            except:
                pass
            
            cleanup_old_m3u_files(keep=3)
            
            log_debug("M3U created: %d feeds -> %s" % (count, new_path))
            
            self._refresh_status()
            
            filename = os.path.basename(new_path)
            
            self.session.open(
                MessageBox,
                "M3U Created!\n\n"
                "File:\n%s\n\n"
                "Feeds: %d\n"
                "Folder: %s\n\n"
                "In AJ Panel:\n"
                "1. Delete Cache\n"
                "2. Import the new file\n\n"
                "Old files auto-cleaned (keep 3)" % (
                    filename, count, m3u_dir
                ),
                MessageBox.TYPE_INFO,
                timeout=15
            )
            
        except Exception as e:
            log_debug("_rebuild_m3u error: %s" % str(e))
            import traceback
            log_debug(traceback.format_exc())
            self.session.open(
                MessageBox,
                "Error: %s" % str(e),
                MessageBox.TYPE_ERROR,
                timeout=8
            )
    
    def _get_receiver_ip(self):
        try:
            import socket
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except:
            try:
                with open("/etc/enigma2/settings", "r") as f:
                    for line in f:
                        if line.startswith("config.network.ip"):
                            return line.split("=")[1].strip()
            except:
                pass
            return "127.0.0.1"
    
    def _view_m3u(self):
        log_debug("=== M3U View ===")
        
        if not self.has_m3u:
            self.session.open(
                MessageBox,
                "No M3U file found!\n\n"
                "Press GREEN to create one first.",
                MessageBox.TYPE_ERROR,
                timeout=5
            )
            return
        
        try:
            last_path = get_last_m3u_path()
            
            if not last_path:
                all_files = get_all_m3u_files()
                if all_files:
                    last_path = all_files[0]
            
            if not last_path or not os.path.exists(last_path):
                self.session.open(
                    MessageBox,
                    "No M3U file found",
                    MessageBox.TYPE_ERROR,
                    timeout=5
                )
                return
            
            with open(last_path, "r") as f:
                content = f.read()
            
            filename = os.path.basename(last_path)
            
            if len(content) > 1500:
                content = content[:1500] + "\n\n... (truncated)"
            
            self.session.open(
                MessageBox,
                "File: %s\n\n%s" % (filename, content),
                MessageBox.TYPE_INFO,
                timeout=25
            )
        except Exception as e:
            log_debug("_view_m3u error: %s" % str(e))
    
    def _delete_m3u(self):
        log_debug("=== M3U Delete All ===")
        
        all_files = get_all_m3u_files()
        count = len(all_files)
        
        has_services = os.path.exists(_get_services_path())
        feeds_count = count_services()
        
        if count == 0 and not has_services:
            self.session.open(
                MessageBox,
                "Nothing to delete!\n\n"
                "No M3U files and no feeds list.",
                MessageBox.TYPE_INFO,
                timeout=5
            )
            return
        
        self.session.openWithCallback(
            self._delete_m3u_confirm,
            MessageBox,
            "Delete ALL M3U files + Feeds list?\n\n"
            "Folder: %s\n\n"
            "M3U files: %d\n"
            "Feeds list: %d entries\n\n"
            "This will reset ALL counters to 0\n"
            "and delete the services.json file.\n\n"
            "This cannot be undone!" % (
                _get_m3u_dir(), count, feeds_count
            ),
            MessageBox.TYPE_YESNO
        )
    
    def _delete_m3u_confirm(self, answer):
        if not answer:
            log_debug("Delete cancelled")
            return
        
        try:
            deleted_m3u = 0
            deleted_other = 0
            
            all_files = get_all_m3u_files()
            for f in all_files:
                try:
                    os.remove(f)
                    log_debug("M3U deleted: %s" % f)
                    deleted_m3u += 1
                except:
                    pass
            
            try:
                if os.path.exists(LAST_M3U_FILE):
                    os.remove(LAST_M3U_FILE)
                    deleted_other += 1
            except:
                pass
            
            try:
                m3u_default = os.path.join(_get_m3u_dir(), "Online4TechFeeds_M3U.m3u")
                if os.path.exists(m3u_default):
                    os.remove(m3u_default)
                    deleted_other += 1
            except:
                pass
            
            try:
                sp = _get_services_path()
                if os.path.exists(sp):
                    os.remove(sp)
                    log_debug("SERVICES_PATH deleted: %s" % sp)
                    deleted_other += 1
            except Exception as e:
                log_debug("delete SERVICES_PATH error: %s" % str(e))
            
            total = deleted_m3u + deleted_other
            
            if total > 0:
                self._refresh_status()
                
                self.session.open(
                    MessageBox,
                    "Deleted:\n"
                    "  M3U files: %d\n"
                    "  Other files: %d\n\n"
                    "All counters reset to 0.\n\n"
                    "Now you can search feeds again." % (
                        deleted_m3u, deleted_other
                    ),
                    MessageBox.TYPE_INFO,
                    timeout=6
                )
            else:
                self.session.open(
                    MessageBox,
                    "No files were deleted",
                    MessageBox.TYPE_ERROR,
                    timeout=5
                )
        except Exception as e:
            log_debug("_delete_m3u_confirm error: %s" % str(e))
            self.session.open(
                MessageBox,
                "Error: %s" % str(e),
                MessageBox.TYPE_ERROR,
                timeout=8
            )


# ============================================================
# SCREEN 1 - ONLINE4TECHFEEDS LIST v1.0.12
# ============================================================
# ============================================================
# Options menu (single screen, panel info inside the same box)
# ============================================================
PANEL_PORT = 8776


class Online4TechFeedsOptionsBox(Screen):
    def __init__(self, session, title="Online4Tech Feeds Options", list=None, **kwargs):
        f = 1.0 if FULLHD else 0.667

        def sc(n):
            return max(1, int(round(n * f)))

        def lab(name, x, y, w, h, font, color="#ffffff", halign="left",
                bg=None):
            if bg:
                trans = '0" backgroundColor="%s' % bg
            else:
                trans = '1'
            return ('<widget name="%s" position="%d,%d" size="%d,%d" '
                    'font="Regular;%d" transparent="%s" foregroundColor="%s" '
                    'halign="%s" valign="center" />') % (
                        name, sc(x), sc(y), sc(w), sc(h), sc(font), trans,
                        color, halign)

        parts = [
            '<screen name="Online4TechFeedsOptionsBox" position="center,center" '
            'size="%d,%d" title="Online4Tech Feeds Options" flags="wfNoBorder" '
            'backgroundColor="#1e2d45">' % (sc(945), sc(840)),
            # inner glass card area
            '<widget name="pb_bg" position="%d,%d" size="%d,%d" '
            'font="Regular;1" transparent="0" backgroundColor="#090f1d" />'
            % (sc(3), sc(3), sc(939), sc(834)),
            '<widget name="pb_listbg" position="%d,%d" size="%d,%d" '
            'font="Regular;1" transparent="0" backgroundColor="#0e1729" />'
            % (sc(23), sc(75), sc(899), sc(745)),
            lab("pb_head", 28, 18, 800, 52, 34, "#f8fafc"),
            '<widget name="list" position="%d,%d" size="%d,%d" '
            'itemHeight="%d" font="Regular;%d" scrollbarMode="showOnDemand" '
            'transparent="1" foregroundColor="#e2e8f0" '
            'backgroundColorSelected="#163b6b" '
            'foregroundColorSelected="#ffffff" />'
            % (sc(43), sc(80), sc(860), sc(435), sc(53), sc(30)),
            # panel info
            '<widget name="pb_line" position="%d,%d" size="%d,%d" '
            'font="Regular;1" transparent="0" backgroundColor="#1e3a5f" />'
            % (sc(43), sc(536), sc(860), max(2, sc(2))),
            lab("pb_title", 23, 550, 899, 44, 30, "#f8fafc", "center"),
            lab("pb_dev", 23, 594, 899, 30, 22, "#94a3b8", "center"),
            lab("pb_join", 23, 628, 440, 30, 22, "#94a3b8", "right"),
            lab("pb_link", 473, 628, 440, 30, 22, "#38bdf8", "left"),
            '<widget name="pb_web_border" position="%d,%d" size="%d,%d" '
            'font="Regular;1" transparent="0" backgroundColor="#2563eb" />'
            % (sc(190), sc(678), sc(566), sc(48)),
            lab("pb_web", 191, 679, 564, 46, 24, "#7dd3fc", "center",
                bg="#0c1a30"),
            lab("pb_keys", 23, 776, 899, 36, 19, "#64748b", "right"),
            '</screen>',
        ]
        self.skin = "".join(parts)
        Screen.__init__(self, session)

        self["pb_bg"] = Label("")
        self["pb_listbg"] = Label("")
        self["pb_head"] = Label(title)
        self["pb_line"] = Label("")
        self["pb_title"] = Label("Online4Tech Feeds Panel")
        self["pb_dev"] = Label("Developed by Online4Tech — أحمد رميح")
        self["pb_join"] = Label("Join our Telegram Channel:")
        self["pb_link"] = Label("https://t.me/Online4tech")
        self["pb_web_border"] = Label("")
        self["pb_web"] = Label("Web Access: http://Your Receiver Ip:%d" % PANEL_PORT)
        self["pb_keys"] = Label("OK: Select    EXIT: Close")

        self.pb_items = list or []
        from Components.MenuList import MenuList
        from Components.MultiContent import MultiContentEntryText
        from enigma import (eListboxPythonMultiContent, gFont,
                            RT_HALIGN_LEFT, RT_HALIGN_CENTER, RT_VALIGN_CENTER)
        ih = sc(53)
        entries = []
        for i, it in enumerate(self.pb_items):
            entries.append([
                it,
                MultiContentEntryText(
                    pos=(sc(14), 0), size=(sc(50), ih), font=0,
                    flags=RT_HALIGN_CENTER | RT_VALIGN_CENTER,
                    text=str(i + 1), color=0xf5a623),
                MultiContentEntryText(
                    pos=(sc(80), 0), size=(sc(760), ih), font=0,
                    flags=RT_HALIGN_LEFT | RT_VALIGN_CENTER,
                    text=it[0]),
            ])
        menulist = MenuList(entries, content=eListboxPythonMultiContent)
        try:
            menulist.l.setFont(0, gFont("Regular", sc(34)))
            menulist.l.setItemHeight(ih)
        except AttributeError:
            # .l exists on the receiver; the offline mock has no .l.
            pass
        self["list"] = menulist

        self["actions"] = ActionMap(
            ["OkCancelActions", "DirectionActions", "NumberActions"],
            {
                "ok": self.okPressed,
                "cancel": self.cancelPressed,
                "up": self["list"].up,
                "down": self["list"].down,
                "1": lambda: self.numberPressed(0),
                "2": lambda: self.numberPressed(1),
                "3": lambda: self.numberPressed(2),
                "4": lambda: self.numberPressed(3),
                "5": lambda: self.numberPressed(4),
                "6": lambda: self.numberPressed(5),
                "7": lambda: self.numberPressed(6),
                "8": lambda: self.numberPressed(7),
                "9": lambda: self.numberPressed(8),
            }, -1)

    def okPressed(self):
        idx = self["list"].getSelectionIndex()
        if 0 <= idx < len(self.pb_items):
            self.close(self.pb_items[idx])
        else:
            self.close(None)

    def numberPressed(self, idx):
        if 0 <= idx < len(self.pb_items):
            self.close(self.pb_items[idx])

    def cancelPressed(self):
        self.close(None)


class Online4TechFeedsList(Screen):
    PLUGIN_VERSION = "1.0.26"

    skinL = '''
<screen name="Online4TechFeedsList" position="center,center" size="1920,1080" title="Online4Tech Feeds" flags="wfNoBorder" backgroundColor="#070b14">

    <!-- Background Image (Glassmorphic Main Layout) -->
    <ePixmap name="bg_main" position="0,0" size="1920,1080" pixmap="''' + plugin_dir + '''/picon/bg_panel.png" alphatest="off" zPosition="-10" />

    <!-- Header Clock & Date -->
    <widget source="global.CurrentTime" render="Label" position="1484,24" size="188,58" font="''' + O4T_CLOCK_FONT + ''';52" transparent="1" foregroundColor="#f8fafc" halign="right" valign="center" zPosition="3" noWrap="1">
        <convert type="ClockToText">Format:%H:</convert>
    </widget>
    <widget source="global.CurrentTime" render="Label" position="1672,24" size="188,58" font="''' + O4T_CLOCK_FONT + ''';52" transparent="1" foregroundColor="#38bdf8" halign="left" valign="center" zPosition="3" noWrap="1">
        <convert type="ClockToText">Format:%M</convert>
    </widget>
    <widget source="global.CurrentTime" render="Label" position="1484,78" size="376,28" font="Regular;19" transparent="1" foregroundColor="#94a3b8" halign="center" valign="center" zPosition="3">
        <convert type="ClockToText">Format:%A, %d %B %Y</convert>
    </widget>

    <!-- Logo & Version Pill -->
    <ePixmap name="title_logo" position="60,26" size="320,80" pixmap="''' + plugin_dir + '''/picon/Online4TechFeeds_logo.png" alphatest="on" zPosition="1" />
    <widget name="version_label" position="414,44" size="284,44" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#7dd3fc" halign="center" valign="center" zPosition="2" />

    <!-- New-feed popup (non-blocking frosted glass toast) -->
    <widget name="newfeed_border" position="668,26" size="560,64" font="Regular;1" transparent="0" backgroundColor="#38bdf8" zPosition="40" />
    <widget name="newfeed_fill" position="670,28" size="556,60" font="Regular;1" transparent="0" backgroundColor="#0d1b33" zPosition="41" />
    <widget name="newfeed_sat" position="680,28" size="280,60" font="''' + O4T_CLOCK_FONT + ''';26" transparent="1" foregroundColor="#f8fafc" halign="right" valign="center" zPosition="42" />
    <widget name="newfeed_tag" position="968,28" size="248,60" font="''' + O4T_CLOCK_FONT + ''';26" transparent="1" foregroundColor="#34d399" halign="left" valign="center" zPosition="42" />

    <!-- Left Panel (Feed List Card Header) -->
    <widget name="list_header" position="72,142" size="170,40" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#f1f5f9" halign="left" valign="center" zPosition="2" />
    <widget name="feed_count" position="248,142" size="165,40" font="''' + O4T_CLOCK_FONT + ''';20" transparent="1" foregroundColor="#38bdf8" halign="left" valign="center" zPosition="2" />
    <widget name="header_text" position="420,142" size="444,40" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#94a3b8" halign="right" valign="center" zPosition="2" />

    <!-- Selected row glass highlight (moves with selection) -->
    <widget name="sel_frame" position="62,198" size="812,56" font="Regular;1" transparent="0" backgroundColor="#38bdf8" zPosition="-3" />
    <widget name="sel_fill" position="64,200" size="808,52" font="Regular;1" transparent="0" backgroundColor="#122b4d" zPosition="-2" />

    <!-- Row 1 -->
    <widget name="feed_num_1" position="72,196" size="68,58" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#94a3b8" halign="left" valign="center" zPosition="1" />
    <widget name="feed_sat_1" position="142,196" size="138,58" font="''' + O4T_CLOCK_FONT + ''';26" transparent="1" foregroundColor="#38bdf8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_type_1" position="284,196" size="68,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#94a3b8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_freq_1" position="358,196" size="176,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#cbd5e1" halign="left" valign="center" zPosition="1" />
    <widget name="feed_id_1" position="538,196" size="286,58" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#34d399" halign="center" valign="center" zPosition="1" />
    <widget name="feed_chk_1" position="832,211" size="28,28" alphatest="blend" zPosition="2" />

    <!-- Row 2 -->
    <widget name="feed_num_2" position="72,256" size="68,58" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#94a3b8" halign="left" valign="center" zPosition="1" />
    <widget name="feed_sat_2" position="142,256" size="138,58" font="''' + O4T_CLOCK_FONT + ''';26" transparent="1" foregroundColor="#38bdf8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_type_2" position="284,256" size="68,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#94a3b8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_freq_2" position="358,256" size="176,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#cbd5e1" halign="left" valign="center" zPosition="1" />
    <widget name="feed_id_2" position="538,256" size="286,58" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#34d399" halign="center" valign="center" zPosition="1" />
    <widget name="feed_chk_2" position="832,271" size="28,28" alphatest="blend" zPosition="2" />

    <!-- Row 3 -->
    <widget name="feed_num_3" position="72,316" size="68,58" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#94a3b8" halign="left" valign="center" zPosition="1" />
    <widget name="feed_sat_3" position="142,316" size="138,58" font="''' + O4T_CLOCK_FONT + ''';26" transparent="1" foregroundColor="#38bdf8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_type_3" position="284,316" size="68,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#94a3b8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_freq_3" position="358,316" size="176,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#cbd5e1" halign="left" valign="center" zPosition="1" />
    <widget name="feed_id_3" position="538,316" size="286,58" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#34d399" halign="center" valign="center" zPosition="1" />
    <widget name="feed_chk_3" position="832,331" size="28,28" alphatest="blend" zPosition="2" />

    <!-- Row 4 -->
    <widget name="feed_num_4" position="72,376" size="68,58" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#94a3b8" halign="left" valign="center" zPosition="1" />
    <widget name="feed_sat_4" position="142,376" size="138,58" font="''' + O4T_CLOCK_FONT + ''';26" transparent="1" foregroundColor="#38bdf8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_type_4" position="284,376" size="68,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#94a3b8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_freq_4" position="358,376" size="176,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#cbd5e1" halign="left" valign="center" zPosition="1" />
    <widget name="feed_id_4" position="538,376" size="286,58" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#34d399" halign="center" valign="center" zPosition="1" />
    <widget name="feed_chk_4" position="832,391" size="28,28" alphatest="blend" zPosition="2" />

    <!-- Row 5 -->
    <widget name="feed_num_5" position="72,436" size="68,58" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#94a3b8" halign="left" valign="center" zPosition="1" />
    <widget name="feed_sat_5" position="142,436" size="138,58" font="''' + O4T_CLOCK_FONT + ''';26" transparent="1" foregroundColor="#38bdf8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_type_5" position="284,436" size="68,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#94a3b8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_freq_5" position="358,436" size="176,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#cbd5e1" halign="left" valign="center" zPosition="1" />
    <widget name="feed_id_5" position="538,436" size="286,58" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#34d399" halign="center" valign="center" zPosition="1" />
    <widget name="feed_chk_5" position="832,451" size="28,28" alphatest="blend" zPosition="2" />

    <!-- Row 6 -->
    <widget name="feed_num_6" position="72,496" size="68,58" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#94a3b8" halign="left" valign="center" zPosition="1" />
    <widget name="feed_sat_6" position="142,496" size="138,58" font="''' + O4T_CLOCK_FONT + ''';26" transparent="1" foregroundColor="#38bdf8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_type_6" position="284,496" size="68,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#94a3b8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_freq_6" position="358,496" size="176,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#cbd5e1" halign="left" valign="center" zPosition="1" />
    <widget name="feed_id_6" position="538,496" size="286,58" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#34d399" halign="center" valign="center" zPosition="1" />
    <widget name="feed_chk_6" position="832,511" size="28,28" alphatest="blend" zPosition="2" />

    <!-- Row 7 -->
    <widget name="feed_num_7" position="72,556" size="68,58" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#94a3b8" halign="left" valign="center" zPosition="1" />
    <widget name="feed_sat_7" position="142,556" size="138,58" font="''' + O4T_CLOCK_FONT + ''';26" transparent="1" foregroundColor="#38bdf8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_type_7" position="284,556" size="68,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#94a3b8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_freq_7" position="358,556" size="176,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#cbd5e1" halign="left" valign="center" zPosition="1" />
    <widget name="feed_id_7" position="538,556" size="286,58" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#34d399" halign="center" valign="center" zPosition="1" />
    <widget name="feed_chk_7" position="832,571" size="28,28" alphatest="blend" zPosition="2" />

    <!-- Row 8 -->
    <widget name="feed_num_8" position="72,616" size="68,58" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#94a3b8" halign="left" valign="center" zPosition="1" />
    <widget name="feed_sat_8" position="142,616" size="138,58" font="''' + O4T_CLOCK_FONT + ''';26" transparent="1" foregroundColor="#38bdf8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_type_8" position="284,616" size="68,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#94a3b8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_freq_8" position="358,616" size="176,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#cbd5e1" halign="left" valign="center" zPosition="1" />
    <widget name="feed_id_8" position="538,616" size="286,58" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#34d399" halign="center" valign="center" zPosition="1" />
    <widget name="feed_chk_8" position="832,631" size="28,28" alphatest="blend" zPosition="2" />

    <!-- Row 9 -->
    <widget name="feed_num_9" position="72,676" size="68,58" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#94a3b8" halign="left" valign="center" zPosition="1" />
    <widget name="feed_sat_9" position="142,676" size="138,58" font="''' + O4T_CLOCK_FONT + ''';26" transparent="1" foregroundColor="#38bdf8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_type_9" position="284,676" size="68,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#94a3b8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_freq_9" position="358,676" size="176,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#cbd5e1" halign="left" valign="center" zPosition="1" />
    <widget name="feed_id_9" position="538,676" size="286,58" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#34d399" halign="center" valign="center" zPosition="1" />
    <widget name="feed_chk_9" position="832,691" size="28,28" alphatest="blend" zPosition="2" />

    <!-- Row 10 -->
    <widget name="feed_num_10" position="72,736" size="68,58" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#94a3b8" halign="left" valign="center" zPosition="1" />
    <widget name="feed_sat_10" position="142,736" size="138,58" font="''' + O4T_CLOCK_FONT + ''';26" transparent="1" foregroundColor="#38bdf8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_type_10" position="284,736" size="68,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#94a3b8" halign="center" valign="center" zPosition="1" />
    <widget name="feed_freq_10" position="358,736" size="176,58" font="''' + O4T_CLOCK_FONT + ''';19" transparent="1" foregroundColor="#cbd5e1" halign="left" valign="center" zPosition="1" />
    <widget name="feed_id_10" position="538,736" size="286,58" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#34d399" halign="center" valign="center" zPosition="1" />
    <widget name="feed_chk_10" position="832,751" size="28,28" alphatest="blend" zPosition="2" />

    <!-- Page Counter -->
    <widget name="page_counter" position="72,802" size="792,42" font="''' + O4T_CLOCK_FONT + ''';24" transparent="1" foregroundColor="#94a3b8" halign="center" valign="center" zPosition="2" />

    <!-- Bottom Glassmorphic Buttons (backgrounds rendered in bg_panel.png) -->
    <widget name="btn_red_bg" position="48,874" size="156,58" font="Regular;1" transparent="1" />
    <widget name="key_red" position="48,874" size="156,58" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#f8fafc" halign="center" valign="center" zPosition="2" />

    <widget name="btn_green_bg" position="219,874" size="156,58" font="Regular;1" transparent="1" />
    <widget name="key_green" position="219,874" size="156,58" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#f8fafc" halign="center" valign="center" zPosition="2" />

    <widget name="btn_yellow_bg" position="390,874" size="156,58" font="Regular;1" transparent="1" />
    <widget name="key_yellow" position="390,874" size="156,58" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#f8fafc" halign="center" valign="center" zPosition="2" />

    <widget name="btn_blue_bg" position="561,874" size="156,58" font="Regular;1" transparent="1" />
    <widget name="key_blue" position="561,874" size="156,58" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#f8fafc" halign="center" valign="center" zPosition="2" />

    <widget name="btn_m3u_bg" position="732,874" size="156,58" font="Regular;1" transparent="1" />
    <widget name="key_m3u" position="732,874" size="156,58" font="''' + O4T_CLOCK_FONT + ''';22" transparent="1" foregroundColor="#f8fafc" halign="center" valign="center" zPosition="2" />

    <!-- Right Panel: Video PiG Preview (16:9 inside glass bezel) -->
    <widget source="session.VideoPicture" render="Pig" position="962,142" size="864,486" zPosition="30" backgroundColor="transparent" />

    <!-- Legacy border widgets kept transparent for compatibility -->
    <widget name="preview_border_top" position="962,142" size="864,1" font="Regular;1" transparent="1" zPosition="31" />
    <widget name="preview_border_bot" position="962,627" size="864,1" font="Regular;1" transparent="1" zPosition="31" />
    <widget name="preview_border_left" position="962,142" size="1,486" font="Regular;1" transparent="1" zPosition="31" />
    <widget name="preview_border_right" position="1825,142" size="1,486" font="Regular;1" transparent="1" zPosition="31" />

    <!-- Feed Details Glass Card Text -->
    <widget name="label_category" position="944,672" size="900,40" font="Regular;22" transparent="1" foregroundColor="#38bdf8" halign="center" valign="center" zPosition="2" />
    <widget name="label_satellite" position="944,728" size="900,38" font="''' + O4T_CLOCK_FONT + ''';28" transparent="1" foregroundColor="#f8fafc" halign="center" valign="center" zPosition="2" />
    <widget name="label_frequency" position="944,770" size="900,36" font="''' + O4T_CLOCK_FONT + ''';25" transparent="1" foregroundColor="#cbd5e1" halign="center" valign="center" zPosition="2" />
    <widget name="label_id" position="944,810" size="900,36" font="''' + O4T_CLOCK_FONT + ''';25" transparent="1" foregroundColor="#34d399" halign="center" valign="center" zPosition="2" />
    <widget name="label_cw" position="944,850" size="900,36" font="''' + O4T_CLOCK_FONT + ''';24" transparent="1" foregroundColor="#fbbf24" halign="center" valign="center" zPosition="2" />
    <widget name="label_datetime" position="944,892" size="900,28" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#64748b" halign="center" valign="center" zPosition="2" />

    <!-- Channels / Info Footer Glass Bar -->
    <widget name="cb_border" position="916,954" size="956,76" font="Regular;1" transparent="1" zPosition="-3" />
    <widget name="cb_fill" position="918,956" size="952,72" font="Regular;1" transparent="1" zPosition="-2" />
    <widget name="cb_l1a" position="936,960" size="456,22" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#94a3b8" halign="left" valign="center" zPosition="2" />
    <widget name="cb_l1b" position="1396,960" size="456,22" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#38bdf8" halign="right" valign="center" zPosition="2" />
    <widget name="cb_l2a" position="936,982" size="456,22" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#94a3b8" halign="left" valign="center" zPosition="2" />
    <widget name="cb_l2b" position="1396,982" size="456,22" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#94a3b8" halign="right" valign="center" zPosition="2" />
    <widget name="cb_l3a" position="936,1004" size="456,22" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#64748b" halign="left" valign="center" zPosition="2" />
    <widget name="cb_l3b" position="1396,1004" size="456,22" font="''' + O4T_CLOCK_FONT + ''';18" transparent="1" foregroundColor="#64748b" halign="right" valign="center" zPosition="2" />

    <!-- Navigation Help -->
    <widget name="nav_help" position="48,966" size="840,42" font="Regular;18" transparent="1" foregroundColor="#64748b" halign="center" valign="center" zPosition="2" />

</screen>'''

    # Class-level alias so the skin XML is visible to the offline test
    # harness (it reads cls.skin); __init__ still sets self.skin.
    skin = skinL

    def __init__(self, session):
        Screen.__init__(self, session)
        self.session = session
        self.skin = self.skinL

        global _online4techfeeds_list_instance
        _online4techfeeds_list_instance = self

        self.allfeeds = []
        self.current_index = 0
        self.page_start = 0
        self.feeds_per_page = 10

        self["myActionsMap"] = ActionMap(
            ["DirectionActions", "ColorActions", "OkCancelActions",
             "MenuActions"],
            {
                "up": self.keyUp,
                "down": self.keyDown,
                "left": self.keyLeft,
                "right": self.keyRight,
                "ok": self.feedopenfast,
                "green": self.feedscanall,
                "blue": self.clear_keys,
                "yellow": self.update_plugin,
                "red": self.cancel,
                "cancel": self.cancel,
                "menu": self.open_menu,
            },
            -1
        )

        self["list_header"] = Label("FEED LIST")
        self["feed_count"] = Label("")
        self["header_text"] = Label("Online4Tech Feed Viewer")
        self["page_counter"] = Label("[1/1]")
        self["cb_border"] = Label("")
        self["cb_fill"] = Label("")
        self["cb_l1a"] = Label("Developer: Online4Tech — أحمد رميح")
        self["cb_l1b"] = Label("Main Channel: @Online4tech")
        self["cb_l2a"] = Label("Support: @O4TSUPPORT_BOT")
        self["cb_l2b"] = Label("Feeds: GitHub online4Tech")
        self["cb_l3a"] = Label("Version: %s" % self.PLUGIN_VERSION)
        self["cb_l3b"] = Label("GitHub: online4tech / online4Tech")
        self["version_label"] = Label("Online4Tech Feeds v%s" % self.PLUGIN_VERSION)
        self["sel_frame"] = Label("")
        self["sel_fill"] = Label("")

        for i in range(1, 11):
            self["feed_num_%d" % i] = Label("")
            self["feed_sat_%d" % i] = Label("")
            self["feed_type_%d" % i] = Label("")
            self["feed_freq_%d" % i] = Label("")
            self["feed_id_%d" % i] = Label("")
            self["feed_chk_%d" % i] = Pixmap()

        self["label_category"] = Label("")
        self["label_satellite"] = Label("")
        self["label_frequency"] = Label("")
        self["label_id"] = Label("")
        self["label_cw"] = Label("")
        self["label_datetime"] = Label("")

        self["btn_red_bg"] = Label("")
        self["btn_green_bg"] = Label("")
        self["btn_yellow_bg"] = Label("")
        self["btn_blue_bg"] = Label("")
        self["btn_m3u_bg"] = Label("")

        self["key_red"] = Label("EXIT")
        self["key_green"] = Label("SCAN")
        self["key_yellow"] = Label("Update")
        self["key_blue"] = Label("Clear")
        self["key_m3u"] = Label("M3U")

        self["nav_help"] = Label("Up/Down: Select  |  OK: Open Feed  |  GREEN: Signal Finder  |  MENU: Options")

        for line in ["preview_border_top", "preview_border_bot", "preview_border_left", "preview_border_right"]:
            self[line] = Label("")

        # v1.0.19: new-feed popup widgets (hidden until a new feed
        # arrives; see _show_newfeed_popup/_hide_newfeed_popup).
        self["newfeed_border"] = Label("")
        self["newfeed_fill"] = Label("")
        self["newfeed_sat"] = Label("")
        self["newfeed_tag"] = Label("")

        try:
            if check_and_auto_cleanup():
                log_debug("Auto-cleanup done at Online4TechFeedsList open")
        except Exception as e:
            log_debug("auto-cleanup error: %s" % str(e))

        # v1.0.13: re-assert the "Online4Tech Feeds" bouquet on
        # every open, so a scan/restart that dropped the
        # bouquets.tv registration cannot hide the favourites.
        try:
            if favorites is not None:
                favorites.rebuild_bouquet()
        except Exception as e:
            log_debug("bouquet re-assert err: %s" % str(e))

        self.onLayoutFinish.append(self._init_checked_icons)
        self.onLayoutFinish.append(self.download_feeds)

        # v1.0.14: log the chosen storage dir at start, so the
        # next receiver log proves which path was picked.
        try:
            log_debug("storage dir: %s (M3U/services/feeds)" % _get_m3u_dir())
        except Exception:
            pass

        # Background fetch state (non-blocking UI)
        self._feeds_fetch_running = False
        self._feeds_fetch_result = None
        self._feeds_poll_timer = None
        self._ver_check_running = False
        self._ver_check_result = None
        self._ver_poll_timer = None
        self._closed = False
        try:
            self.onClose.append(self._stop_all_timers)
        except Exception:
            pass

        # v1.0.14 automatic plugin updates.
        self._update_offered_version = None
        self._pending_update_version = None
        self._update_running = False
        self._update_result = None
        self._update_poll_timer = None
        self._update_check_count = 0
        self._rollback_timer = None
        # v1.0.17: the update check used to run on layoutFinish
        # (blocking GitHub fetch, up to 5 s) — it delayed the feed
        # list on every open. Defer it 3 s so the list renders
        # first; the check is silent and non-essential. The hourly
        # auto-refresh check and the manual Options check are
        # unchanged.
        self._update_check_timer = eTimer()
        try:
            self._update_check_timer.timeout.connect(self._check_plugin_update)
        except Exception:
            self._update_check_timer.callback.append(self._check_plugin_update)
        self._update_check_timer.start(3000, True)

        # v1.0.6 web player: poll the pending Watch request
        # written by the webserver (/watch?idx=N) and run the
        # fast-open on the main thread.
        self._web_watch_last_ts = 0
        self._web_watch_timer = eTimer()
        try:
            self._web_watch_timer.timeout.connect(self._check_web_watch)
        except:
            self._web_watch_timer.callback.append(self._check_web_watch)
        self._web_watch_timer.start(2000, False)

        # v1.0.7 auto-refresh + favourites state.
        # _o4tfeeds_all = the full downloaded list; allfeeds is the
        # (possibly favourites-filtered) view the screen shows.
        self._o4tfeeds_all = []
        self._o4tfeeds_new_keys = set()
        self._o4tfeeds_fav_only = False
        self._o4tfeeds_fav_keys = set()
        self._o4tfeeds_bouquet_keys = set()
        self._o4tfeeds_last_opened_feed = None
        # v1.0.18: searched keys (yellow names), first-seen times
        # (newest-first sort) and list filters (Options menu).
        self._o4tfeeds_searched_keys = set()
        self._o4tfeeds_first_seen = {}
        self._o4tfeeds_fav_sats = []
        self._o4tfeeds_feed_type = "both"
        try:
            if favorites is not None:
                self._o4tfeeds_fav_keys = favorites.load_favorite_keys()
                self._refresh_searched_keys()
                self._o4tfeeds_first_seen = favorites.load_first_seen()
                _st = favorites.load_settings()
                self._o4tfeeds_fav_sats = list(_st.get("fav_sats") or [])
                _ft = _st.get("feed_type") or "both"
                self._o4tfeeds_feed_type = (
                    _ft if _ft in ("both", "4:2:0", "4:2:2") else "both")
        except Exception:
            pass
        self._auto_refresh_timer = eTimer()
        try:
            self._auto_refresh_timer.timeout.connect(self._auto_refresh)
        except:
            self._auto_refresh_timer.callback.append(self._auto_refresh)
        self._auto_refresh_timer.start(AUTO_REFRESH_MS, False)

        # v1.0.19: new-feed popup — one 3 s toast per refresh for
        # the newest feed; a feed is never shown twice.
        self._o4tfeeds_popup_shown_keys = set()
        self._newfeed_timer = eTimer()
        try:
            self._newfeed_timer.timeout.connect(self._hide_newfeed_popup)
        except Exception:
            self._newfeed_timer.callback.append(self._hide_newfeed_popup)
        # Hidden on first paint (labels with backgroundColor would
        # otherwise show as a coloured bar before any feed arrives).
        self.onLayoutFinish.append(self._hide_newfeed_popup)

    def open_menu(self):
        log_debug("=== open_menu (MENU) ===")
        
        # v1.0.7: favourites filter toggle + Manual Scan (GREEN now
        # opens the Signal Finder; Manual Scan stays reachable here).
        fav_label = ("Favourites Only: ON" if self._o4tfeeds_fav_only
                     else "Favourites Only: OFF")
        # v1.0.18: favourite satellites + feed type (labels show the
        # current choice so the state is visible in the menu).
        sat_label = "Favorite Satellites: All"
        try:
            if self._o4tfeeds_fav_sats:
                names = [self._sat_short_name(t)
                         for t in self._o4tfeeds_fav_sats]
                sat_label = "Favorite Satellites: " + ", ".join(names)
        except Exception:
            pass
        type_label = "Feed Type: " + {
            "both": "Both", "4:2:0": "4:2:0", "4:2:2": "4:2:2",
        }.get(getattr(self, "_o4tfeeds_feed_type", "both"), "Both")
        menu_list = [
            ("Contact Us", "contact"),
            ("M3U Manager", "m3u"),
            (fav_label, "fav"),
            (sat_label, "sat"),
            (type_label, "type"),
            ("Manual Scan", "manual_scan"),
            ("Check for Plugin Update", "check_update"),
            ("Rollback to Previous Version", "rollback"),
        ]
        
        self.session.openWithCallback(
            self._menu_callback,
            Online4TechFeedsOptionsBox,
            title="Online4Tech Feeds Options",
            list=menu_list
        )

    def _menu_callback(self, answer):
        if not answer:
            log_debug("Menu cancelled")
            return
        
        try:
            choice = answer[1]
            log_debug("Menu choice: %s" % choice)
            
            if choice == "contact":
                self.session.open(Online4TechFeedsContactScreen)
            elif choice == "m3u":
                self.m3u_manager()
            elif choice == "fav":
                self._toggle_fav_filter()
            elif choice == "sat":
                self._open_sat_menu()
            elif choice == "type":
                self._open_type_menu()
            elif choice == "manual_scan":
                self._open_manual_scan()
            elif choice == "check_update":
                self._check_plugin_update(force=True)
            elif choice == "rollback":
                self._do_rollback()
        except Exception as e:
            log_debug("_menu_callback error: %s" % str(e))

    def _sat_menu_items(self):
        # v1.0.18: one item per satellite present in the full list.
        # "[x]" = shown, "[ ]" = hidden. First item clears the
        # selection (show all satellites).
        sats = self._sat_display_map()
        if not sats:
            return [("No satellites (list empty)", "none")]
        items = [("Show all satellites", "__clear__")]
        try:
            order = sorted(sats.keys(),
                           key=lambda p: int(p) if str(p).isdigit() else 99999)
        except Exception:
            order = sorted(sats.keys())
        for pos in order:
            mark = "[x]" if pos in (self._o4tfeeds_fav_sats or []) else "[ ]"
            items.append(("%s %s" % (mark, sats[pos]), pos))
        return items

    def _open_sat_menu(self):
        # v1.0.18: favourite-satellites multi-select.
        self.session.openWithCallback(
            self._sat_menu_callback,
            Online4TechFeedsOptionsBox,
            title="Favorite Satellites",
            list=self._sat_menu_items())

    def _sat_menu_callback(self, answer):
        # v1.0.18: OK toggles one satellite and re-opens the menu
        # (so several can be toggled in a row); EXIT closes the
        # menu and applies the filters.
        if not answer:
            self._apply_filters()
            return
        try:
            val = answer[1]
            if val == "none":
                return
            if val == "__clear__":
                self._o4tfeeds_fav_sats = []
            else:
                cur = list(self._o4tfeeds_fav_sats or [])
                if val in cur:
                    cur.remove(val)
                else:
                    cur.append(val)
                self._o4tfeeds_fav_sats = cur
            self._save_filter_settings()
            self.session.openWithCallback(
                self._sat_menu_callback,
                Online4TechFeedsOptionsBox,
                title="Favorite Satellites",
                list=self._sat_menu_items())
        except Exception as e:
            log_debug("sat menu err: %s" % str(e))

    def _open_type_menu(self):
        # v1.0.18: feed-type choice (4:2:0 / 4:2:2 / both).
        cur = getattr(self, "_o4tfeeds_feed_type", "both")
        items = []
        for val, label in (("both", "Both (4:2:0 + 4:2:2)"),
                           ("4:2:0", "4:2:0 only"),
                           ("4:2:2", "4:2:2 only")):
            mark = "[x]" if val == cur else "[ ]"
            items.append(("%s %s" % (mark, label), val))
        self.session.openWithCallback(
            self._type_menu_callback,
            Online4TechFeedsOptionsBox,
            title="Feed Type",
            list=items)

    def _type_menu_callback(self, answer):
        # v1.0.18: apply the chosen feed type and refresh the list.
        if not answer:
            return
        try:
            val = answer[1]
            if val in ("both", "4:2:0", "4:2:2"):
                self._o4tfeeds_feed_type = val
                self._save_filter_settings()
                self._apply_filters()
        except Exception as e:
            log_debug("type menu err: %s" % str(e))

    def m3u_manager(self):
        log_debug("=== Opening M3U Manager Screen ===")
        self.session.open(Online4TechFeedsM3UManager, parent=self)

    def download_feeds(self):
        if getattr(self, "_closed", False):
            return
        if getattr(self, "_feeds_fetch_running", False):
            log_debug("download_feeds: fetch already in progress")
            return
        try:
            log_debug("=== download_feeds START (async) ===")
            self._feeds_fetch_running = True
            self._feeds_fetch_result = None
            if not self._o4tfeeds_all:
                self["label_category"].setText(_("Downloading..."))

            t = threading.Thread(target=self._feeds_fetch_worker)
            t.daemon = True
            t.start()

            if self._feeds_poll_timer is None:
                self._feeds_poll_timer = eTimer()
                try:
                    self._feeds_poll_timer.timeout.connect(self._feeds_fetch_poll)
                except Exception:
                    self._feeds_poll_timer.callback.append(self._feeds_fetch_poll)
            self._feeds_poll_timer.start(150, False)
        except Exception as exc:
            self._feeds_fetch_running = False
            log_debug("download_feeds start error: %s" % str(exc))

    def _feeds_fetch_worker(self):
        try:
            # v1.0.15: verify=False — wrong receiver clocks break SSL
            # verification. Runs in a daemon thread so Enigma2 UI never freezes.
            response = requests.get(FEEDS_URL, timeout=15, verify=False)
            if response.status_code != 200:
                self._feeds_fetch_result = {
                    "ok": False, "status": response.status_code, "error": None
                }
            else:
                self._feeds_fetch_result = {
                    "ok": True, "text": response.text
                }
        except Exception as exc:
            self._feeds_fetch_result = {
                "ok": False, "status": None, "error": str(exc)
            }
        finally:
            self._feeds_fetch_running = False

    def _feeds_fetch_poll(self):
        if getattr(self, "_closed", False):
            try:
                if self._feeds_poll_timer is not None:
                    self._feeds_poll_timer.stop()
            except Exception:
                pass
            return
        res = getattr(self, "_feeds_fetch_result", None)
        if res is None:
            return
        try:
            if self._feeds_poll_timer is not None:
                self._feeds_poll_timer.stop()
        except Exception:
            pass
        self._feeds_fetch_result = None
        self._apply_downloaded_feeds(res)

    def _apply_downloaded_feeds(self, res):
        if getattr(self, "_closed", False):
            return
        try:
            if not res.get("ok"):
                if res.get("status") is not None:
                    self["label_category"].setText(_("Error: HTTP %s") % res["status"])
                elif res.get("error"):
                    log_debug("download error: %s" % res["error"])
                    if not self._o4tfeeds_all:
                        self["label_category"].setText(_("Download error"))
                return

            # v1.0.7: remember the previous list + the selected feed
            # so a refresh can detect NEW feeds and keep the selection.
            prev_keys = set()
            try:
                for _line in (self._o4tfeeds_all or self.allfeeds or []):
                    _k = self._feed_key_for_line(_line)
                    if _k:
                        prev_keys.add(_k)
            except Exception:
                prev_keys = set()
            prev_sel_key = None
            try:
                if self.allfeeds and 0 <= self.current_index < len(self.allfeeds):
                    prev_sel_key = self._feed_key_for_line(
                        self.allfeeds[self.current_index])
            except Exception:
                prev_sel_key = None

            content = res.get("text", "")
            raw_lines = [line.strip() for line in content.splitlines() if line.strip()]
            lines = filter_expired_feeds(raw_lines, max_age_hours=FEED_MAX_AGE_HOURS)
            if len(raw_lines) != len(lines):
                log_debug("12h expiry filter: kept %d of %d feeds" % (len(lines), len(raw_lines)))
            if not lines:
                self._o4tfeeds_all = []
                self.allfeeds = []
                self["feed_count"].setText("[0 Feeds]")
                self.update_list()
                self.update_details()
                self["label_category"].setText(_("No active feeds (last 12h)"))
                return

            # v1.0.18: sort by first-seen (when the feed entered OUR
            # list), newest first — a feed added today that carries
            # an old source dt must still come first.
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            _fs_dirty = False
            try:
                for _line in lines:
                    _k = self._feed_key_for_line(_line)
                    if _k and _k not in self._o4tfeeds_first_seen:
                        self._o4tfeeds_first_seen[_k] = now_str
                        _fs_dirty = True
                _cur_keys = set()
                for _line in lines:
                    _k = self._feed_key_for_line(_line)
                    if _k:
                        _cur_keys.add(_k)
                for _k in list(self._o4tfeeds_first_seen.keys()):
                    if _k not in _cur_keys:
                        del self._o4tfeeds_first_seen[_k]
                        _fs_dirty = True
                if _fs_dirty and favorites is not None:
                    favorites.save_first_seen(self._o4tfeeds_first_seen)
            except Exception as e:
                log_debug("first-seen record err: %s" % str(e))

            def _first_seen_key(line):
                _k = self._feed_key_for_line(line)
                _fs = ""
                try:
                    _fs = self._o4tfeeds_first_seen.get(_k, "") if _k else ""
                except Exception:
                    _fs = ""
                _parts = line.split("=")
                _dt = _parts[8].strip() if len(_parts) > 8 else ""
                if not _fs:
                    _fs = _dt
                return (_fs, _dt)

            lines.sort(key=_first_seen_key, reverse=True)
            # v1.0.7: keep the full list; allfeeds is the (possibly
            # favourites-filtered) view the list screen shows.
            self._o4tfeeds_all = lines
            # Save a copy for the web player (webserver.py reads it so
            # the web /player list matches the on-screen list, same order).
            try:
                with open(_get_feeds_file(), "w") as f:
                    f.write("\n".join(lines) + "\n")
            except Exception as exc:
                log_debug("feeds file save error: %s" % str(exc))

            # v1.0.7 new-feed detection: only when we already had a
            # list (the first load is not "new" — everything is new).
            new_keys = set()
            if prev_keys:
                try:
                    for _line in lines:
                        _k = self._feed_key_for_line(_line)
                        if _k and _k not in prev_keys:
                            new_keys.add(_k)
                except Exception:
                    new_keys = set()
            self._o4tfeeds_new_keys = new_keys

            self.allfeeds = self._o4tfeeds_filtered()
            # Restore the previous selection (by feed key) when the
            # feed is still in the list; otherwise start at the top.
            self.current_index = 0
            self.page_start = 0
            if prev_sel_key:
                try:
                    for _i, _line in enumerate(self.allfeeds):
                        if self._feed_key_for_line(_line) == prev_sel_key:
                            self.current_index = _i
                            self.page_start = (_i // self.feeds_per_page) * self.feeds_per_page
                            break
                except Exception:
                    pass
            total = len(self.allfeeds)
            self["feed_count"].setText("[%d Feeds]" % total)
            log_debug("Loaded %d feeds (%d new)" % (total, len(new_keys)))
            self.update_list()
            self.update_details()
            if new_keys:
                _newest_sat = ""
                _newest_key = ""
                try:
                    for _line in lines:
                        _k = self._feed_key_for_line(_line)
                        if _k and _k in new_keys:
                            _newest_key = _k
                            _np = [p.strip() for p in _line.split("=")]
                            _nsl = _np[3] if len(_np) > 3 else ""
                            _nfp = _np[0].split() if _np else []
                            _npos = _nfp[0] if _nfp else ""
                            if not _nsl or _nsl == "0":
                                _nsl = POSITION_FIX.get(_npos, _nsl)
                            _newest_sat = get_short_sat_name(_nsl, _npos)
                            break
                except Exception as e:
                    log_debug("newest new feed err: %s" % str(e))
                self._notify_new_feeds(len(new_keys), _newest_sat,
                                       _newest_key)
            else:
                try:
                    self["header_text"].setText("Online4Tech Feed Viewer")
                except Exception:
                    pass

        except Exception as exc:
            log_debug("apply feeds error: %s" % str(exc))

    def _feed_key_for_line(self, line):
        # v1.0.7: stable feed identity (position+freq+pol+SR+feed_id
        # or title). Same key as favorites.feed_key_from_line; a local
        # fallback keeps it working if the favorites module is absent.
        try:
            if favorites is not None:
                return favorites.feed_key_from_line(line)
        except Exception:
            pass
        try:
            parts = [p.strip() for p in str(line).split("=")]
            while len(parts) < 6:
                parts.append("")
            fp = parts[0].split()
            if len(fp) < 4:
                return ""
            fid = parts[5].strip() if len(parts) > 5 else ""
            if not fid:
                fid = parts[4].strip() if len(parts) > 4 else ""
            if "4:2" in fid or "HD" in fid or "1920" in fid:
                fid = ""
            if not fid:
                fid = parts[2].strip() if len(parts) > 2 else ""
            return "%s|%s|%s|%s|%s" % (fp[0], fp[1], fp[2], fp[3], fid)
        except Exception:
            return ""

    def _feed_position_for_line(self, line):
        # v1.0.18: orbital position token (parts[0] first field),
        # e.g. "1005" = 100.5E, "130" = 13.0E, "282" = 28.2E.
        # Used as the identity of the satellite filter.
        try:
            parts = [p.strip() for p in str(line).split("=")]
            fp = parts[0].split()
            return fp[0] if fp else ""
        except Exception:
            return ""

    def _feed_type_for_line(self, line):
        # v1.0.18: "4:2:2" or "4:2:0", from the type field
        # (parts[4]: "4.2.0 | 4:2:0", "4:2:0", "4:2:2"). Falls
        # back to the whole line when the field is missing — the
        # same rule the list tag already used.
        try:
            parts = [p.strip() for p in str(line).split("=")]
            tfield = parts[4] if len(parts) > 4 else ""
            if "4:2:2" in tfield or "4.2.2" in tfield:
                return "4:2:2"
            if tfield:
                return "4:2:0"
            if "4:2:2" in line or "4.2.2" in line:
                return "4:2:2"
            return "4:2:0"
        except Exception:
            return "4:2:0"

    def _refresh_searched_keys(self):
        # v1.0.18: searched = opened before (searched file) OR in
        # the favourites bouquet (favourites JSON / bouquet file).
        try:
            if favorites is not None:
                _fk = favorites.load_favorite_keys()
                _bk = favorites.load_bouquet_feed_keys()
                self._o4tfeeds_bouquet_keys = _bk
                self._o4tfeeds_searched_keys = (
                    favorites.load_searched_keys()
                    | _fk
                    | _bk)
        except Exception:
            pass

    def _init_checked_icons(self):
        """Load the green checkmark-in-circle icon onto rows 1..10 and hide them."""
        icon_path = os.path.join(plugin_dir, "picon", "icon_checked.png")
        for i in range(1, 11):
            w = self["feed_chk_%d" % i]
            try:
                if os.path.isfile(icon_path) and getattr(w, "instance", None) is not None:
                    w.instance.setPixmapFromFile(icon_path)
            except Exception:
                pass
            try:
                w.hide()
            except Exception:
                pass

    def _save_filter_settings(self):
        # v1.0.18: persist the satellite + type filters.
        try:
            if favorites is not None:
                favorites.save_settings({
                    "fav_sats": list(
                        getattr(self, "_o4tfeeds_fav_sats", []) or []),
                    "feed_type": (
                        getattr(self, "_o4tfeeds_feed_type", "both")
                        or "both"),
                })
        except Exception as e:
            log_debug("save filter settings err: %s" % str(e))

    def _sat_display_map(self):
        # v1.0.18: {position token: short name} for every satellite
        # in the full list, e.g. {"1005": "100.5E", "130": "13.0E"}.
        sats = {}
        try:
            for line in (self._o4tfeeds_all or []):
                pos = self._feed_position_for_line(line)
                if not pos or pos in sats:
                    continue
                parts = [p.strip() for p in str(line).split("=")]
                label = parts[3] if len(parts) > 3 else ""
                sats[pos] = get_short_sat_name(label, pos)
        except Exception:
            sats = {}
        # v1.0.18: two tokens can share one display name (a feed
        # whose label says 100.5E but whose position token is "50")
        # — suffix the token so the menu entries stay unambiguous.
        try:
            _seen = {}
            for _t, _n in sats.items():
                _seen.setdefault(_n, []).append(_t)
            for _n, _ts in _seen.items():
                if len(_ts) > 1:
                    for _t in _ts:
                        sats[_t] = "%s (%s)" % (_n, _t)
        except Exception:
            pass
        return sats

    def _sat_short_name(self, token):
        # v1.0.18: short name for one position token ("100.5E").
        try:
            return self._sat_display_map().get(token, token)
        except Exception:
            return token

    def _o4tfeeds_filtered(self):
        # v1.0.7: the list the screen shows — all feeds, or only
        # favourites when the filter is on.
        # v1.0.18: + favourite-satellites filter (only the selected
        # satellites, or all when none are selected) + feed-type
        # filter (4:2:0 / 4:2:2 / both). All three filters AND.
        try:
            lines = list(self._o4tfeeds_all or [])
            if self._o4tfeeds_fav_only:
                _fk = self._o4tfeeds_fav_keys
                lines = [l for l in lines
                         if self._feed_key_for_line(l) in _fk]
            _sats = getattr(self, "_o4tfeeds_fav_sats", None)
            if _sats:
                _sat_set = set(_sats)
                lines = [l for l in lines
                         if self._feed_position_for_line(l) in _sat_set]
            _ft = getattr(self, "_o4tfeeds_feed_type", "both")
            if _ft in ("4:2:0", "4:2:2"):
                lines = [l for l in lines
                         if self._feed_type_for_line(l) == _ft]
            return lines
        except Exception:
            pass
        return list(self._o4tfeeds_all or [])

    def _apply_filters(self):
        # v1.0.18: recompute the visible list from the current
        # filters (favourites / satellites / feed type) and refresh
        # the screen. The count display always shows the filtered
        # list length.
        try:
            self.allfeeds = self._o4tfeeds_filtered()
            self.current_index = 0
            self.page_start = 0
            total = len(self.allfeeds)
            self["feed_count"].setText("[%d Feeds]" % total)
            self.update_list()
            self.update_details()
            log_debug("filters applied: fav_only=%s sats=%s type=%s "
                      "(%d feeds)" % (
                          self._o4tfeeds_fav_only,
                          getattr(self, "_o4tfeeds_fav_sats", []),
                          getattr(self, "_o4tfeeds_feed_type", "both"),
                          total))
        except Exception as e:
            log_debug("apply filters err: %s" % str(e))

    def _toggle_fav_filter(self):
        # v1.0.7: show only favourites / show all (Options menu).
        try:
            self._o4tfeeds_fav_only = not self._o4tfeeds_fav_only
            if favorites is not None:
                self._o4tfeeds_fav_keys = favorites.load_favorite_keys()
            self._apply_filters()
            if self._o4tfeeds_fav_only:
                self["header_text"].setText("Favourites — Online4Tech Feeds")
            else:
                self["header_text"].setText("Online4Tech Feed Viewer")
            log_debug("fav filter: %s" % (
                "ON" if self._o4tfeeds_fav_only else "OFF"))
        except Exception as e:
            log_debug("fav filter err: %s" % str(e))

    def _notify_new_feeds(self, count, newest_sat="", newest_key=""):
        # v1.0.19: on-screen banner + the top-of-screen popup (3 s,
        # non-blocking). The old MessageBox popup is gone: it was a
        # modal dialog that stole focus and blocked navigation until
        # dismissed — the opposite of a toast.
        try:
            self["header_text"].setText("%d فيد جديد" % count)
        except Exception:
            pass
        try:
            self._show_newfeed_popup(newest_sat, newest_key)
        except Exception as e:
            log_debug("new-feed notify err: %s" % str(e))

    def _show_newfeed_popup(self, sat_name, feed_key):
        # v1.0.19: one 3-second toast at the top of the screen for
        # the newest feed of a refresh. The feed is marked shown
        # first, so it never pops up again — even if this screen is
        # not the active one right now. Only fires while this list
        # is the active screen; never steals focus (the popup is
        # part of this screen, not a dialog).
        try:
            if not feed_key or feed_key in self._o4tfeeds_popup_shown_keys:
                return
            self._o4tfeeds_popup_shown_keys.add(feed_key)
            try:
                top = self.session.current_dialog
            except Exception:
                top = None
            if top is not self:
                return
            try:
                self["newfeed_sat"].setText(sat_name or "")
                self["newfeed_tag"].setText("new feed")
                for _w in ("newfeed_border", "newfeed_fill",
                           "newfeed_sat", "newfeed_tag"):
                    self[_w].show()
            except Exception as e:
                log_debug("new-feed popup show err: %s" % str(e))
                return
            try:
                self._newfeed_timer.start(3000, True)
            except Exception as e:
                log_debug("new-feed popup timer err: %s" % str(e))
        except Exception as e:
            log_debug("new-feed popup err: %s" % str(e))

    def _hide_newfeed_popup(self):
        # v1.0.19: auto-dismiss the toast (3 s timer) and the
        # initial hidden state on layout finish.
        try:
            for _w in ("newfeed_border", "newfeed_fill",
                       "newfeed_sat", "newfeed_tag"):
                try:
                    self[_w].hide()
                except Exception:
                    pass
        except Exception:
            pass

    def _auto_refresh(self):
        # v1.0.7: 5-minute timer — re-download feeds.txt while the
        # plugin is open. download_feeds() detects new feeds.
        try:
            log_debug("auto-refresh (5 min) — re-downloading feeds")
            self.download_feeds()
        except Exception as e:
            log_debug("auto-refresh err: %s" % str(e))
        # v1.0.14: hourly plugin-update check (every 12th refresh).
        try:
            self._update_check_count = getattr(self, "_update_check_count", 0) + 1
            if self._update_check_count % 12 == 0:
                self._check_plugin_update()
        except Exception as e:
            log_debug("update check err: %s" % str(e))

    def _open_manual_scan(self):
        # v1.0.7: Manual Scan (ScanSetup) from the Options menu.
        # GREEN now opens the Signal Finder (Satfinder).
        try:
            if not self.allfeeds:
                return
            feed = self._parse_current_feed()
            if not feed:
                self.session.open(MessageBox, _("Invalid feed data"),
                                  MessageBox.TYPE_ERROR, timeout=5)
                return
            signalfinder.open_manual_scan(self.session, feed)
        except Exception as e:
            log_debug("manual scan err: %s" % str(e))

    def _add_current_favorite(self):
        # v1.0.7: the feed is now playing (fast-open done) — record
        # it as a favourite. The signalfinder also adds it via
        # save_service_reference; add_favorite() dedupes, so calling
        # it twice is harmless.
        # v1.0.18: record the opened feed as searched FIRST — even
        # when it cannot become a favourite (empty service ref),
        # so its name still turns yellow in the list.
        try:
            _feed = getattr(self, "_o4tfeeds_last_opened_feed", None)
            if _feed and favorites is not None:
                if favorites.mark_searched(_feed):
                    self._refresh_searched_keys()
                    # v1.0.19: re-render the list at once so the
                    # opened feed's name turns yellow immediately —
                    # without waiting for the 5-minute auto-refresh
                    # or a reopen. update_list() keeps
                    # current_index/page_start, so the selection
                    # does not move. (Placed here, not at the end
                    # of the method: the favourite path below
                    # returns early when the service ref is empty.)
                    try:
                        self.update_list()
                    except Exception:
                        pass
        except Exception as e:
            log_debug("mark searched err: %s" % str(e))
        try:
            feed = getattr(self, "_o4tfeeds_last_opened_feed", None)
            if not feed or favorites is None:
                return
            ref = None
            try:
                cur = self.session.nav.getCurrentlyPlayingServiceReference()
                ref = str(cur) if cur else None
            except Exception:
                ref = None
            # v1.0.13: never record a favourite with an empty service
            # reference — rebuild_bouquet() skips ref-less entries, so
            # the bouquet would stay empty. save_service_reference()
            # already added this feed with the scanned ref.
            if not ref:
                return
            if favorites.add_favorite(feed, ref):
                log_debug("favourite added (list): %s" % feed.get("feed_id", ""))
            try:
                self._o4tfeeds_fav_keys = favorites.load_favorite_keys()
            except Exception:
                pass
            # v1.0.19: same instant re-render for the gold "*" mark.
            try:
                self.update_list()
            except Exception:
                pass
        except Exception as e:
            log_debug("add favourite err: %s" % str(e))

    def update_list(self):
        if not self.allfeeds:
            self["page_counter"].setText("[0/0]")
            try:
                self["sel_frame"].hide()
                self["sel_fill"].hide()
            except Exception:
                pass
            for i in range(1, 11):
                self["feed_num_%d" % i].setText("")
                self["feed_sat_%d" % i].setText("")
                self["feed_type_%d" % i].setText("")
                self["feed_freq_%d" % i].setText("")
                self["feed_id_%d" % i].setText("")
                try:
                    self["feed_chk_%d" % i].hide()
                except Exception:
                    pass
            return

        # v1.0.7: refresh the favourite keys (a feed may have been
        # favourited by the scan screen while this list was open).
        try:
            if favorites is not None:
                self._o4tfeeds_fav_keys = favorites.load_favorite_keys()
                self._refresh_searched_keys()
        except Exception:
            pass

        total = len(self.allfeeds)
        page_num = (self.page_start // self.feeds_per_page) + 1
        total_pages = (total + self.feeds_per_page - 1) // self.feeds_per_page
        self["page_counter"].setText("[%d/%d]" % (page_num, total_pages))

        # move the highlight frame to the selected row
        try:
            slot = self.current_index - self.page_start
            if 0 <= slot < self.feeds_per_page:
                row_y = 196 + 60 * slot
                self["sel_frame"].instance.move(ePoint(62, row_y + 2))
                self["sel_fill"].instance.move(ePoint(64, row_y + 4))
                self["sel_frame"].show()
                self["sel_fill"].show()
            else:
                self["sel_frame"].hide()
                self["sel_fill"].hide()
        except Exception as e:
            log_debug("highlight move error: %s" % str(e))

        for i in range(1, 11):
            feed_idx = self.page_start + i - 1

            if feed_idx < total:
                line = self.allfeeds[feed_idx]
                parts = [p.strip() for p in line.split("=")]

                freq_parts = parts[0].strip().split()
                freq = freq_parts[1] if len(freq_parts) > 1 else ""
                pol = freq_parts[2] if len(freq_parts) > 2 else ""
                sr = freq_parts[3] if len(freq_parts) > 3 else ""
                pos = freq_parts[0] if len(freq_parts) > 0 else ""

                sat_label = parts[3].strip() if len(parts) > 3 else ""
                
                # ?????? ID (?????? 5)? ??? ???? ??? Event (?????? 4)
                feed_id = parts[5].strip() if len(parts) > 5 else ""
                if not feed_id:
                    feed_id = parts[4].strip() if len(parts) > 4 else ""
                
                # ????? ???? ????? ?????
                if "4:2" in feed_id or "HD" in feed_id or "1920" in feed_id:
                    feed_id = ""

                if not sat_label or sat_label == "0":
                    sat_label = POSITION_FIX.get(pos, sat_label)

                short_sat = get_short_sat_name(sat_label, pos)
                
                feed_type = self._feed_type_for_line(line)

                # 4:2:2 feeds get a warm amber tag so the user knows the
                # picture needs VLC (the receiver cannot decode 4:2:2).
                type_color = 0xfb923c if feed_type == "4:2:2" else 0x94a3b8
                # v1.0.7: mark favourites ("* " + gold) and new feeds
                # ("NEW " + cyan) in the feed-id column. The "*" is a
                # star-like mark that the plugin font renders (the ★
                # glyph is not in Chakra Petch, it would show as a box).
                _id_color_override = None
                try:
                    _fkey = self._feed_key_for_line(line)
                except Exception:
                    _fkey = ""
                _in_channels = bool(_fkey and (
                    _fkey in self._o4tfeeds_bouquet_keys or
                    _fkey in self._o4tfeeds_fav_keys))
                if _in_channels:
                    _id_color_override = 0xfbbf24
                elif _fkey and _fkey in self._o4tfeeds_searched_keys:
                    # v1.0.18: searched before (opened) — soft yellow name.
                    _id_color_override = 0xfde047
                elif _fkey and _fkey in self._o4tfeeds_new_keys:
                    feed_id = "NEW " + feed_id
                    _id_color_override = 0x38bdf8
                try:
                    if _in_channels:
                        self["feed_chk_%d" % i].show()
                    else:
                        self["feed_chk_%d" % i].hide()
                except Exception:
                    pass
                names = ("num", "sat", "type", "freq", "id")
                if feed_idx == self.current_index:
                    colors = (0xf8fafc, 0x7dd3fc, type_color, 0xe2e8f0, 0x6ee7b7)
                    num_text = ">[%d]" % (feed_idx + 1)
                else:
                    colors = (0x94a3b8, 0x38bdf8, type_color, 0xcbd5e1, 0x34d399)
                    num_text = " [%d]" % (feed_idx + 1)
                # v1.0.7: favourite/new override for the feed-id colour.
                if _id_color_override is not None:
                    colors = colors[:4] + (_id_color_override,)
                texts = (num_text, short_sat, feed_type,
                         "%s %s %s" % (freq, pol, sr), feed_id)
                for n, col, txt in zip(names, colors, texts):
                    w = self["feed_%s_%d" % (n, i)]
                    try:
                        w.instance.setForegroundColor(gRGB(col))
                    except:
                        pass
                    w.setText(txt)
            else:
                self["feed_num_%d" % i].setText("")
                self["feed_sat_%d" % i].setText("")
                self["feed_type_%d" % i].setText("")
                self["feed_freq_%d" % i].setText("")
                self["feed_id_%d" % i].setText("")
                try:
                    self["feed_chk_%d" % i].hide()
                except Exception:
                    pass

    def update_details(self):
        if not self.allfeeds or self.current_index >= len(self.allfeeds):
            self["label_category"].setText(_("No matching feeds"))
            self["label_satellite"].setText("")
            self["label_frequency"].setText("")
            self["label_id"].setText("")
            self["label_cw"].setText("")
            self["label_datetime"].setText("")
            return

        line = self.allfeeds[self.current_index]
        parts = [p.strip() for p in line.split("=")]
        while len(parts) < 9:
            parts.append("")

        freq_parts = parts[0].split()
        freq = freq_parts[1] if len(freq_parts) > 1 else ""
        pol = freq_parts[2] if len(freq_parts) > 2 else ""
        sr = freq_parts[3] if len(freq_parts) > 3 else ""
        pos = freq_parts[0] if len(freq_parts) > 0 else ""

        cw_key = parts[1] if len(parts) > 1 else ""
        title = parts[2] if len(parts) > 2 else ""
        sat_label = parts[3] if len(parts) > 3 else ""
        
        # ?????? ID? ??? ???? ??? Event
        feed_id = parts[5].strip() if len(parts) > 5 else ""
        if not feed_id:
            feed_id = parts[4].strip() if len(parts) > 4 else ""
            
        if "4:2" in feed_id or "HD" in feed_id or "1920" in feed_id:
            feed_id = ""

        feed_datetime = parts[8] if len(parts) > 8 else ""

        if not sat_label or sat_label == "0":
            sat_label = POSITION_FIX.get(pos, sat_label)

        # v1.0.7: star a favourite (or tag a new feed) in the
        # details panel too, same marks as the list.
        try:
            _fkey = self._feed_key_for_line(line)
            if _fkey and _fkey in self._o4tfeeds_fav_keys:
                feed_id = "* " + feed_id
            elif _fkey and _fkey in self._o4tfeeds_new_keys:
                feed_id = "NEW " + feed_id
        except Exception:
            pass

        self["label_category"].setText("# " + title)
        self["label_satellite"].setText(sat_label)
        self["label_frequency"].setText("Frequency: %s %s %s" % (freq, pol, sr))
        if self._feed_type_for_line(line) == "4:2:2":
            self["label_id"].setText("ID: %s   [4:2:2 — VLC]" % feed_id)
        else:
            self["label_id"].setText("ID: %s" % feed_id)
        self["label_cw"].setText("CW: %s" % cw_key)
        self["label_datetime"].setText(feed_datetime)

    def keyUp(self):
        if self.current_index > 0:
            self.current_index -= 1
            if self.current_index < self.page_start:
                self.page_start -= self.feeds_per_page
            self.update_list()
            self.update_details()

    def keyDown(self):
        if self.current_index < len(self.allfeeds) - 1:
            self.current_index += 1
            if self.current_index >= self.page_start + self.feeds_per_page:
                self.page_start += self.feeds_per_page
            self.update_list()
            self.update_details()

    def keyLeft(self):
        if self.page_start >= self.feeds_per_page:
            self.page_start -= self.feeds_per_page
            self.current_index = self.page_start
            self.update_list()
            self.update_details()

    def keyRight(self):
        if self.page_start + self.feeds_per_page < len(self.allfeeds):
            self.page_start += self.feeds_per_page
            self.current_index = self.page_start
            self.update_list()
            self.update_details()

    def refresh(self):
        self.download_feeds()

    def feedscanall(self):
        if not self.allfeeds:
            return
        feed = self._parse_current_feed()
        if not feed:
            self.session.open(MessageBox, _("Invalid feed data"),
                              MessageBox.TYPE_ERROR, timeout=5)
            return
        signalfinder.open_signal_finder(self.session, feed)

    def feedopenfast(self):
        # OK: one-click feed open (scan + auto-zap + key push).
        if not self.allfeeds:
            return
        feed = self._parse_current_feed()
        if not feed:
            self.session.open(MessageBox, _("Invalid feed data"),
                              MessageBox.TYPE_ERROR, timeout=5)
            return
        # v1.0.7: remember the feed so _fast_open_done can favourite it.
        self._o4tfeeds_last_opened_feed = feed
        signalfinder.open_feed_fast(self.session, feed,
                                    on_zapped=self._fast_open_done)

    def _fast_open_done(self):
        # The feed is now playing — favourite it, then close the list
        # so it shows fullscreen.
        try:
            self._add_current_favorite()
        except Exception as e:
            log_debug("fast open favourite err: %s" % str(e))
        self._stop_all_timers()
        try:
            self.close()
        except Exception as e:
            log_debug("fast open close err: %s" % str(e))

    def _check_web_watch(self):
        # Web player Watch request (written by webserver.py /watch).
        # File: {"idx": N, "ts": epoch}. Consumed (deleted) once read
        # so it never re-triggers. Ignored when older than 10 minutes
        # (stale) or when the feed list is not loaded yet (kept for
        # the next poll while fresh).
        try:
            if not os.path.exists(WEB_WATCH_FILE):
                return
            with open(WEB_WATCH_FILE, "r") as f:
                data = json.load(f)
            idx = int(data.get("idx", -1))
            ts = float(data.get("ts", 0))
        except Exception as e:
            log_debug("web watch read err: %s" % str(e))
            try:
                os.remove(WEB_WATCH_FILE)
            except:
                pass
            return
        if idx < 0:
            try:
                os.remove(WEB_WATCH_FILE)
            except:
                pass
            return
        try:
            if time.time() - ts > 600:
                # Stale request — drop it.
                os.remove(WEB_WATCH_FILE)
                return
        except:
            pass
        # v1.0.7: the web player indexes the FULL list, not the
        # (possibly favourites-filtered) on-screen view.
        _full = self._o4tfeeds_all or self.allfeeds
        if not _full:
            # Feeds not loaded yet — keep the file and retry next poll
            # while it is still fresh (the age check above drops it).
            return
        if idx >= len(_full):
            try:
                os.remove(WEB_WATCH_FILE)
            except:
                pass
            return
        if ts <= self._web_watch_last_ts:
            try:
                os.remove(WEB_WATCH_FILE)
            except:
                pass
            return
        self._web_watch_last_ts = ts
        try:
            os.remove(WEB_WATCH_FILE)
        except:
            pass
        self._web_watch_open(idx)

    def _web_watch_open(self, idx):
        # Run the fast-open for the feed the web player asked for.
        try:
            # v1.0.7: parse from the FULL list (the web player index
            # counts the full list, not the filtered on-screen view).
            feed = self._parse_feed_at(idx, lines=self._o4tfeeds_all or self.allfeeds)
            if not feed:
                log_debug("web watch: invalid feed idx %d" % idx)
                return
            self._o4tfeeds_last_opened_feed = feed
            log_debug("web watch: opening feed idx %d" % idx)
            signalfinder.open_feed_fast(self.session, feed,
                                        on_zapped=self._fast_open_done)
        except Exception as e:
            log_debug("web watch open err: %s" % str(e))

    def update_plugin(self):
        log_debug("Manual feeds update triggered")
        self.refresh()

    # ========================================================
    # v1.0.14 automatic plugin updates + rollback
    # ========================================================
    def _check_plugin_update(self, force=False):
        """Check GitHub for a newer plugin version in a background thread
        so the Enigma2 GUI never blocks."""
        if getattr(self, "_closed", False):
            return
        if getattr(self, "_ver_check_running", False):
            return
        self._ver_check_running = True
        self._ver_check_result = None

        def _worker():
            try:
                remote = _fetch_remote_version()
            except Exception:
                remote = None
            self._ver_check_result = {"remote": remote, "force": force}
            self._ver_check_running = False

        try:
            t = threading.Thread(target=_worker)
            t.daemon = True
            t.start()
            if self._ver_poll_timer is None:
                self._ver_poll_timer = eTimer()
                try:
                    self._ver_poll_timer.timeout.connect(self._ver_check_poll)
                except Exception:
                    self._ver_poll_timer.callback.append(self._ver_check_poll)
            self._ver_poll_timer.start(200, False)
        except Exception as e:
            self._ver_check_running = False
            log_debug("update check thread err: %s" % str(e))

    def _ver_check_poll(self):
        if getattr(self, "_closed", False):
            try:
                if self._ver_poll_timer is not None:
                    self._ver_poll_timer.stop()
            except Exception:
                pass
            return
        res = getattr(self, "_ver_check_result", None)
        if res is None:
            return
        try:
            if self._ver_poll_timer is not None:
                self._ver_poll_timer.stop()
        except Exception:
            pass
        self._ver_check_result = None
        self._handle_plugin_update_result(res.get("remote"), res.get("force", False))

    def _handle_plugin_update_result(self, remote, force=False):
        if getattr(self, "_closed", False):
            return
        if not remote:
            if force:
                self.session.open(
                    MessageBox,
                    "Could not check for updates.\n\nCheck your internet connection and try again.",
                    MessageBox.TYPE_ERROR, timeout=5)
            else:
                log_debug("update check: fetch failed (silent)")
            return
        try:
            current = self.PLUGIN_VERSION
        except Exception:
            current = "?"
        if not _is_newer_version(remote, current):
            if force:
                self.session.open(
                    MessageBox,
                    "You already have the latest version.\n\nInstalled: v%s\nLatest: v%s" % (current, remote),
                    MessageBox.TYPE_INFO, timeout=5)
            else:
                log_debug("update check: no newer version (remote %s, local %s)" % (remote, current))
            return
        # Do not re-offer a version the user rolled back from.
        try:
            suppressed = _read_suppressed_version()
        except Exception:
            suppressed = ""
        if suppressed and remote == suppressed and not force:
            log_debug("update check: v%s suppressed (rolled back), not offering" % remote)
            return
        if remote == getattr(self, "_update_offered_version", None) and not force:
            return  # already offered this version in this session
        self._pending_update_version = remote
        self._update_offered_version = remote
        try:
            self["header_text"].setText("تحديث متوفر: v%s" % remote)
        except Exception:
            pass
        self.session.openWithCallback(
            self._update_notice_callback,
            MessageBox,
            "يتوفر تحديث جديد للبلجن: v%s\nالإصدار الحالي: v%s\n\nتثبيت التحديث الآن؟" % (remote, current),
            MessageBox.TYPE_YESNO)

    def _update_notice_callback(self, answer):
        """User answered the update notice (YESNO)."""
        remote = getattr(self, "_pending_update_version", None)
        if not answer or not remote:
            log_debug("update notice: dismissed")
            return
        log_debug("update notice: user chose Update to v%s" % remote)
        self._start_plugin_update(remote)

    def _start_plugin_update(self, remote_version):
        """Back up, download and install in a worker thread (the UI
        must not freeze); poll for the result on the main thread."""
        try:
            if getattr(self, "_update_running", False):
                return  # an update is already running
        except Exception:
            pass
        self._update_running = True
        self._update_result = None
        try:
            self.session.open(
                MessageBox,
                "جاري تثبيت التحديث v%s ...\n\nمن فضلك لا تقفل البلجن." % remote_version,
                MessageBox.TYPE_INFO, timeout=5)
        except Exception:
            pass
        try:
            t = threading.Thread(target=self._update_worker,
                                 args=(remote_version,), daemon=True)
            t.start()
        except Exception as e:
            self._update_running = False
            self.session.open(MessageBox, "Update failed: %s" % str(e),
                              MessageBox.TYPE_ERROR, timeout=8)
            return
        try:
            self._update_poll_timer = eTimer()
            try:
                self._update_poll_timer.timeout.connect(self._update_poll)
            except Exception:
                self._update_poll_timer.callback.append(self._update_poll)
            self._update_poll_timer.start(500, False)
        except Exception as e:
            log_debug("update poll timer err: %s" % str(e))

    def _update_worker(self, remote_version):
        """Runs in a thread — file I/O + subprocess only, never
        touches Enigma2 UI. Sets self._update_result."""
        try:
            log_debug("update worker START -> v%s" % remote_version)
            ok, info = _backup_plugin(self.PLUGIN_VERSION)
            if not ok:
                self._update_result = {"ok": False, "msg": info}
                return
            log_debug("update worker: backup at %s" % info)
            ok, info = _download_package(remote_version)
            if not ok:
                self._update_result = {"ok": False, "msg": info}
                return
            pkg_path = info
            ok, info = _install_package(pkg_path, _is_dreamos())
            try:
                os.remove(pkg_path)
            except Exception:
                pass
            if not ok:
                self._update_result = {"ok": False, "msg": info}
                return
            log_debug("update worker DONE -> v%s" % remote_version)
            self._update_result = {"ok": True, "msg": "v%s" % remote_version}
        except Exception as e:
            log_debug("update worker error: %s" % str(e))
            try:
                self._update_result = {"ok": False, "msg": "Update failed: %s" % str(e)}
            except Exception:
                pass
        finally:
            try:
                self._update_running = False
            except Exception:
                pass

    def _update_poll(self):
        """Poll the worker result on the main thread."""
        try:
            res = getattr(self, "_update_result", None)
            if res is None:
                return  # still running — keep polling
            try:
                self._update_poll_timer.stop()
            except Exception:
                pass
            if res.get("ok"):
                try:
                    _clear_suppressed_version()
                except Exception:
                    pass
                log_debug("update OK -> %s, restarting Enigma2" % res.get("msg", ""))
                _do_safe_restart(self.session)
            else:
                log_debug("update FAILED: %s" % res.get("msg", ""))
                self.session.open(
                    MessageBox,
                    "Update failed:\n%s\n\nThe current version is still running." % res.get("msg", ""),
                    MessageBox.TYPE_ERROR, timeout=8)
        except Exception as e:
            log_debug("update poll err: %s" % str(e))

    def _do_rollback(self):
        """Restore the backed-up plugin dir, suppress the update
        notice for the version rolled back FROM, restart Enigma2."""
        try:
            current = self.PLUGIN_VERSION
        except Exception:
            current = "?"
        ok, info = _restore_backup()
        if not ok:
            self.session.open(
                MessageBox,
                "Rollback not available:\n%s" % info,
                MessageBox.TYPE_INFO, timeout=5)
            return
        try:
            _write_suppressed_version(current)
        except Exception:
            pass
        log_debug("rollback: restored v%s, suppressed v%s" % (info, current))
        self.session.open(
            MessageBox,
            "Rolled back to v%s.\n\nEnigma2 will now restart." % info,
            MessageBox.TYPE_INFO, timeout=5)
        try:
            self._rollback_timer = eTimer()
            try:
                self._rollback_timer.timeout.connect(self._rollback_restart)
            except Exception:
                self._rollback_timer.callback.append(self._rollback_restart)
            self._rollback_timer.start(2000, True)
        except Exception:
            self._rollback_restart()

    def _rollback_restart(self):
        try:
            self.session.open(TryQuitMainloop, 3)
        except Exception as e:
            log_debug("rollback restart err: %s" % str(e))

    def clear_keys(self):
        msg = (
            "Delete Online4TechFeeds + Live Feed keys from SoftCam.Key?\n\n"
            "Only keys ending with:\n"
            "  \"; Edited by Online4Tech Feeds\"\n"
            "  \"added by LIVE FEED\"\n"
            "will be removed.\n\n"
            "Other keys (manual, ...) will NOT be touched.\n\n"
            "A backup will be created as SoftCam.Key.bak.online4techfeeds\n\n"
            "Are you sure?"
        )
        self.session.openWithCallback(
            self._clear_keys_confirmed,
            MessageBox,
            msg,
            MessageBox.TYPE_YESNO
        )

    def _clear_keys_confirmed(self, answer):
        if not answer:
            log_debug("Clear keys cancelled by user")
            return

        log_debug("Clear keys confirmed - starting")

        try:
            ok, removed, message = _clear_online4techfeeds_keys()
        except Exception as e:
            log_debug("clear_keys error: %s" % str(e))
            self.session.open(MessageBox, "Error: %s" % str(e),
                              MessageBox.TYPE_ERROR, timeout=8)
            return

        if not ok:
            self.session.open(MessageBox, "Failed: %s" % message,
                              MessageBox.TYPE_ERROR, timeout=8)
            return

        if removed == 0:
            self.session.open(MessageBox,
                              "No Online4TechFeeds or Live Feed keys found",
                              MessageBox.TYPE_INFO, timeout=5)
            return

        success_msg = "%d keys removed successfully" % removed
        log_debug(success_msg)

        try:
            job = _sk.restart_and_replay(self.session)
            log_debug("Emulator restart after clear scheduled (async=%s)" % bool(job))
            success_msg += "\n\nEmulator restarting in background."
        except Exception as e:
            log_debug("emulator restart error: %s" % str(e))
            success_msg += "\n\nNote: emulator not restarted automatically."

        self.session.open(MessageBox, success_msg,
                          MessageBox.TYPE_INFO, timeout=8)

    def _parse_current_feed(self):
        return self._parse_feed_at(self.current_index)

    def _parse_feed_at(self, idx, lines=None):
        try:
            # v1.0.7: lines=None uses the on-screen view; the web
            # player passes the full list explicitly.
            _lines = lines if lines is not None else self.allfeeds
            if idx < 0 or idx >= len(_lines):
                return None
            line = _lines[idx]
            # v1.0.13: split("=", 9) keeps the 10th field (snapshot
            # URL) intact even if it ever contained "=".
            parts = [p.strip() for p in line.split("=", 9)]
            while len(parts) < 9:
                parts.append("")
            freq_parts = parts[0].split()
            if len(freq_parts) < 4:
                return None
            
            feed_id = parts[5].strip() if len(parts) > 5 else ""
            if not feed_id:
                feed_id = parts[4].strip() if len(parts) > 4 else ""
            if "4:2" in feed_id or "HD" in feed_id or "1920" in feed_id:
                feed_id = ""

            return {
                "position": freq_parts[0],
                "freq": freq_parts[1],
                "pol": freq_parts[2],
                "sr": freq_parts[3],
                "cw": parts[1].replace(" ", "").upper(),
                "name": parts[2] if len(parts) > 2 else "",
                "sat": parts[3] if len(parts) > 3 else "",
                "feed_id": feed_id,
                "format": self._feed_type_for_line(line),
                # v1.0.13: 10th field = live-feed.net snapshot URL
                # ("" on 9-field lines / feeds without a picture).
                "image": parts[9].strip() if len(parts) > 9 else "",
            }
        except Exception as e:
            log_debug("parse error: %s" % str(e))
            return None

    def _stop_all_timers(self):
        self._closed = True
        for attr in ("_update_check_timer", "_newfeed_timer",
                     "_web_watch_timer", "_auto_refresh_timer",
                     "_update_poll_timer", "_feeds_poll_timer",
                     "_ver_poll_timer", "_rollback_timer"):
            try:
                t = getattr(self, attr, None)
                if t is not None:
                    t.stop()
            except Exception:
                pass

    def cancel(self):
        self._stop_all_timers()
        self.close()


# ============================================================
# Entry point
# ============================================================
def _do_safe_restart(session):
    global _restart_timer

    log_debug("=== SAFE RESTART via TryQuitMainloop ===")

    try:
        if os.path.exists(RESTART_FLAG):
            os.remove(RESTART_FLAG)
    except:
        pass

    session.open(
        MessageBox,
        "Update installed successfully!\n\n"
        "Enigma2 will now restart.",
        MessageBox.TYPE_INFO,
        timeout=3
    )

    def do_restart():
        log_debug("Calling TryQuitMainloop(3)")
        try:
            session.open(TryQuitMainloop, 3)
        except Exception as e:
            log_debug("TryQuitMainloop error: %s" % str(e))

    _restart_timer = eTimer()
    try:
        _restart_timer.timeout.connect(do_restart)
    except:
        _restart_timer.callback.append(do_restart)
    _restart_timer.start(3500, True)


def _open_feeds_list(session):
    log_debug("=== _open_feeds_list ===")

    if os.path.exists(RESTART_FLAG):
        log_debug("RESTART FLAG found -> restarting via TryQuitMainloop")
        _do_safe_restart(session)
        return

    session.open(Online4TechFeedsList)


def main(session, **kwargs):
    log_debug("=== main called ===")
    _open_feeds_list(session)


# ============================================================
# v1.0.26: new-feed toast on the TV, even with the plugin CLOSED
# ============================================================
WATCH_INTERVAL = 90            # seconds between checks
WATCH_KNOWN_FILE = "feedwatch_known.json"


class _O4TToast(Screen):
    """Small non-modal banner at the top of the TV picture. It is a
    dialog (instantiateDialog + show), not a screen on the stack, so it
    never takes keys or focus from whatever is on screen."""

    def __init__(self, session, tag, info):
        try:
            _d = getDesktop(0).size()
            w = _d.width()
        except Exception:
            w = 1280
        sc = w / 1920.0
        bw, bh = int(700 * sc), int(96 * sc)
        x, y = int((w - bw) / 2), int(24 * sc)
        f1, f2 = max(18, int(30 * sc)), max(16, int(26 * sc))
        self.skin = (
            '<screen position="%d,%d" size="%d,%d" flags="wfNoBorder" '
            'backgroundColor="#00000000" zPosition="100">'
            '<eLabel position="0,0" size="%d,%d" backgroundColor="#38bdf8" />'
            '<eLabel position="2,2" size="%d,%d" backgroundColor="#0d1b33" />'
            '<widget name="tag" position="10,4" size="%d,%d" font="Regular;%d" '
            'foregroundColor="#34d399" halign="center" valign="center" transparent="1" />'
            '<widget name="info" position="10,%d" size="%d,%d" font="Regular;%d" '
            'foregroundColor="#f8fafc" halign="center" valign="center" transparent="1" />'
            '</screen>' % (x, y, bw, bh, bw, bh, bw - 4, bh - 4,
                           bw - 20, int(bh / 2) - 4, f1,
                           int(bh / 2), bw - 20, int(bh / 2) - 6, f2))
        Screen.__init__(self, session)
        self["tag"] = Label(tag)
        self["info"] = Label(info)


def _feed_brief(line):
    """('Eutelsat 7W', '11095 H 30000') from a feed line."""
    try:
        parts = [p.strip() for p in line.split("=")]
        fp = parts[0].split()
        pos = fp[0] if fp else ""
        sat = parts[3] if len(parts) > 3 else ""
        if not sat or sat == "0":
            sat = POSITION_FIX.get(pos, sat)
        sat = get_short_sat_name(sat, pos) or pos
        return sat, " ".join(fp[1:4])
    except Exception:
        return "", ""


class _FeedWatcher(object):
    """Polls the feed list in the background and pops a toast when a feed
    appears that this receiver has not seen yet. First run only records
    what is there (no toast for the whole list)."""

    def __init__(self, session):
        self.session = session
        self.busy = False
        self.result = None
        self.next_at = time.time() + 45
        self.dlg = None
        self.timer = eTimer()
        self.hide_timer = eTimer()
        for t, cb in ((self.timer, self._tick), (self.hide_timer, self._hide)):
            try:
                t.timeout.connect(cb)
            except Exception:
                t.callback.append(cb)
        self.timer.start(1000, False)
        log_debug("feed watcher started")

    # -- polling (network in a thread, GUI work in the timer) ----
    def _tick(self):
        try:
            if self.result is not None:
                res, self.result = self.result, None
                self.busy = False
                if res[0] == "ok":
                    self._handle(res[1])
                return
            if not self.busy and time.time() >= self.next_at:
                self.busy = True
                self.next_at = time.time() + WATCH_INTERVAL
                t = threading.Thread(target=self._fetch)
                t.daemon = True
                t.start()
        except Exception as e:
            log_debug("feed watcher tick err: %s" % str(e))

    def _fetch(self):
        try:
            r = requests.get(FEEDS_URL, timeout=15, verify=False)
            if r.status_code == 200:
                lines = [l.strip() for l in r.text.splitlines() if l.strip()]
                self.result = ("ok", lines)
                return
        except Exception as e:
            log_debug("feed watcher fetch err: %s" % str(e))
        self.result = ("err", [])

    # -- decision ------------------------------------------------
    def _handle(self, lines):
        if favorites is None:
            return
        cur = {}
        for ln in lines:
            k = favorites.feed_key_from_line(ln)
            if k:
                cur[k] = ln
        if not cur:
            return
        known = favorites._load_json_dict(WATCH_KNOWN_FILE)
        seeded = "__seeded__" in known
        new_keys = [k for k in cur if k not in known]
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        fresh = dict((k, known.get(k, stamp)) for k in cur)
        fresh["__seeded__"] = known.get("__seeded__", stamp)
        if set(fresh) != set(known):
            favorites._save_json_dict(WATCH_KNOWN_FILE, fresh)
        if not seeded or not new_keys:
            return
        try:
            enabled = favorites.load_settings().get("newfeed_toast", True)
        except Exception:
            enabled = True
        if not enabled or self._busy_screen():
            return
        # newest by the feed's own date field, else list order
        def _dt(k):
            p = cur[k].split("=")
            return p[8].strip() if len(p) > 8 else ""
        newest = max(new_keys, key=_dt)
        sat, info = _feed_brief(cur[newest])
        n = len(new_keys)
        tag = "فيد جديد" if n == 1 else "%d فيد جديد" % n
        self._show(tag, ("%s   %s" % (sat, info)).strip())

    def _busy_screen(self):
        # skip while the receiver is in standby, or while the feed list
        # itself is open (it shows its own toast there)
        try:
            from Screens import Standby
            if getattr(Standby, "inStandby", None) is not None:
                return True
        except Exception:
            pass
        try:
            return isinstance(self.session.current_dialog, Online4TechFeedsList)
        except Exception:
            return False

    # -- toast ---------------------------------------------------
    def _show(self, tag, info):
        self._hide()
        try:
            self.dlg = self.session.instantiateDialog(_O4TToast, tag, info)
            self.dlg.show()
            self.hide_timer.start(7000, True)
            log_debug("feed watcher toast: %s | %s" % (tag, info))
        except Exception as e:
            log_debug("feed watcher toast err: %s" % str(e))
            self.dlg = None

    def _hide(self):
        if self.dlg is not None:
            try:
                self.dlg.hide()
                self.session.deleteDialog(self.dlg)
            except Exception:
                pass
            self.dlg = None


_feed_watcher = [None]


def sessionstart(reason, session=None, **kwargs):
    if reason == 0 and session is not None and _feed_watcher[0] is None:
        try:
            _feed_watcher[0] = _FeedWatcher(session)
        except Exception as e:
            log_debug("feed watcher start err: %s" % str(e))


def Plugins(**kwargs):
    # Start webserver
    try:
        webserver.start_server()
    except Exception as e:
        log_debug("Plugin webserver start error: %s" % str(e))

    return [
        PluginDescriptor(
            name="Online4Tech Feeds",
            description="Live satellite feeds with BISS keys",
            where=PluginDescriptor.WHERE_PLUGINMENU,
            icon="Online4TechFeeds_logo.png",
            fnc=main
        ),
        PluginDescriptor(
            name="Online4Tech Feeds notifier",
            description="New feed toast",
            where=PluginDescriptor.WHERE_SESSIONSTART,
            fnc=sessionstart
        ),
    ]