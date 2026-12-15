# -*- coding: utf-8 -*-
"""
Online4Tech Feeds — Favourites (v1.0.7).

A feed that is successfully opened (fast-open OK path or the Manual
Scan path) is recorded as a favourite, two ways:

  (a) an Enigma2 bouquet named "Online4Tech Feeds"
      (/etc/enigma2/userbouquet.online4techfeeds.tv, registered in
      /etc/enigma2/bouquets.tv) so the opened feed appears in the
      receiver's channel list under Favourites;
  (b) a persistent JSON file
      (/media/hdd/Online4TechFeeds_favorites.json) so the plugin's
      feed list can mark it with a star.

No duplicates: opening the same feed twice never creates a second
bouquet entry or a second JSON entry.

v1.0.11: the bouquet is rebuilt from the JSON on every add, ordered
by satellite (orbital position) then by search time, so searched
channels accumulate in one list and are never deleted.

Pure stdlib, Python 2/3 compatible, no enigma imports at module
level (so the offline test harness can import it). The bouquet
reload uses a lazy enigma import inside a try/except.
"""

import io
import json
import os
import re
from datetime import datetime, timedelta

try:
    _PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
except Exception:
    _PLUGIN_DIR = "/usr/lib/enigma2/python/Plugins/Extensions/Online4TechFeeds"

FAVORITES_FILE = "/media/hdd/Online4TechFeeds_favorites.json"
FAVORITES_FALLBACK = os.path.join(_PLUGIN_DIR, "favorites.json")
BOUQUET_FILE = "/etc/enigma2/userbouquet.online4techfeeds.tv"
BOUQUETS_FILE = "/etc/enigma2/bouquets.tv"
BOUQUET_NAME = "Online4Tech Feeds"
BOUQUET_LINE = ('#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET '
                '"userbouquet.online4techfeeds.tv" ORDER BY bouquet')


# ============================================================
# v1.0.14 storage-path detection (shared by plugin.py,
# webserver.py and all signalfinder files).
#
# Liam's receiver (Vu+ Duo 4K, EGAMI 11.0, OpenMultiboot) has
# /media/hdd as a 64 KB mount with ZERO bytes free, while the
# real storage is /media/mmcblk1p5 (23.4 GB free). The old code
# only checked isdir + os.access(W_OK), which /media/hdd passes
# with 0 bytes free — every write then failed with ENOSPC
# (Errno 28) and the web player + bouquet stayed empty.
# Candidates are tried in order; each must (a) exist, (b) be
# writable AND (c) have > 1 MB free (os.statvfs). First one
# passing all three wins. The plugin-dir fallback keeps the
# plugin working when no external storage has space.
# Liam is bind-mounting /media/mmcblk1p5 at /media/hdd himself,
# so /media/hdd stays the FIRST candidate — this helper is the
# safety net if that mount is ever lost.
# ============================================================
_STORAGE_CANDIDATES = ("/media/hdd", "/media/mmcblk1p5", "/media/usb",
                       "/media/sda1", "/media/mmc")
_STORAGE_MIN_FREE = 1048576  # 1 MB
_storage_dir_cache = None


def reset_storage_cache():
    """Forget the cached storage dir (tests only)."""
    global _storage_dir_cache
    _storage_dir_cache = None


def _free_bytes(path):
    """Bytes available to an unprivileged user on path's fs, or -1."""
    try:
        st = os.statvfs(path)
        return st.f_bavail * st.f_frsize
    except Exception:
        return -1


def get_storage_dir():
    """Writable storage dir with > 1 MB free. Cached once external storage is found."""
    global _storage_dir_cache
    if _storage_dir_cache is not None and _storage_dir_cache != _PLUGIN_DIR:
        return _storage_dir_cache
    for cand in _STORAGE_CANDIDATES:
        try:
            if not os.path.isdir(cand):
                continue
            if not os.access(cand, os.W_OK):
                continue
            if _free_bytes(cand) <= _STORAGE_MIN_FREE:
                continue
            _storage_dir_cache = cand
            return cand
        except Exception:
            continue
    return _PLUGIN_DIR


def storage_path(filename):
    """Full path for a plugin data file in the storage dir."""
    return os.path.join(get_storage_dir(), filename)


def _log(msg):
    """Append to the plugin debug log (same file plugin.py uses)."""
    try:
        with io.open("/tmp/Online4TechFeedsSatfinder.log", "a",
                     encoding="utf-8") as f:
            f.write("[Online4TechFeeds] %s\n" % msg)
    except Exception:
        pass


def _safe_text(value):
    try:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        try:
            if isinstance(value, unicode):  # noqa: F821 (Python 2)
                return value.encode("utf-8", "ignore")
        except NameError:
            pass
        if isinstance(value, bytes):
            return value.decode("utf-8", "ignore")
        return str(value)
    except Exception:
        return ""


def _clean_feed_id(feed_id):
    """Same rule as plugin.py: a feed_id that is really a format
    tag (4:2:x / HD / 1920) is not an id at all."""
    fid = _safe_text(feed_id).strip()
    if "4:2" in fid or "HD" in fid or "1920" in fid:
        return ""
    return fid


def feed_key(feed):
    """Stable identity for a parsed feed dict.

    position|freq|pol|sr|feed_id (falls back to the feed name when
    there is no usable feed_id). Matches feed_key_from_line() for
    the same feed, so the list view and the stored favourites agree.
    """
    try:
        feed = feed or {}
        fid = _clean_feed_id(feed.get("feed_id", ""))
        if not fid:
            fid = _safe_text(feed.get("name", "")).strip()
        return "%s|%s|%s|%s|%s" % (
            _safe_text(feed.get("position", "")).strip(),
            _safe_text(feed.get("freq", "")).strip(),
            _safe_text(feed.get("pol", "")).strip(),
            _safe_text(feed.get("sr", "")).strip(),
            fid)
    except Exception:
        return ""


def feed_key_from_line(line):
    """Stable identity for a raw feeds.txt line.

    Parses the line the same way plugin.py does (parts split by
    "="; freq/pos/pol/sr from parts[0]; feed_id from parts[5] or
    parts[4]; name from parts[2]) so the key matches feed_key()
    for the same feed.
    """
    try:
        parts = [_safe_text(p).strip() for p in _safe_text(line).split("=")]
        while len(parts) < 9:
            parts.append("")
        freq_parts = parts[0].split()
        while len(freq_parts) < 4:
            freq_parts.append("")
        fid = _clean_feed_id(parts[5])
        if not fid:
            fid = _clean_feed_id(parts[4])
        if not fid:
            fid = parts[2]
        return "%s|%s|%s|%s|%s" % (
            freq_parts[0], freq_parts[1], freq_parts[2], freq_parts[3], fid)
    except Exception:
        return _safe_text(line).strip()


def _favorites_path():
    """Favourites JSON path in the storage dir (v1.0.14).

    The storage dir is picked by get_storage_dir() — writable
    with > 1 MB free — so a full /media/hdd is skipped, not
    written to. When no external storage has space the plugin
    dir is used, under its legacy name (favorites.json).
    """
    try:
        d = get_storage_dir()
        if d == _PLUGIN_DIR:
            return FAVORITES_FALLBACK
        return os.path.join(d, "Online4TechFeeds_favorites.json")
    except Exception:
        return FAVORITES_FALLBACK


def load_favorites():
    """Return the favourites dict {key: entry}. {} on any error.

    v1.0.14: a corrupt file is renamed aside
    (<path>.corrupt-<timestamp>) instead of being silently
    overwritten on the next save — the old entries were already
    unparseable, but at least the file is preserved for recovery
    and the loss is logged.
    """
    path = _favorites_path()
    try:
        if not os.path.exists(path):
            return {}
        with io.open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
        return {}
    except Exception as e:
        _log("favorites load error (%s): %s — preserving corrupt file"
             % (path, e))
        try:
            bad = "%s.corrupt-%s" % (
                path, datetime.now().strftime("%Y%m%d_%H%M%S"))
            os.rename(path, bad)
        except Exception:
            pass
        return {}


def load_favorite_keys():
    """Return the set of favourite feed keys (fast for list marking)."""
    try:
        return set(load_favorites().keys())
    except Exception:
        return set()


_last_save_errno = None


def last_save_errno():
    """errno of the last _save_favorites failure (None when OK).

    v1.0.14: reset at the start of every add_favorite() call, so
    a caller can tell whether THIS call failed with a full disk
    (ENOSPC, 28) or for another reason.
    """
    return _last_save_errno


def _save_favorites(data):
    """Write the favourites JSON. Returns True on success.

    v1.0.14: the failure errno is kept in _last_save_errno so the
    caller can tell a full disk (ENOSPC, 28) from any other error
    and show the user the disk-full message instead of failing
    silently.
    """
    global _last_save_errno
    _last_save_errno = None
    try:
        path = _favorites_path()
        d = os.path.dirname(path)
        if d and not os.path.exists(d):
            try:
                os.makedirs(d)
            except Exception:
                pass
        with io.open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        return True
    except Exception as e:
        try:
            _last_save_errno = getattr(e, "errno", None)
        except Exception:
            _last_save_errno = None
        _log("favorites save error (%s): %s (errno=%s)" % (
            _favorites_path(), e, _last_save_errno))
        return False


def _reload_bouquets():
    """Tell Enigma2 to re-read the bouquet files so the new
    bouquet shows up without a restart. Best effort only."""
    try:
        from enigma import eDVBDB
        eDVBDB.getInstance().reloadBouquets()
        return True
    except Exception:
        return False


def _position_sort_key(position):
    """Orbital position as an int in tenths of a degree (e.g. 130
    for 13.0E), for ordering the bouquet by satellite. Mirrors
    the signalfinder _position_to_int rule. Unparseable positions
    sort last."""
    try:
        s = _safe_text(position).strip()
        if not s:
            return 99999
        pos = float(s)
        if "." in s:
            return int(round(pos * 10))
        return int(pos)
    except Exception:
        return 99999


def _sorted_favorite_entries(data):
    """Entries sorted by (orbital position, added timestamp).
    Missing timestamp = oldest (sorts first within its satellite).
    Returns a list of (key, entry). Never raises."""
    def sort_key(item):
        _k, entry = item
        try:
            pos = _position_sort_key(entry.get("position", ""))
        except Exception:
            pos = 99999
        added = _safe_text(entry.get("added", "")).strip()
        return (pos, added)
    try:
        return sorted(data.items(), key=sort_key)
    except Exception:
        return list(data.items())


def rebuild_bouquet():
    """Rewrite the "Online4Tech Feeds" bouquet from the favourites
    JSON (the source of truth), ordered by satellite then by search
    time. Never drops an entry: every JSON entry with a service
    reference is written. Also (re)registers the bouquet in
    bouquets.tv. Returns True on success, False on error.
    Never raises."""
    try:
        data = load_favorites()
        entries = _sorted_favorite_entries(data)
        lines = ["#NAME %s" % BOUQUET_NAME]
        for _key, entry in entries:
            try:
                ref = _safe_text(entry.get("service_ref", "")).strip()
                if not ref:
                    continue
                name = _safe_text(entry.get("display_name", "")).strip()
                if not name:
                    name = _safe_text(entry.get("name", "")).strip() or "Feed"
                lines.append("#SERVICE %s" % ref)
                lines.append("#DESCRIPTION %s" % name)
            except Exception:
                continue
        try:
            with io.open(BOUQUET_FILE, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except Exception as e:
            _log("bouquet write error (%s): %s" % (BOUQUET_FILE, e))
            return False

        # --- bouquets.tv registration ---
        reg_changed = False
        bq_lines = []
        if os.path.exists(BOUQUETS_FILE):
            try:
                with io.open(BOUQUETS_FILE, "r", encoding="utf-8",
                             errors="ignore") as f:
                    bq_lines = [l.rstrip("\n") for l in f]
            except Exception:
                bq_lines = []
        if not any(l.strip() == BOUQUET_LINE for l in bq_lines):
            bq_lines.append(BOUQUET_LINE)
            reg_changed = True
        if reg_changed:
            try:
                with io.open(BOUQUETS_FILE, "w", encoding="utf-8") as f:
                    f.write("\n".join(bq_lines) + "\n")
            except Exception:
                pass

        _reload_bouquets()
        _log("bouquet rebuilt: %d entries -> %s" % (
            len(entries), BOUQUET_FILE))
        return True
    except Exception as e:
        _log("bouquet rebuild error: %s" % e)
        return False


def add_to_bouquet(service_ref, name):
    """Append a service to the "Online4Tech Feeds" bouquet and
    register the bouquet in bouquets.tv. No duplicates. Returns
    True when the bouquet file was changed (or already contained
    the ref), False on error."""
    try:
        ref = _safe_text(service_ref).strip()
        if not ref:
            return False
        name = _safe_text(name).strip() or "Feed"

        changed = False
        # --- bouquet file ---
        lines = []
        if os.path.exists(BOUQUET_FILE):
            try:
                with io.open(BOUQUET_FILE, "r", encoding="utf-8",
                             errors="ignore") as f:
                    lines = [l.rstrip("\n") for l in f]
            except Exception:
                lines = []
        if not lines or not lines[0].startswith("#NAME"):
            lines = ["#NAME %s" % BOUQUET_NAME] + lines
        if not any(l.strip() == "#SERVICE %s" % ref for l in lines):
            lines.append("#SERVICE %s" % ref)
            lines.append("#DESCRIPTION %s" % name)
            changed = True
        if changed:
            try:
                with io.open(BOUQUET_FILE, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines) + "\n")
            except Exception:
                return False

        # --- bouquets.tv registration ---
        reg_changed = False
        bq_lines = []
        if os.path.exists(BOUQUETS_FILE):
            try:
                with io.open(BOUQUETS_FILE, "r", encoding="utf-8",
                             errors="ignore") as f:
                    bq_lines = [l.rstrip("\n") for l in f]
            except Exception:
                bq_lines = []
        if not any(l.strip() == BOUQUET_LINE for l in bq_lines):
            bq_lines.append(BOUQUET_LINE)
            reg_changed = True
        if reg_changed:
            try:
                with io.open(BOUQUETS_FILE, "w", encoding="utf-8") as f:
                    f.write("\n".join(bq_lines) + "\n")
            except Exception:
                pass

        if changed or reg_changed:
            _reload_bouquets()
        return True
    except Exception:
        return False


KEEP_HOURS = 12


def purge_old(hours=KEEP_HOURS):
    """Drop the favourites opened more than `hours` ago and rewrite
    the bouquet. Returns how many were removed. Never raises."""
    try:
        data = load_favorites()
        limit = datetime.now() - timedelta(hours=hours)
        old = []
        for key, entry in data.items():
            try:
                added = datetime.strptime(
                    _safe_text(entry.get("added", ""))[:19],
                    "%Y-%m-%d %H:%M:%S")
            except Exception:
                continue  # no usable time: keep it
            if added < limit:
                old.append(key)
        if not old:
            return 0
        for key in old:
            del data[key]
        if not _save_favorites(data):
            return 0
        rebuild_bouquet()
        return len(old)
    except Exception as e:
        _log("favourites purge error: %s" % e)
        return 0


def add_favorite(feed, service_ref):
    """Record an opened feed as a favourite (JSON + bouquet).

    Returns True when the feed was newly added, False when it was
    already a favourite (or on error). Never raises.
    """
    global _last_save_errno
    _last_save_errno = None
    try:
        feed = feed or {}
        key = feed_key(feed)
        if not key:
            return False
        ref = _safe_text(service_ref).strip()
        data = load_favorites()
        if not ref and key not in data:
            # v1.0.14: a favourite with no service reference can
            # never reach the bouquet (rebuild_bouquet skips
            # ref-less entries) — do not create a JSON entry that
            # can never be displayed. The caller passes "" when
            # the scan found no service (fast-open scan False).
            _log("add_favorite skipped: empty service_ref for %s" % key)
            return False
        if key in data:
            # Already a favourite — keep the ORIGINAL search time
            # (order position), but update the service reference
            # when it changed (same feed re-searched), then rebuild
            # the bouquet from the JSON so the order stays right.
            # opening it again restarts its 12 hours
            data[key]["added"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if ref:
                data[key]["service_ref"] = ref
            _save_favorites(data)
            rebuild_bouquet()
            return False
        entry = {
            "name": _safe_text(feed.get("name", "")).strip(),
            "display_name": _display_name(feed),
            "sat": _safe_text(feed.get("sat", "")).strip(),
            "position": _safe_text(feed.get("position", "")).strip(),
            "freq": _safe_text(feed.get("freq", "")).strip(),
            "pol": _safe_text(feed.get("pol", "")).strip(),
            "sr": _safe_text(feed.get("sr", "")).strip(),
            "feed_id": _clean_feed_id(feed.get("feed_id", "")),
            "service_ref": ref,
            "added": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        data[key] = entry
        if not _save_favorites(data):
            _log("add_favorite FAILED to save %s (errno=%s)" % (
                key, last_save_errno()))
            return False
        _log("add_favorite: %s -> %s" % (key, ref))
        # v1.0.11: rebuild the bouquet from the JSON (source of
        # truth), ordered by satellite then search time — never
        # appends out of order and never drops an entry.
        rebuild_bouquet()
        return True
    except Exception:
        return False


def _display_name(feed):
    try:
        name = _clean_feed_id(feed.get("feed_id", ""))
        if not name:
            name = _safe_text(feed.get("name", "")).strip()
        if not name:
            name = "Feed"
        if len(name) > 100:
            name = name[:97] + "..."
        return name
    except Exception:
        return "Feed"


# ============================================================
# v1.0.18 — searched feeds, first-seen times, list settings.
#
# Three small JSON files in the storage dir (same storage-path
# rules as the favourites file, so a full /media/hdd is skipped):
#   Online4TechFeeds_searched.json   {feed_key: "YYYY-MM-DD HH:MM:SS"}
#       first time the feed was OPENED (fast-open). The list
#       colours searched feeds yellow.
#   Online4TechFeeds_firstseen.json  {feed_key: "YYYY-MM-DD HH:MM:SS"}
#       first time the feed APPEARED in a downloaded list. The
#       list sorts by this (newest first); the source dt is the
#       fallback and the tiebreak.
#   Online4TechFeeds_settings.json   {"fav_sats": [...], "feed_type": ...}
#       list filters from the Options menu.
# Pure stdlib, Python 2/3 compatible.
# ============================================================
SEARCHED_FILE = "Online4TechFeeds_searched.json"
FIRSTSEEN_FILE = "Online4TechFeeds_firstseen.json"
SETTINGS_FILE = "Online4TechFeeds_settings.json"


def _load_json_dict(filename):
    """Load a small {str: ...} JSON dict from the storage dir.
    {} on any error. A corrupt file is renamed aside (like the
    favourites file) so the loss is visible, not silent."""
    try:
        path = storage_path(filename)
    except Exception:
        return {}
    try:
        if not os.path.exists(path):
            return {}
        with io.open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
        return {}
    except Exception as e:
        _log("%s load error (%s): %s — preserving corrupt file"
             % (filename, path, e))
        try:
            bad = "%s.corrupt-%s" % (
                path, datetime.now().strftime("%Y%m%d_%H%M%S"))
            os.rename(path, bad)
        except Exception:
            pass
        return {}


def _save_json_dict(filename, data):
    """Write a small JSON dict to the storage dir. True on success."""
    try:
        path = storage_path(filename)
        d = os.path.dirname(path)
        if d and not os.path.exists(d):
            try:
                os.makedirs(d)
            except Exception:
                pass
        with io.open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        return True
    except Exception as e:
        _log("%s save error: %s" % (filename, e))
        return False


def load_searched():
    """{feed_key: first-searched datetime string} ({} when none)."""
    return _load_json_dict(SEARCHED_FILE)


def load_searched_keys():
    """Set of searched feed keys."""
    try:
        return set(load_searched().keys())
    except Exception:
        return set()


def mark_searched(feed):
    """Record a feed (dict) as searched, keeping the ORIGINAL
    first-searched time on re-open. True when newly recorded."""
    try:
        key = feed_key(feed)
        if not key:
            return False
        return mark_searched_key(key)
    except Exception:
        return False


def mark_searched_key(key):
    """Record a feed key as searched. True when newly recorded."""
    try:
        key = _safe_text(key).strip()
        if not key:
            return False
        data = load_searched()
        if key in data:
            return False
        data[key] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return _save_json_dict(SEARCHED_FILE, data)
    except Exception:
        return False


def load_first_seen():
    """{feed_key: first-seen datetime string} ({} when none)."""
    return _load_json_dict(FIRSTSEEN_FILE)


def save_first_seen(data):
    """Persist the first-seen map (pruned by the caller)."""
    try:
        if not isinstance(data, dict):
            return False
        return _save_json_dict(FIRSTSEEN_FILE, data)
    except Exception:
        return False


def load_bouquet_feed_keys():
    """Feed keys whose service reference is in the "Online4Tech
    Feeds" bouquet file. The bouquet is rebuilt from the
    favourites JSON, so this is normally the same set as
    load_favorite_keys(); reading the bouquet file itself is
    what makes past searches show yellow even if the JSON was
    replaced. Falls back to all JSON keys when the bouquet file
    is missing or empty. Never raises."""
    try:
        data = load_favorites()
        if not data:
            return set()
        refs = set()
        try:
            if os.path.exists(BOUQUET_FILE):
                with io.open(BOUQUET_FILE, "r", encoding="utf-8",
                             errors="ignore") as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith("#SERVICE "):
                            refs.add(line[len("#SERVICE "):].strip())
        except Exception:
            refs = set()
        if not refs:
            return set(data.keys())
        out = set()
        for key, entry in data.items():
            try:
                ref = _safe_text(entry.get("service_ref", "")).strip()
            except Exception:
                ref = ""
            if ref and ref in refs:
                out.add(key)
        return out
    except Exception:
        return set()


def load_settings():
    """List-filter settings with defaults. Never raises."""
    try:
        data = _load_json_dict(SETTINGS_FILE)
        fav_sats = data.get("fav_sats") or []
        if not isinstance(fav_sats, list):
            fav_sats = []
        fav_sats = [_safe_text(s).strip() for s in fav_sats
                    if _safe_text(s).strip()]
        feed_type = data.get("feed_type") or "both"
        if feed_type not in ("both", "4:2:0", "4:2:2"):
            feed_type = "both"
        return {"fav_sats": fav_sats, "feed_type": feed_type,
                "hide_biss": bool(data.get("hide_biss", True)),
                "important_toast": bool(data.get("important_toast", True)),
                "newfeed_toast": bool(data.get("newfeed_toast", True))}
    except Exception:
        return {"fav_sats": [], "feed_type": "both", "hide_biss": True,
                "important_toast": True, "newfeed_toast": True}


def save_settings(settings):
    """Persist list-filter settings. True on success."""
    try:
        settings = settings or {}
        fav_sats = settings.get("fav_sats") or []
        if not isinstance(fav_sats, list):
            fav_sats = []
        feed_type = settings.get("feed_type") or "both"
        if feed_type not in ("both", "4:2:0", "4:2:2"):
            feed_type = "both"
        merged = load_settings()
        merged.update(settings)
        return _save_json_dict(SETTINGS_FILE, {
            "fav_sats": [_safe_text(s).strip() for s in fav_sats
                         if _safe_text(s).strip()],
            "feed_type": feed_type,
            "hide_biss": bool(merged.get("hide_biss", True)),
            "important_toast": bool(merged.get("important_toast", True)),
            "newfeed_toast": bool(merged.get("newfeed_toast", True)),
        })
    except Exception:
        return False
