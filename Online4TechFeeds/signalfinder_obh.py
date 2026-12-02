# -*- coding: utf-8 -*-
"""
Signalfinder for Online4TechFeeds - OpenBlackHole - v59.1 FINAL
- FIX: restart_emulator with subprocess.Popen (no os.system crash)
- FIX: SIGTERM then SIGKILL (no duplicate OSCam)
- FIX: deduplication of emu processes
- FIX: _find_sat_index with more position formats
- FIX: fallback sat_idx by name
- FIX: _do_close with GLOBAL timer (callback runs reliably)
- FIX: restart_after_close ALWAYS runs
- FIX: auto retune service AFTER emulator restart
- FIX: OOM prevention
- NEW: save_service_reference for M3U export
- v59.1: display_name field for cleaner M3U channel names
- v59.1: better feed_key sanitization
"""

import sys
import os
import re
import time
import glob
import signal
import binascii
import subprocess
import json
import io
from array import array
from datetime import datetime
from enigma import (
    eDVBFrontendParametersSatellite,
    eTimer,
    eServiceReference,
    iServiceInformation,
    eComponentScan,
)
from Components.NimManager import nimmanager
from Components.config import config
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Screens.ServiceScan import ServiceScan
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.Pixmap import Pixmap

try:
    from Tools.Directories import resolveFilename, SCOPE_PLUGINS
    _PLUGIN_DIR = resolveFilename(SCOPE_PLUGINS, "Extensions/Online4TechFeeds")
except:
    _PLUGIN_DIR = "/usr/lib/enigma2/python/Plugins/Extensions/Online4TechFeeds"


def log_debug(msg):
    try:
        with open("/tmp/Online4TechFeeds.log", "a") as f:
            f.write("[Signalfinder-OBH] %s\n" % msg)
    except:
        pass


def _safe_text(value):
    try:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        try:
            if isinstance(value, unicode):
                return value.encode("utf-8", "ignore")
        except NameError:
            pass
        if isinstance(value, bytes):
            return value
        try:
            return str(value)
        except:
            return ""
    except:
        return ""


# ============================================================
# Helpers
# ============================================================
def _pol_to_int(pol_str):
    pol_str = str(pol_str).upper().strip()
    if pol_str == "H":
        return eDVBFrontendParametersSatellite.Polarisation_Horizontal
    elif pol_str == "V":
        return eDVBFrontendParametersSatellite.Polarisation_Vertical
    elif pol_str == "L":
        return eDVBFrontendParametersSatellite.Polarisation_CircularLeft
    elif pol_str == "R":
        return eDVBFrontendParametersSatellite.Polarisation_CircularRight
    return eDVBFrontendParametersSatellite.Polarisation_Horizontal


def _position_to_int(position_str):
    """
    v59: 160 -> 160 (not 1600)
    """
    try:
        s = str(position_str).strip()
        if not s:
            return 0
        pos = float(s)
        if '.' in s:
            return int(round(pos * 10))
        return int(pos)
    except:
        return 0


def _get_tuner():
    for slot in nimmanager.nim_slots:
        if slot.isCompatible("DVB-S"):
            mode = None
            try:
                if hasattr(slot, 'config') and hasattr(slot.config, 'dvbs'):
                    mode = slot.config.dvbs.configMode.value
            except:
                pass
            if mode is None:
                try:
                    mode = slot.config_mode
                except:
                    pass
            if mode not in ("loopthrough", "satposdepends", "nothing"):
                return slot.slot
    return None


def _normalize_name(s):
    return str(s).upper().replace(" ", "").replace("(", "").replace(")", "").replace("-", "").replace(".", "").replace("°", "")


def _find_sat_index(feid, satpos, sat_name=""):
    """
    v59: پیدا کردن sat_idx با فرمت‌های بیشتر
    """
    try:
        sat_list = nimmanager.getSatListForNim(feid)
        if not sat_list:
            log_debug("no sat list for nim %d" % feid)
            return None

        log_debug("=== SAT LIST for nim %d (total=%d) ===" % (feid, len(sat_list)))
        for idx, sat in enumerate(sat_list[:30]):
            log_debug("  sat[%d] = %s" % (idx, str(sat)))

        pos_variants = set()
        try:
            sp = int(satpos)
            pos_variants.add(sp)
            pos_variants.add(sp * 10)
            pos_variants.add(sp * 100)
            if sp >= 360:
                pos_variants.add(sp // 10)
                pos_variants.add(sp // 100)
            pos_variants.add(sp % 3600)
            pos_variants.add(sp % 360)
        except:
            pass

        log_debug("pos_variants = %s" % str(sorted(pos_variants)))

        matches = []
        for idx, sat in enumerate(sat_list):
            try:
                sat_pos_raw = sat[0]
                if isinstance(sat_pos_raw, str):
                    sat_pos = int(float(sat_pos_raw))
                else:
                    sat_pos = int(sat_pos_raw)

                matched = False
                for pv in pos_variants:
                    if sat_pos == pv:
                        matched = True
                        break
                    if pv != 0 and (sat_pos // 10 == pv or sat_pos * 10 == pv):
                        matched = True
                        break

                if matched:
                    sat_name_str = sat[1] if len(sat) > 1 else ""
                    matches.append((idx, sat_pos, sat_name_str))
                    log_debug("  MATCH: idx=%d pos=%d name=%s" % (idx, sat_pos, sat_name_str))
            except Exception as e:
                continue

        if not matches:
            log_debug("no sat found for pos=%d (tried %s)" % (satpos, str(sorted(pos_variants))))
            return None

        if len(matches) == 1:
            log_debug("found unique sat idx=%d pos=%d name=%s" % (
                matches[0][0], matches[0][1], matches[0][2]))
            return matches[0][0]

        log_debug("multiple sats match (%d), using name='%s'" % (len(matches), sat_name))

        target_norm = _normalize_name(sat_name)
        for idx, pos, name in matches:
            name_norm = _normalize_name(name)
            for word in target_norm.split():
                if len(word) >= 3 and word in name_norm:
                    log_debug("MATCH by word '%s': idx=%d name=%s" % (word, idx, name))
                    return idx

        pos_number = int(satpos) // 100
        pos_decimal = int(satpos) % 100

        for idx, pos, name in matches:
            name_upper = str(name).upper()
            name_numbers = re.findall(r'\d+', name_upper)

            if str(pos_number) in name_numbers:
                if pos_decimal == 0:
                    log_debug("MATCH by int+decimal0: idx=%d name=%s" % (idx, name))
                    return idx
                else:
                    dec_str = str(pos_decimal).rstrip('0')
                    if dec_str and dec_str in ''.join(name_numbers):
                        log_debug("MATCH by decimal: idx=%d name=%s" % (idx, name))
                        return idx

        log_debug("WARNING: no name match, using first: idx=%d name=%s" % (
            matches[0][0], matches[0][2]))
        return matches[0][0]

    except Exception as e:
        import traceback
        log_debug("_find_sat_index error: %s" % str(e))
        log_debug(traceback.format_exc())
    return None


# ============================================================
# BISS
# ============================================================
def _find_softcam_key():
    paths = [
        "/etc/tuxbox/config/oscam-emu",
        "/etc/tuxbox/config/oscam-trunk",
        "/etc/tuxbox/config/oscam",
        "/etc/tuxbox/config/ncam",
        "/etc/tuxbox/config/gcam",
        "/etc/tuxbox/config",
        "/etc",
        "/usr/keys",
        "/var/keys",
    ]

    for version_file, marker in [
        ("/tmp/.oscam/oscam.version", "configdir:"),
        ("/tmp/.ncam/ncam.version", "configdir:"),
        ("/tmp/.gcam/gcam.version", "configdir:"),
    ]:
        if os.path.exists(version_file):
            try:
                with open(version_file, "r") as f:
                    data = f.readlines()
                for line in data:
                    if marker in line.lower():
                        cfgdir = line.split(":")[1].strip()
                        paths.insert(0, cfgdir)
                        break
            except:
                pass

    for path in paths:
        softcamkey = os.path.join(path, "SoftCam.Key")
        if os.path.exists(softcamkey):
            log_debug("found SoftCam.Key: %s" % softcamkey)
            return softcamkey

    log_debug("SoftCam.Key not found, fallback /usr/keys/SoftCam.Key")
    return "/usr/keys/SoftCam.Key"


def _find_all_softcam_keys():
    """Return ALL existing SoftCam.Key files on the box (one per emu
    config dir), in the same search order as _find_softcam_key(): the
    running emu's config dir first (from its .version file), then
    oscam-emu, oscam-trunk, oscam, ncam, gcam, /etc/tuxbox/config,
    /etc, /usr/keys, /var/keys. The list is deduplicated (the same
    file reached via two paths -- e.g. a symlink -- counts once) and
    contains only paths that EXIST; no new SoftCam.Key files are
    created. The first entry is the same path _find_softcam_key()
    returns. NOTE: the search list below must mirror
    _find_softcam_key() exactly."""
    paths = [
        "/etc/tuxbox/config/oscam-emu", "/etc/tuxbox/config/oscam-trunk",
        "/etc/tuxbox/config/oscam", "/etc/tuxbox/config/ncam",
        "/etc/tuxbox/config/gcam", "/etc/tuxbox/config",
        "/etc", "/usr/keys", "/var/keys",
    ]
    for version_file, marker in [
        ("/tmp/.oscam/oscam.version", "configdir:"),
        ("/tmp/.ncam/ncam.version", "configdir:"),
        ("/tmp/.gcam/gcam.version", "configdir:"),
    ]:
        if os.path.exists(version_file):
            try:
                with open(version_file, "r") as f:
                    data = f.readlines()
                for line in data:
                    if marker in line.lower():
                        cfgdir = line.split(":")[1].strip()
                        paths.insert(0, cfgdir)
                        break
            except:
                pass
    found = []
    seen = set()
    for path in paths:
        k = os.path.join(path, "SoftCam.Key")
        if not os.path.exists(k):
            continue
        real = os.path.realpath(k)
        if real in seen:
            continue
        seen.add(real)
        found.append(k)
    return found


def _append_key_to_all_files(keystr, datastr):
    """Append a BISS key line to EVERY existing SoftCam.Key file on the
    box, so whichever emu the user runs finds the key ready. A file
    that already contains the exact key line is skipped, so a key is
    never duplicated in any file. Returns (ok, n_present, n_written):
    ok is True when the key is present in at least one file
    afterwards; n_present is how many files contain the key;
    n_written is how many files were appended to by this call. No new
    SoftCam.Key files are created -- only files found by
    _find_all_softcam_keys() are touched."""
    n_present = 0
    n_written = 0
    for kp in _find_all_softcam_keys():
        try:
            try:
                with open(kp, "r") as f:
                    if keystr in f.read():
                        n_present += 1
                        continue
            except Exception:
                pass
            if not os.path.exists(kp):
                continue
            with open(kp, "a") as f:
                f.write(datastr)
            n_present += 1
            n_written += 1
        except Exception as e:
            log_debug("write SoftCam.Key %s err: %s" % (kp, str(e)))
    log_debug("BISS key in %d SoftCam.Key file(s), %d newly written" % (n_present, n_written))
    return (n_present > 0), n_present, n_written


_crc_table = array("L")
for _byte in range(256):
    _crc = 0
    _b = _byte
    for _bit in range(8):
        if (_b ^ _crc) & 1:
            _crc = (_crc >> 1) ^ 0xEDB88320
        else:
            _crc >>= 1
        _b >>= 1
    _crc_table.append(_crc)


def _crc32(data):
    value = 0x2600 ^ 0xffffffff
    for ch in data:
        if isinstance(ch, int):
            value = _crc_table[(ch ^ value) & 0xff] ^ (value >> 8)
        else:
            value = _crc_table[(ord(ch) ^ value) & 0xff] ^ (value >> 8)
    return value ^ 0xffffffff


def _get_hash_from_ref(ref):
    try:
        sid = ref.getUnsignedData(1)
        tsid = ref.getUnsignedData(2)
        onid = ref.getUnsignedData(3)
        namespace = ref.getUnsignedData(4) | 0xA0000000

        if namespace & 0xFFFF == 0:
            data = "%04X%04X%04X%08X" % (sid, tsid, onid, namespace)
        else:
            data = "%04X%08X" % (sid, namespace)
        return _crc32(binascii.unhexlify(data))
    except Exception as e:
        log_debug("_get_hash_from_ref err: %s" % str(e))
        return None


def _get_hash(session):
    ref = session.nav.getCurrentlyPlayingServiceReference()
    if ref is None:
        return None
    return _get_hash_from_ref(ref)


def _get_orb(session):
    ref = session.nav.getCurrentlyPlayingServiceReference()
    if ref is None:
        return "?"
    orbpos = ref.getUnsignedData(4) >> 16
    if orbpos == 0xFFFF:
        return "C"
    elif orbpos == 0xEEEE:
        return "T"
    else:
        if orbpos > 1800:
            orbpos = 3600 - orbpos
            h = "W"
        else:
            h = "E"
        return ("%d.%d%s") % (orbpos / 10, orbpos % 10, h)


def _clean_cw(cw):
    cw = re.sub(r'[^0-9A-Fa-f]', '', str(cw or '')).upper()
    if re.match(r'^[0-9A-F]{16}$', cw):
        return cw
    return ""


def _get_service_info(session):
    try:
        from ServiceReference import ServiceReference
        ref = session.nav.getCurrentlyPlayingServiceReference()
        if ref is None:
            return {"name": "Unknown", "orb": "?"}
        name = ServiceReference(ref).getServiceName()
        orb = _get_orb(session)
        return {"name": name, "orb": orb}
    except Exception as e:
        log_debug("_get_service_info error: %s" % str(e))
        return {"name": "Unknown", "orb": "?"}


def _format_freq_from_feed(feed):
    try:
        freq = str(feed.get("freq", "")).strip()
        pol = str(feed.get("pol", "")).strip().upper()
        sr = str(feed.get("sr", "")).strip()
        if not freq:
            return ""
        return "%s %s %s" % (freq, pol, sr)
    except:
        return ""


def _save_biss_key_directly(session, softcam_path, cw):
    from ServiceReference import ServiceReference

    service = session.nav.getCurrentService()
    info = service and service.info()
    orb = _get_orb(session)

    if orb == "21.5E" or orb == "21.6E":
        if info is None:
            return False, ""
        sid = info.getInfo(iServiceInformation.sSID)
        vpid = info.getInfo(iServiceInformation.sVideoPID)
        sid_part = "{:04X}".format(sid)
        vpid_part = "{:04X}".format(vpid)
        keystr = "F %s%s 00 %s" % (sid_part, vpid_part, cw)
    else:
        h = _get_hash(session)
        if h is None:
            return False, ""
        keystr = "F %08X 00 %s" % (h, cw)

    try:
        ref = session.nav.getCurrentlyPlayingServiceReference()
        name = ServiceReference(ref).getServiceName() if ref else "Unknown"
    except:
        name = "Unknown"

    datastr = "\n%s ; Added by Online4Tech Feeds on %s for %s at %s ; Edited by Online4Tech Feeds" % (
        keystr, datetime.now(), name, orb)

    # v1.0.12: write to ALL SoftCam.Key files (all emus), not just the
    # primary one -- whichever emu runs finds the key ready.
    # softcam_path is the primary file; it is always included in the
    # list _find_all_softcam_keys() returns.
    ok, _n_present, _n_written = _append_key_to_all_files(keystr, datastr)
    if ok:
        log_debug("BISS key written: %s" % keystr)
        return True, keystr
    log_debug("BISS key write failed: no SoftCam.Key file accepted it")
    return False, ""


# ============================================================
# ⭐ v59.1: Save Service Reference for M3U (with display_name)
# ============================================================
def _orb_for_ref(ref):
    """Orbital position string (e.g. '13.0E') for a service reference."""
    try:
        op = ref.getUnsignedData(4) >> 16
        if op == 0xFFFF:
            return "C"
        elif op == 0xEEEE:
            return "T"
        else:
            if op > 1800:
                op = 3600 - op
                h = "W"
            else:
                h = "E"
            return ("%d.%d%s") % (op // 10, op % 10, h)
    except Exception as e:
        log_debug("_orb_for_ref err: %s" % str(e))
        return "?"


def _save_biss_key_for_ref(session, softcam_path, cw, ref):
    """Write the BISS CW key for an explicit service reference (the feed
    service found by the scan) BEFORE zapping to it. Returns (True, keystr)
    on success (or when the key is already in the file). Returns
    (False, "") when the key cannot be written before the zap: the
    21.5E/21.6E variant needs the video PID, which is only known after
    tuning, so that case falls back to the post-zap write. Writing the
    key before the zap means the softcam finds it on its first ECM
    request, so no emu restart and no retune are needed (fast path)."""
    from ServiceReference import ServiceReference
    try:
        cw = _clean_cw(cw)
        if not cw:
            return False, ""
        if ref is None:
            return False, ""
        orb = _orb_for_ref(ref)
        # 21.5E/21.6E uses SID+VPID — VPID is only known after tuning.
        if orb == "21.5E" or orb == "21.6E":
            log_debug("_save_biss_key_for_ref: 21.5E needs VPID, defer to post-zap")
            return False, ""
        h = _get_hash_from_ref(ref)
        if h is None:
            log_debug("_save_biss_key_for_ref: hash is None")
            return False, ""
        keystr = "F %08X 00 %s" % (h, cw)
        log_debug("pre-zap key: hash=%08X orb=%s softcam=%s" % (h, orb, softcam_path))
        try:
            name = ServiceReference(ref).getServiceName() or "Unknown"
        except:
            name = "Unknown"
        datastr = "\n%s ; Added by Online4Tech Feeds on %s for %s at %s ; Edited by Online4Tech Feeds" % (
            keystr, datetime.now(), name, orb)
        # v1.0.12: write to ALL SoftCam.Key files (all emus), not just
        # the primary one. _append_key_to_all_files skips files that
        # already contain the key, so this never duplicates a key in
        # any file. softcam_path is the primary file; it is always
        # included in the list _find_all_softcam_keys() returns.
        ok, _n_present, _n_written = _append_key_to_all_files(keystr, datastr)
        if not ok:
            log_debug("BISS key write failed (pre-zap): no SoftCam.Key file accepted it")
            return False, ""
        log_debug("BISS key written to %d SoftCam.Key file(s) (pre-zap)" % _n_present)
        # v1.0.11: VERIFY the key line is really in the file before
        # claiming success — a silent write failure (full disk,
        # read-only mount) must not be mistaken for a working
        # pre-zap write. The receiver log then proves which branch
        # ran (verified pre-zap vs pusher fallback).
        try:
            with open(softcam_path, "r") as f:
                if keystr in f.read():
                    log_debug("BISS key written + VERIFIED (pre-zap): %s" % keystr)
                    return True, keystr
            log_debug("BISS key write NOT verified in file (pre-zap): %s" % keystr)
            return False, ""
        except Exception as e:
            log_debug("BISS key verify err (pre-zap): %s" % str(e))
            return False, ""
    except Exception as e:
        log_debug("_save_biss_key_for_ref err: %s" % str(e))
        return False, ""


# v1.0.14 disk-full warning (shown once per process).
_disk_full_warned = False


def _show_disk_full_warning(session):
    """Tell the user the receiver disk is full (ENOSPC), once.

    Fires when a services/favourites write fails with errno 28.
    The user must free space (recordings, timeshift, picons) —
    until then nothing can be saved (web player stays empty,
    bouquet stays empty). Returns True when the box was shown.
    """
    global _disk_full_warned
    if _disk_full_warned:
        return False
    _disk_full_warned = True
    try:
        log_debug("disk full (ENOSPC): showing warning to user")
    except Exception:
        pass
    try:
        if session is not None:
            session.open(MessageBox,
                "Receiver disk is full!\n\n"
                "The feed could not be saved (no space left).\n"
                "Free space on the hard disk — delete recordings,\n"
                "timeshift files or picons — then scan again.\n\n"
                "القرص ممتلئ!\n"
                "لا توجد مساحة لحفظ الفيد. احذف تسجيلات أو ملفات\n"
                "التايم شيفت أو البيكونات ثم أعد البحث.",
                MessageBox.TYPE_ERROR, timeout=15)
            return True
    except Exception as e:
        try:
            log_debug("disk-full warning err: %s" % str(e))
        except Exception:
            pass
    return False


def _services_path():
    """Path of the scanned-services JSON (v1.0.14).

    Uses the shared storage helper (favorites.get_storage_dir):
    the first candidate that exists, is writable AND has > 1 MB
    free — so a full /media/hdd (0 bytes free) is skipped for
    /media/mmcblk1p5, and the plugin, the webserver and the
    favourites all resolve to the SAME directory. Falls back to
    the plugin dir when no external storage has space.
    """
    try:
        try:
            from . import favorites as _o4t_favorites
        except Exception:
            import favorites as _o4t_favorites
        if _o4t_favorites is not None:
            return _o4t_favorites.storage_path(
                "Online4TechFeeds_services.json")
    except Exception:
        pass
    try:
        _d = os.path.dirname(os.path.abspath(__file__))
    except Exception:
        _d = "/usr/lib/enigma2/python/Plugins/Extensions/Online4TechFeeds"
    return os.path.join(_d, "Online4TechFeeds_services.json")


def save_service_reference(session, feed, service_ref):
    """Record a scanned feed service (web player + M3U + favourite).

    v1.0.13: the services file is the user's scanned-feeds history —
    it ACCUMULATES and is never deleted (the old auto-cleanup wiped
    it). The favourite is recorded even if the services file cannot
    be written, so a bad /media/hdd can never lose the bouquet.
    """
    try:
        log_debug("=== save_service_reference START ===")
        log_debug("service_ref: %s" % service_ref)
        log_debug("feed_id: %s" % feed.get("feed_id", ""))
        log_debug("feed name: %s" % feed.get("name", ""))

        services_path = _services_path()
        services_dir = os.path.dirname(services_path)
        if services_dir and not os.path.exists(services_dir):
            try:
                os.makedirs(services_dir)
            except Exception as e:
                log_debug("mkdir error: %s" % str(e))

        services = {}
        if os.path.exists(services_path):
            try:
                with io.open(services_path, "r", encoding="utf-8") as f:
                    services = json.load(f)
            except Exception as e:
                log_debug("JSON read error: %s" % str(e))
                services = {}

        feed_key = feed.get("feed_id", "").strip()
        if not feed_key:
            feed_key = feed.get("name", "").strip()
        if not feed_key:
            feed_key = "feed_%s" % datetime.now().strftime("%Y%m%d_%H%M%S")

        feed_key = feed_key.replace(" ", "_").replace("/", "_")
        feed_key = re.sub(r'[^\w\-]', '_', feed_key)
        feed_key = feed_key[:80]

        display_name = feed.get("feed_id", "").strip()
        if not display_name:
            display_name = feed.get("name", "").strip()

        if len(display_name) > 100:
            display_name = display_name[:97] + "..."

        services[feed_key] = {
            "service_ref": str(service_ref),
            "name": feed.get("name", "Unknown Feed"),
            "display_name": display_name,
            "sat": feed.get("sat", ""),
            "position": feed.get("position", ""),
            "freq": feed.get("freq", ""),
            "pol": feed.get("pol", ""),
            "sr": feed.get("sr", ""),
            "cw": feed.get("cw", ""),
            "feed_id": feed.get("feed_id", ""),
            # v1.0.13: snapshot picture URL for the web player
            # ("" when the feed has none — no broken image).
            "image": feed.get("image", ""),
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        wrote = False
        try:
            with io.open(services_path, "w", encoding="utf-8") as f:
                json.dump(services, f, indent=2, ensure_ascii=False)
            wrote = True
        except Exception as e:
            # v1.0.14: a full disk (ENOSPC, errno 28) must be
            # VISIBLE to the user, not a silent log line — until
            # space is freed the web player and the bouquet stay
            # empty. Other write errors stay log-only.
            log_debug("services write error: %s (errno=%s)" % (
                str(e), getattr(e, "errno", None)))
            try:
                if isinstance(e, OSError) and e.errno == 28:
                    _show_disk_full_warning(session)
            except Exception:
                pass

        # v1.0.13: favourite is FIRST-CLASS — record it even when
        # the services file could not be written, so the bouquet
        # never depends on /media/hdd being healthy.
        try:
            try:
                from . import favorites as _o4t_favorites
            except Exception:
                import favorites as _o4t_favorites
            if _o4t_favorites is not None:
                _fav_ok = _o4t_favorites.add_favorite(feed, str(service_ref))
                log_debug("add_favorite result: %s (ref=%s)" % (
                    _fav_ok, str(service_ref)))
                try:
                    if not _fav_ok and _o4t_favorites.last_save_errno() == 28:
                        _show_disk_full_warning(session)
                except Exception:
                    pass
        except Exception as e:
            log_debug("add favourite err: %s" % str(e))
        log_debug("Service saved: %s (total=%d, wrote=%s, path=%s)" % (
            feed_key, len(services), wrote, services_path))
        return wrote

    except Exception as e:
        log_debug("save_service_reference error: %s" % str(e))
        import traceback
        log_debug(traceback.format_exc())
        # Even on an unexpected error, still try the favourite so
        # the bouquet is not lost.
        try:
            try:
                from . import favorites as _o4t_favorites
            except Exception:
                import favorites as _o4t_favorites
            if _o4t_favorites is not None:
                _o4t_favorites.add_favorite(feed, str(service_ref))
        except Exception:
            pass
        return False


# ============================================================
# v59: Restart emulator - subprocess.Popen, no crash, no dup
# ============================================================
def _pid_is_gone(pid):
    """True when a pid no longer exists, or is a zombie waiting to
    be reaped (os.kill(pid, 0) still answers for zombies, so check
    /proc/<pid>/stat state == 'Z'). Any read error -> gone."""
    try:
        with open("/proc/%d/stat" % pid, "r") as f:
            stat = f.read()
        rparen = stat.rfind(")")
        if rparen != -1:
            fields = stat[rparen + 2:].split()
            if fields and fields[0] == "Z":
                return True
        return False
    except Exception:
        return True


def _wait_pids_gone(pids, timeout_s):
    """Poll every 100 ms until every pid in `pids` is gone.
    Never waits longer than timeout_s (the old fixed sleep).
    Returns the seconds actually waited."""
    start = time.time()
    deadline = start + timeout_s
    while True:
        alive = False
        for pid in pids:
            if not _pid_is_gone(pid):
                alive = True
                break
        if not alive:
            return time.time() - start
        remaining = deadline - time.time()
        if remaining <= 0:
            return time.time() - start
        time.sleep(0.1 if remaining > 0.1 else remaining)


def _wait_emu_up(exe_paths, emu_keywords, timeout_s):
    """Poll every 100 ms until some /proc process runs one of
    `exe_paths` with a comm matching an emu keyword (the relaunched
    EMU is really up). Never waits longer than timeout_s.
    Returns the seconds actually waited."""
    wanted = set(exe_paths)
    start = time.time()
    deadline = start + timeout_s
    while True:
        try:
            for proc_dir in glob.glob("/proc/[0-9]*"):
                try:
                    exe_real = os.readlink(os.path.join(proc_dir, "exe"))
                except Exception:
                    continue
                if exe_real not in wanted:
                    continue
                try:
                    with open(os.path.join(proc_dir, "comm"), "r") as f:
                        comm = f.read().strip().lower()
                except Exception:
                    continue
                for kw in emu_keywords:
                    if kw in comm:
                        return time.time() - start
        except Exception:
            pass
        remaining = deadline - time.time()
        if remaining <= 0:
            return time.time() - start
        time.sleep(0.1 if remaining > 0.1 else remaining)


def restart_emulator():
    emu_keywords = ["oscam", "ncam", "cccam", "mgcamd", "gbox",
                    "wicardd", "camd", "emu", "cam"]

    found_pids = []
    for proc_dir in glob.glob("/proc/[0-9]*"):
        try:
            pid = int(os.path.basename(proc_dir))
            comm_path = os.path.join(proc_dir, "comm")
            if not os.path.exists(comm_path):
                continue
            with open(comm_path, "r") as f:
                comm = f.read().strip()

            comm_lower = comm.lower()
            is_emu = False
            for kw in emu_keywords:
                if kw in comm_lower:
                    is_emu = True
                    break
            if not is_emu:
                continue

            exe_path = os.path.join(proc_dir, "exe")
            try:
                exe_real = os.readlink(exe_path)
            except:
                exe_real = ""

            cmdline_path = os.path.join(proc_dir, "cmdline")
            cmdline = ""
            try:
                with open(cmdline_path, "rb") as f:
                    raw = f.read()
                cmdline = raw.replace(b"\x00", b" ").decode("utf-8", "ignore").strip()
            except:
                pass

            found_pids.append({
                "pid": pid, "comm": comm,
                "exe": exe_real, "cmdline": cmdline,
            })
        except Exception:
            continue

    if not found_pids:
        log_debug("restart_emulator: no emu pids found")
        return False

    log_debug("restart_emulator: found %d emu pids" % len(found_pids))

    # ⭐ SIGTERM first
    for info in found_pids:
        try:
            os.kill(info["pid"], signal.SIGTERM)
        except:
            pass

    # v1.0.17: poll instead of a fixed 2 s sleep — the emu
    # usually dies in ~100 ms. Cap stays 2 s.
    _elapsed = _wait_pids_gone([info["pid"] for info in found_pids], 2.0)
    log_debug("restart_emulator: SIGTERM wait %.2fs" % _elapsed)

    # ⭐ SIGKILL for leftovers
    for info in found_pids:
        try:
            os.kill(info["pid"], signal.SIGKILL)
        except:
            pass

    _elapsed = _wait_pids_gone([info["pid"] for info in found_pids], 1.0)
    log_debug("restart_emulator: SIGKILL wait %.2fs" % _elapsed)

    # ⭐ Deduplicate + Popen
    restarted = False
    started_exes = set()
    seen_cmds = set()
    for info in found_pids:
        exe = info["exe"]
        cmdline = info["cmdline"]

        if not exe or not os.path.exists(exe):
            continue

        if cmdline:
            cmd_parts = cmdline.split()
            if cmd_parts and cmd_parts[0] == exe:
                cmd_parts = cmd_parts[1:]
            if cmd_parts:
                full_cmd = [exe] + cmd_parts
            else:
                full_cmd = [exe]
        else:
            full_cmd = [exe]

        key = " ".join(full_cmd)
        if key in seen_cmds:
            log_debug("skip duplicate: %s" % key)
            continue
        seen_cmds.add(key)

        try:
            subprocess.Popen(
                full_cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True
            )
            log_debug("started: %s" % key)
            started_exes.add(exe)
            restarted = True
        except Exception as e:
            log_debug("Popen err for %s: %s" % (key, str(e)))

    if restarted:
        # v1.0.17: poll until the relaunched EMU is really in
        # /proc instead of a fixed 2 s sleep. Cap stays 2 s.
        _elapsed = _wait_emu_up(started_exes, emu_keywords, 2.0)
        log_debug("restart_emulator: emu up wait %.2fs" % _elapsed)

    return restarted


# ============================================================
# CAID check
# ============================================================
CAID_BISS = 0x2600
POLL_MS = 1000
POLL_MAX_TRIES = 30


def _service_has_biss(session):
    try:
        service = session.nav.getCurrentService()
        info = service and service.info()
        caids = info and info.getInfoObject(iServiceInformation.sCAIDs)
        return bool(caids and CAID_BISS in caids)
    except:
        return False


# ============================================================
# Global timers (v59: prevent GC)
# ============================================================
_success_close_timer = None
_restart_timer = None


# ============================================================
# Success screen - v59 FINAL
# ============================================================
class Online4TechFeedsSuccessScreen(Screen):
    skin = '''
    <screen name="Online4TechFeedsSuccess" position="center,center" size="750,280"
            title="Online4Tech Feeds" flags="wfNoBorder" backgroundColor="#0a0a1a">
        <widget name="line_top" position="30,10" size="690,3"
                font="Regular;1" transparent="0" backgroundColor="#00aaff" />
        <widget name="msg" position="0,20" size="750,45"
                font="Regular;30" transparent="1" foregroundColor="#00ff88"
                halign="center" valign="center" />
        <widget name="service_name" position="0,68" size="750,70"
                font="Regular;22" transparent="1" foregroundColor="#ffffff"
                halign="center" valign="center" />
        <widget name="freq_info" position="0,140" size="750,32"
                font="Regular;22" transparent="1" foregroundColor="#ffaa00"
                halign="center" valign="center" />
        <widget name="orbit" position="0,176" size="750,28"
                font="Regular;20" transparent="1" foregroundColor="#00ffff"
                halign="center" valign="center" />
        <widget name="cw_label" position="0,208" size="750,26"
                font="Regular;18" transparent="1" foregroundColor="#8888aa"
                halign="center" valign="center" />
        <widget name="line_bot" position="30,248" size="690,3"
                font="Regular;1" transparent="0" backgroundColor="#00aaff" />
    </screen>'''

    def __init__(self, session, msg="Key saved successfully!",
                 service_name="", freq_info="", orbit="", cw="", timeout=5,
                 on_close=None):
        Screen.__init__(self, session)
        self.on_close_cb = on_close
        self["line_top"] = Label("")
        self["line_bot"] = Label("")
        self["msg"] = Label("")
        self["service_name"] = Label(_safe_text(service_name))
        self["freq_info"] = Label(_safe_text(freq_info))
        self["orbit"] = Label(_safe_text("Satellite: %s" % orbit if orbit else ""))
        self["cw_label"] = Label(_safe_text("CW: %s" % cw if cw else ""))
        self.base_msg = msg
        self.countdown = timeout
        self["msg"].setText(_safe_text("%s  (%d)" % (self.base_msg, self.countdown)))
        self.timer = eTimer()
        try:
            self.timer_conn = self.timer.timeout.connect(self._tick)
        except:
            self.timer.callback.append(self._tick)
        self.timer.start(1000, False)

    def _tick(self):
        self.countdown -= 1
        if self.countdown <= 0:
            try:
                self.timer.stop()
            except:
                pass
            self._do_close()
        else:
            try:
                self["msg"].setText(_safe_text("%s  (%d)" % (self.base_msg, self.countdown)))
            except:
                pass

    def _do_close(self):
        """
        v59 FINAL:
        - callback in GLOBAL timer (prevents GC)
        - then close screen
        """
        global _success_close_timer

        log_debug("SuccessScreen._do_close called")

        if self.on_close_cb:
            cb = self.on_close_cb

            def run_cb():
                log_debug("run_cb: executing on_close callback")
                try:
                    cb()
                    log_debug("run_cb: callback finished OK")
                except Exception as e:
                    log_debug("run_cb error: %s" % str(e))
                    import traceback
                    log_debug(traceback.format_exc())

            _success_close_timer = eTimer()
            try:
                _success_close_timer.timeout.connect(run_cb)
            except:
                _success_close_timer.callback.append(run_cb)
            _success_close_timer.start(500, True)
            log_debug("run_cb: timer started (500ms)")
        else:
            log_debug("_do_close: no callback!")

        try:
            self.close()
        except Exception as e:
            log_debug("self.close err: %s" % str(e))


# ============================================================
# KeyPusher v59
# ============================================================
_pusher = None
# v1.0.9: single-shot timer that opens the fast-open ServiceScan
# after stopService() releases the tuner. Module-level so it is
# not garbage-collected before it fires.
_fast_open_timer = None
_fast_open_scan_started = 0


class _KeyPusher(object):
    def __init__(self, session, cw, feed=None, wait=False):
        self.session = session
        self.cw = cw
        self.feed = feed or {}
        # wait=True: manual scan flow — keep the success dialog.
        # wait=False (fast-open): skip it, open the feed directly.
        self.wait = wait
        self.tries = 0
        self.timer = eTimer()
        try:
            self.timer_conn = self.timer.timeout.connect(self._tick)
        except:
            self.timer.callback.append(self._tick)

    def start(self):
        self.timer.start(POLL_MS, True)

    def stop(self):
        """Stop the poll timer (a newer pusher replaces this one)."""
        try:
            self.timer.stop()
        except Exception:
            pass

    def _is_on_expected_transponder(self):
        try:
            if not self.feed:
                return True
            feed_freq = str(self.feed.get('freq', '')).strip()
            feed_sr = str(self.feed.get('sr', '')).strip()
            feed_pos = str(self.feed.get('position', '')).strip()

            service = self.session.nav.getCurrentService()
            if not service:
                return False
            feinfo = service.frontendInfo()
            if not feinfo:
                return False
            data = feinfo.getAll(True)
            if not data:
                return False

            current_freq_hz = data.get('frequency', 0)
            current_sr_hz = data.get('symbol_rate', 0)
            current_orb = data.get('orbital_position', 0)

            current_freq_khz = current_freq_hz // 1000
            current_sr_ksym = current_sr_hz // 1000

            try:
                if feed_freq and abs(int(current_freq_khz) - int(feed_freq)) > 3:
                    log_debug("mismatch freq: cur=%d exp=%s" % (current_freq_khz, feed_freq))
                    return False
            except:
                pass

            try:
                if feed_sr and abs(int(current_sr_ksym) - int(feed_sr)) > 10:
                    log_debug("mismatch sr: cur=%d exp=%s" % (current_sr_ksym, feed_sr))
                    return False
            except:
                pass

            try:
                if feed_pos:
                    exp_orb = _position_to_int(feed_pos)
                    if int(current_orb) != exp_orb:
                        log_debug("mismatch orb: cur=%d exp=%d" % (current_orb, exp_orb))
                        return False
            except:
                pass

            log_debug("OK: transponder matches")
            return True
        except Exception as e:
            log_debug("_is_on_expected_transponder err: %s" % str(e))
            return False

    def _is_cw_already_saved(self):
        try:
            softcam = _find_softcam_key()
            if not softcam or not os.path.exists(softcam):
                return False
            with open(softcam, "r") as f:
                content = f.read()
            return self.cw in content
        except:
            return False

    def _tick(self):
        global _pusher
        self.tries += 1
        if self.tries % 5 == 0:
            log_debug("KeyPusher waiting... tries=%d" % self.tries)

        if self.tries > 1:
            if not self._is_on_expected_transponder():
                log_debug("ABORT: wrong transponder")
                _pusher = None
                return

        if _service_has_biss(self.session):
            log_debug("BISS CAID found after %d tries" % self.tries)
            _pusher = None
            self._auto_save_and_restart()
        elif self.tries >= POLL_MAX_TRIES:
            log_debug("KeyPusher timeout, giving up")
            _pusher = None
        else:
            self.timer.start(POLL_MS, True)

    def _auto_save_and_restart(self):
        session = self.session

        if not self._is_on_expected_transponder():
            log_debug("ABORT save: wrong transponder")
            return

        if not _service_has_biss(session):
            log_debug("ABORT save: no BISS CAID")
            return

        if self._is_cw_already_saved():
            log_debug("SKIP: CW already in SoftCam.Key")
            return

        softcam = _find_softcam_key()
        if not softcam or not os.path.exists(softcam):
            log_debug("ABORT save: SoftCam.Key not found")
            return

        try:
            ok, keystr = _save_biss_key_directly(session, softcam, self.cw)
            if not ok:
                log_debug("save failed")
                return
        except Exception as e:
            import traceback
            log_debug("save key error: %s" % str(e))
            log_debug(traceback.format_exc())
            return

        info = _get_service_info(session)
        service_name = info.get("name", "")
        orb = info.get("orb", "?")
        freq_info = _format_freq_from_feed(self.feed)

        # ⭐ v59: restart_after_close with M3U save
        def restart_after_close():
            global _restart_timer
            log_debug("=== restart_after_close: START ===")

            # v1.0.10: restart the emu so it re-reads SoftCam.Key.
            # The v1.0.6 "retune is enough" assumption was wrong
            # for Liam's emu — it only picks up a newly written key
            # after a real restart (on v1.0.9 the feed stayed
            # encrypted until he restarted the emu by hand). The
            # pre-zap fast path stays restart-free (key written
            # BEFORE the zap, emu reads it on first ECM); only this
            # fallback pusher path restarts. A failed restart is
            # logged, never fatal — the retune below still runs.
            try:
                restarted = restart_emulator()
                log_debug("restart_after_close: emu restart=%s" % str(restarted))
            except Exception as e:
                log_debug("restart_after_close: restart err: %s" % str(e))

            # Stage 3: re-tune service
            try:
                if hasattr(session, 'nav') and session.nav:
                    ref = session.nav.getCurrentlyPlayingServiceReference()
                    if ref:
                        log_debug("re-tuning service...")
                        session.nav.playService(ref)
                        log_debug("service re-tuned OK")

                        # ⭐ Stage 4: ذخیره Service Reference برای M3U
                        try:
                            service_ref_str = ref.toString()
                            log_debug("service_ref_str = %s" % service_ref_str)
                            save_service_reference(session, self.feed, service_ref_str)
                            log_debug("M3U service reference saved")
                        except Exception as e:
                            log_debug("save_service_reference error: %s" % str(e))
                    else:
                        log_debug("no ref to retune")
                else:
                    log_debug("no session.nav")
            except Exception as e:
                log_debug("retune error: %s" % str(e))

            # 4:2:2 feeds: the receiver cannot show the picture, so
            # show the VLC stream URL for the service just tuned.
            try:
                if (self.feed or {}).get("format") == "4:2:2":
                    url = _stream_url_for_current_service(session)
                    if url:
                        session.open(Online4TechFeedsStreamScreen, url, self.feed)
                        log_debug("422 stream screen opened")
            except Exception as e:
                log_debug("422 stream screen err: %s" % str(e))

            log_debug("=== restart_after_close: DONE ===")

        # v1.0.11: in the fast-open flow (wait=False) do NOT show
        # the 5-second success dialog — it sits on top of the feed
        # and the user perceives it as "the plugin stayed open".
        # Run the restart+retune at once so the feed shows
        # fullscreen immediately. The manual scan flow (wait=True)
        # keeps the confirmation dialog.
        if not self.wait:
            log_debug("fast open: skipping success screen, restart now")
            restart_after_close()
            return
        try:
            session.open(Online4TechFeedsSuccessScreen,
                         "Key saved successfully!",
                         service_name,
                         freq_info,
                         orb,
                         self.cw,
                         5,
                         restart_after_close)
        except Exception as e:
            log_debug("Success screen error: %s" % str(e))
            restart_after_close()



# ============================================================
# 4:2:2 feeds — VLC stream
# ============================================================
# The receiver's Broadcom hardware decoder cannot decode 4:2:2
# chroma subsampling (no Enigma2 box can — only the old,
# discontinued AZBox could, for MPEG-2 SD). A 4:2:2 feed tunes
# and plays sound on the box, but the picture stays black.
# The practical way to watch it is VLC on a phone/PC: the box
# tunes the feed and VLC plays the OpenWebif stream
# (http://<box-ip>:8001/<service-ref>), decoding 4:2:2 in
# software. This screen shows that URL after the feed is tuned.
def _get_box_ip():
    """LAN IP of the receiver (no packets are sent)."""
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
        finally:
            try:
                s.close()
            except:
                pass
        if ip and not str(ip).startswith("127."):
            return str(ip)
    except:
        pass
    return ""


def _stream_url_for_service_ref(ref_str):
    """OpenWebif stream URL for a service reference."""
    try:
        ip = _get_box_ip()
        if not ip or not ref_str:
            return ""
        return "http://%s:8001/%s" % (ip, str(ref_str).strip())
    except:
        return ""


def _stream_url_for_current_service(session):
    try:
        ref = session.nav.getCurrentlyPlayingServiceReference()
        if ref is None:
            return ""
        return _stream_url_for_service_ref(ref.toString())
    except:
        return ""


class Online4TechFeedsStreamScreen(Screen):
    """Shown for 4:2:2 feeds after the key is saved: the receiver
    cannot show the picture, so the user watches it in VLC."""
    skin = """
    <screen name="Online4TechFeedsStream" position="center,center" size="1250,430"
            title="Online4Tech Feeds - 4:2:2" flags="wfNoBorder" backgroundColor="#0a0a1a">
        <widget name="line_top" position="30,10" size="1190,3"
                font="Regular;1" transparent="0" backgroundColor="#00aaff" />
        <widget name="title" position="0,25" size="1250,45"
                font="Regular;32" transparent="1" foregroundColor="#ff8800"
                halign="center" valign="center" />
        <widget name="note" position="40,80" size="1170,85"
                font="Regular;22" transparent="1" foregroundColor="#ffffff"
                halign="center" valign="center" />
        <widget name="url" position="40,175" size="1170,40"
                font="Regular;22" transparent="1" foregroundColor="#00ff88"
                halign="center" valign="center" />
        <widget name="how" position="40,225" size="1170,65"
                font="Regular;22" transparent="1" foregroundColor="#ffaa00"
                halign="center" valign="center" />
        <widget name="hint" position="0,310" size="1250,35"
                font="Regular;20" transparent="1" foregroundColor="#8888aa"
                halign="center" valign="center" />
        <widget name="line_bot" position="30,365" size="1190,3"
                font="Regular;1" transparent="0" backgroundColor="#00aaff" />
    </screen>"""

    def __init__(self, session, url="", feed=None):
        Screen.__init__(self, session)
        self["line_top"] = Label("")
        self["line_bot"] = Label("")
        self["title"] = Label("4:2:2 Feed — Watch in VLC")
        self["note"] = Label(_safe_text(
            "Your receiver cannot show this picture (hardware decoder\n"
            "does not support 4:2:2). The sound plays on the TV —\n"
            "watch the picture in VLC on your phone or PC:"))
        self["url"] = Label(_safe_text(url))
        self["how"] = Label(_safe_text(
            "VLC > Media > Open Network Stream > paste the link above\n"
            "then press Play. The receiver must stay on this feed."))
        self["hint"] = Label("OK / EXIT: close")
        self["actions"] = ActionMap(
            ["OkCancelActions"],
            {"ok": self.close, "cancel": self.close}, -1)


# ============================================================
# Fast feed open (OK button) — one click, no manual screen.
# ============================================================
# Runs a single-transponder ServiceScan (ServiceScan allocates
# the tuner itself through the resource manager), then auto-zaps
# to the first service in LastScanned and pushes the CW key.
# GREEN keeps the Satfinder / Manual Scan path.
def _build_fast_parm(feed, feid):
    SP = eDVBFrontendParametersSatellite
    parm = SP()
    parm.frequency = int(feed.get('freq', 0)) * 1000
    parm.symbol_rate = int(feed.get('sr', 0)) * 1000
    parm.polarisation = _pol_to_int(feed.get('pol', 'H'))
    parm.system = SP.System_DVB_S2
    parm.modulation = SP.Modulation_8PSK
    parm.fec = SP.FEC_Auto
    parm.inversion = SP.Inversion_Unknown
    try:
        if hasattr(SP, 'RollOff_alpha_0_35'):
            parm.rolloff = SP.RollOff_alpha_0_35
    except:
        pass
    try:
        if hasattr(SP, 'Pilot_Unknown'):
            parm.pilot = SP.Pilot_Unknown
        elif hasattr(SP, 'Pilot_Auto'):
            parm.pilot = SP.Pilot_Auto
    except:
        pass
    NO_STREAM = getattr(SP, 'No_Stream_Id_Filter', 0xFFFFFFFF)
    NO_T2MI = getattr(SP, 'No_T2MI_PLP_Id', 0xFFFFFFFF)
    T2MI_DEFAULT_PID = getattr(SP, 'T2MI_Default_Pid', 0x1FFF)
    PLS_DEFAULT_GOLD = getattr(SP, 'PLS_Default_Gold_Code', 0)
    PLS_GOLD = getattr(SP, 'PLS_Gold', 0)
    for attr, val in [
        ('is_id', NO_STREAM),
        ('pls_mode', PLS_GOLD),
        ('pls_code', PLS_DEFAULT_GOLD),
        ('t2mi_plp_id', NO_T2MI),
        ('t2mi_pid', T2MI_DEFAULT_PID),
    ]:
        try:
            if hasattr(parm, attr):
                setattr(parm, attr, val)
        except:
            pass
    try:
        satpos = _position_to_int(feed.get('position', '0'))
        sat_idx = _find_sat_index(feid, satpos, feed.get('sat', ''))
        sat_list = nimmanager.getSatListForNim(feid)
        orb = None
        if sat_idx is not None and sat_idx < len(sat_list):
            orb = sat_list[sat_idx][0]
        if orb is None:
            orb = satpos
        parm.orbital_position = orb
    except:
        pass
    return parm


def _count_last_scanned():
    """Number of DVB services in the LastScanned bouquet (v1.0.14
    fast-open diagnostic). -1 on error. Never raises."""
    try:
        from enigma import eServiceCenter
        ref = eServiceReference('1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.LastScanned.tv" ORDER BY bouquet')
        center = eServiceCenter.getInstance()
        lst = center.list(ref)
        if lst is None:
            return 0
        n = 0
        for _ in range(100):
            sref = lst.getNext()
            if sref is None:
                break
            if str(sref).startswith("1:0:"):
                n += 1
        return n
    except Exception:
        return -1


def _first_last_scanned_service(feed=None):
    """First DVB service in the LastScanned bouquet. When the
    transponder carries several services, prefer the one whose
    service name contains the feed's id (the feed itself); else
    take the first. A wrong pick would write the pre-zap key for
    the wrong service (wrong SID hash), so the pick is logged."""
    try:
        from enigma import eServiceCenter
        ref = eServiceReference('1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.LastScanned.tv" ORDER BY bouquet')
        center = eServiceCenter.getInstance()
        lst = center.list(ref)
        if lst is None:
            return None
        candidates = []
        for _ in range(20):
            sref = lst.getNext()
            if sref is None:
                break
            if str(sref).startswith("1:0:"):
                candidates.append(sref)
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]
        # Several services on this transponder — prefer the one
        # whose name matches the feed id.
        try:
            fid = ""
            if feed:
                fid = str(feed.get("feed_id", "") or "").strip().lower()
            if fid:
                from ServiceReference import ServiceReference
                for sref in candidates:
                    try:
                        nm = ServiceReference(sref).getServiceName() or ""
                    except:
                        nm = ""
                    if fid in str(nm).lower():
                        log_debug("last-scanned: picked %s by name match" % str(sref))
                        return sref
        except Exception as e:
            log_debug("last-scanned name match err: %s" % str(e))
        log_debug("last-scanned: %d services, taking first" % len(candidates))
        return candidates[0]
    except Exception as e:
        log_debug("fast open last-scanned err: %s" % str(e))
        return None


def open_feed_fast(session, feed, on_zapped=None):
    """One-click feed open: scan the feed transponder, auto-zap to
    the found service and push the CW key. No manual screen."""
    global _fast_open_timer
    try:
        log_debug("=== FAST OPEN (OBH) ===")
        log_debug("feed: " + str(feed))
        # v1.0.14: stop a stale wait-mode pusher from an earlier
        # GREEN session before scanning (see _stop_pusher).
        _stop_pusher()
        feid = _get_tuner()
        if feid is None:
            session.open(MessageBox,
                "No DVB-S tuner found!",
                MessageBox.TYPE_ERROR)
            return
        try:
            parm = _build_fast_parm(feed, feid)
        except Exception as e:
            log_debug("fast open parm err: %s" % str(e))
            session.open(MessageBox, "Error: %s" % str(e),
                         MessageBox.TYPE_ERROR, timeout=8)
            return

        log_debug("fast open: scanning feid=%d freq=%s sr=%s" % (
            feid, feed.get('freq', ''), feed.get('sr', '')))

        def _scan_done(answer=None):
            # v1.0.14 diagnostics: how long the scan ran and how
            # many services are in LastScanned now. A False after
            # ~1 s with 0 services = the scan aborted before it
            # ran (tuner busy / screen cancelled); a False after
            # several seconds with services present = the scan ran
            # but the callback still says no.
            try:
                _elapsed = time.time() - _fast_open_scan_started
            except Exception:
                _elapsed = -1
            try:
                _n = _count_last_scanned()
            except Exception:
                _n = -1
            log_debug("fast open scan finished: %s (elapsed=%.1fs, lastscanned=%d)" % (
                str(answer), _elapsed, _n))
            if answer is not True:
                session.open(MessageBox,
                    "No service found on this transponder.\n\n"
                    "Try SCAN (green) to check the signal manually.",
                    MessageBox.TYPE_INFO, timeout=8)
                return
            first = _first_last_scanned_service(feed)
            if first is None:
                session.open(MessageBox,
                    "Scan OK but no service found.",
                    MessageBox.TYPE_INFO, timeout=8)
                return
            log_debug("fast open zapping to %s" % str(first))
            # v1.0.6 speed: write the CW key BEFORE the zap, using the
            # scanned service reference. The softcam then finds the key
            # on its first ECM request, so no emu restart and no retune
            # are needed. Falls back to the post-zap pusher when the key
            # cannot be written before the zap (e.g. 21.5E/21.6E needs
            # the video PID, only known after tuning).
            cw = feed.get('cw', '')
            key_pre_written = False
            if cw:
                try:
                    softcam = _find_softcam_key()
                    if softcam and os.path.exists(softcam):
                        ok, _ks = _save_biss_key_for_ref(session, softcam, cw, first)
                        key_pre_written = bool(ok)
                        if key_pre_written:
                            log_debug("fast open: key written pre-zap, no restart needed")
                        else:
                            log_debug("fast open: pre-zap write FAILED — pusher fallback (emu restart will follow)")
                except Exception as e:
                    log_debug("fast open pre-zap key err: %s" % str(e))
            try:
                session.nav.playService(first)
            except Exception as e:
                log_debug("fast open zap err: %s" % str(e))
                session.open(MessageBox, "Zap failed",
                             MessageBox.TYPE_ERROR, timeout=8)
                return
            # v1.0.10: always record the service reference (M3U /
            # web player) after a successful zap, in BOTH branches.
            # The web player reads /media/hdd/Online4TechFeeds_services.json;
            # on v1.0.9 it was only written in the pre-zap branch, so
            # when the pre-zap write failed the web player showed
            # "No feeds found" even though the feed was received.
            try:
                save_service_reference(session, feed, first.toString())
            except Exception as e:
                log_debug("fast open save_service_reference err: %s" % str(e))
            if key_pre_written:
                # Key is already in SoftCam.Key — show the VLC screen
                # for 4:2:2 feeds. No key pusher, no emu restart,
                # no retune: the feed is already decrypting.
                try:
                    if (feed or {}).get("format") == "4:2:2":
                        url = _stream_url_for_service_ref(first.toString())
                        if url:
                            session.open(Online4TechFeedsStreamScreen, url, feed)
                            log_debug("fast open: 422 stream screen opened")
                except Exception as e:
                    log_debug("fast open 422 stream screen err: %s" % str(e))
            else:
                if cw:
                    try:
                        push_key_to_keyadder(session, cw, feed)
                    except Exception as e:
                        log_debug("fast open push key err: %s" % str(e))
            if on_zapped is not None:
                try:
                    on_zapped()
                except Exception as e:
                    log_debug("fast open on_zapped err: %s" % str(e))

        # v1.0.9: stop the currently playing service BEFORE opening
        # the ServiceScan — the scan needs the tuner, and the playing
        # service still holds it, so the scan stalls at 0% (the same
        # transponder locks fine in the Signal Finder). stopService()
        # is asynchronous, so wait 1000 ms before opening the scan
        # (same pattern as the v1.0.3 fallback-finder fix).
        try:
            session.nav.stopService()
        except Exception as e:
            log_debug("fast open stopService err: %s" % str(e))

        def _open_scan():
            # v1.0.14 diagnostics: record when the scan screen
            # opens and what holds the tuner right now, so a
            # "scan finished: False" in the next log can be told
            # apart (scan aborted immediately vs scan ran and
            # found nothing).
            global _fast_open_scan_started
            try:
                _fast_open_scan_started = time.time()
            except Exception:
                _fast_open_scan_started = 0
            try:
                _cur = session.nav.getCurrentlyPlayingServiceReference()
                log_debug("fast open scan opening (current service: %s)" % str(_cur))
            except Exception:
                pass
            session.openWithCallback(
                _scan_done,
                ServiceScan,
                [{"transponders": [parm], "feid": feid, "flags": 0}]
            )

        try:
            _fast_open_timer = eTimer()
        except Exception as e:
            log_debug("fast open timer err: %s" % str(e))
            _open_scan()
            return
        try:
            _fast_open_timer.timeout.connect(_open_scan)
        except:
            _fast_open_timer.callback.append(_open_scan)
        _fast_open_timer.start(1000, True)
    except Exception as e:
        import traceback
        log_debug("fast open FATAL: %s" % str(e))
        log_debug(traceback.format_exc())
        session.open(MessageBox, "Error: %s" % str(e),
                     MessageBox.TYPE_ERROR, timeout=8)

def _stop_pusher():
    """Stop any live key pusher (v1.0.14).

    A wait-mode pusher from an earlier GREEN/Satfinder session
    keeps polling after its screen closes; starting a fast-open
    with it alive lets the OLD feed's pusher fire mid-scan (it
    writes the old key + restarts the emu if the transponders
    coincide). The fast-open manages its own key, so the stale
    pusher is stopped first. No-op when none is alive.
    """
    global _pusher
    try:
        if _pusher is not None:
            _pusher.stop()
            _pusher = None
    except Exception:
        pass


def push_key_to_keyadder(session, cw, feed=None, wait=False):
    global _pusher
    cw = _clean_cw(cw)
    if not cw:
        log_debug("feed has no valid 16-hex key, nothing to push")
        return
    # v1.0.13: cancel any previous pusher first. A stale pusher
    # from an earlier Satfinder/Manual Scan session (wait=True)
    # keeps its timer alive and opens the 5-second success screen
    # during a later fast-open — that is the "key is being added"
    # message Liam still saw on v1.0.12.
    try:
        if _pusher is not None:
            _pusher.stop()
    except Exception:
        pass
    log_debug("scheduling auto key push: %s" % cw)
    _pusher = _KeyPusher(session, cw, feed, wait=wait)
    _pusher.start()


# ============================================================
# Satfinder with params - v59
# ============================================================
def _open_satfinder_with_params(session, feed, feid):
    from Plugins.SystemPlugins.Satfinder.plugin import Satfinder

    try:
        freq = int(feed.get('freq', 0))
        sr = int(feed.get('sr', 0))
        pol = feed.get('pol', 'H').upper()
        satpos = _position_to_int(feed.get('position', '0'))
        sat_name = feed.get('sat', '')
    except Exception as e:
        log_debug("params error: %s" % str(e))
        return None

    pol_int = _pol_to_int(pol)

    log_debug("Opening Satfinder: freq=%d sr=%d pol=%d satpos=%d" % (
        freq, sr, pol_int, satpos))

    sat_idx = _find_sat_index(feid, satpos, sat_name)
    log_debug("sat_idx = %s" % str(sat_idx))

    # ⭐ fallback
    if sat_idx is None:
        try:
            sat_list = nimmanager.getSatListForNim(feid)
            if sat_list:
                target_norm = _normalize_name(sat_name)
                for idx, sat in enumerate(sat_list):
                    name = _normalize_name(sat[1] if len(sat) > 1 else "")
                    for word in target_norm.split():
                        if len(word) >= 3 and word in name:
                            sat_idx = idx
                            log_debug("FALLBACK sat_idx=%d by name '%s'" % (idx, word))
                            break
                    if sat_idx is not None:
                        break
        except Exception as e:
            log_debug("fallback err: %s" % str(e))

    if sat_idx is None:
        log_debug("WARNING: sat_idx still None! Trying index 0")
        sat_idx = 0

    log_debug("Final sat_idx = %s" % str(sat_idx))

    # v1.0.7: orbital position of the feed's satellite (ConfigSatlist
    # values are orbital positions, not indexes).
    orbpos = None
    try:
        _sat_list = nimmanager.getSatListForNim(feid)
        if sat_idx is not None and 0 <= sat_idx < len(_sat_list):
            orbpos = _sat_list[sat_idx][0]
    except Exception:
        orbpos = None
    log_debug("orbpos = %s" % str(orbpos))

    class Online4TechFeedsSatfinder(Satfinder):
        def __init__(self, session):
            Satfinder.__init__(self, session)
            # v1.0.7 black-screen fix (same as the ScanSetup subclass):
            # Screen.__init__ sets skinName to the subclass name
            # ("Online4TechFeedsSatfinder"), which has NO skin entry.
            # Force the parent skin name so the image's own Satfinder
            # skin (with its signal bars) is used.
            self.skinName = "Satfinder"
            self.online4techfeeds_feed = feed
            self.online4techfeeds_feid = feid
            self.online4techfeeds_freq = freq
            self.online4techfeeds_sr = sr
            self.online4techfeeds_pol = pol_int
            self.online4techfeeds_sat_idx = sat_idx
            self.online4techfeeds_orbpos = orbpos
            self.online4techfeeds_applied = False
            self.online4techfeeds_retries = 0
            self.online4techfeeds_timer = eTimer()
            try:
                self.online4techfeeds_timer.timeout.connect(self._online4techfeeds_apply)
            except:
                self.online4techfeeds_timer.callback.append(self._online4techfeeds_apply)
            self.online4techfeeds_timer.start(500, False)

        def _online4techfeeds_apply(self):
            if self.online4techfeeds_applied:
                return
            self.online4techfeeds_retries += 1

            has_tuner = hasattr(self, 'tuner') and self.tuner is not None
            has_frontend = hasattr(self, 'frontend') and self.frontend is not None

            if not has_tuner or not has_frontend:
                if self.online4techfeeds_retries < 20:
                    log_debug("waiting for tuner/frontend retry=%d" % self.online4techfeeds_retries)
                    self.online4techfeeds_timer.start(300, False)
                else:
                    log_debug("GAVE UP waiting for tuner")
                return

            self.online4techfeeds_applied = True
            try:
                self.online4techfeeds_timer.stop()
            except:
                pass

            log_debug("tuner/frontend ready - applying params")

            try:
                if hasattr(self, 'scan_nims') and self.scan_nims:
                    try:
                        self.scan_nims.value = str(feid)
                        log_debug("set scan_nims = %s" % str(feid))
                    except Exception as e:
                        log_debug("scan_nims err: %s" % str(e))

                if hasattr(self, 'scan_satselection'):
                    try:
                        if len(self.scan_satselection) > feid:
                            # v1.0.7: value = orbital position, not the
                            # sat index (ConfigSatlist values are orbital
                            # positions; setting an index was a no-op /
                            # wrong satellite).
                            _orb = getattr(self, 'online4techfeeds_orbpos', None)
                            if _orb is not None:
                                self.scan_satselection[feid].value = _orb
                                log_debug("set scan_satselection[%d].value = %s (orbpos)" % (
                                    feid, str(_orb)))
                    except Exception as e:
                        log_debug("scan_satselection err: %s" % str(e))

                if hasattr(self, 'tuning_type') and self.tuning_type:
                    try:
                        self.tuning_type.value = "single_transponder"
                        log_debug("set tuning_type = single_transponder")
                    except Exception as e:
                        log_debug("tuning_type err: %s" % str(e))

                if hasattr(self, 'scan_sat') and self.scan_sat:
                    try:
                        self.scan_sat.frequency.value = self.online4techfeeds_freq
                        log_debug("set frequency = %d" % self.online4techfeeds_freq)
                    except Exception as e:
                        log_debug("frequency err: %s" % str(e))

                    try:
                        self.scan_sat.symbolrate.value = self.online4techfeeds_sr
                        log_debug("set symbolrate = %d" % self.online4techfeeds_sr)
                    except Exception as e:
                        log_debug("symbolrate err: %s" % str(e))

                    try:
                        self.scan_sat.polarization.value = self.online4techfeeds_pol
                        log_debug("set polarization = %d" % self.online4techfeeds_pol)
                    except Exception as e:
                        log_debug("polarization err: %s" % str(e))

                    try:
                        self.scan_sat.system.value = eDVBFrontendParametersSatellite.System_DVB_S2
                    except:
                        pass

                    try:
                        self.scan_sat.modulation.value = eDVBFrontendParametersSatellite.Modulation_8PSK
                    except:
                        pass

                    try:
                        self.scan_sat.fec_s2.value = eDVBFrontendParametersSatellite.FEC_Auto
                    except:
                        pass

                    try:
                        self.scan_sat.fec.value = eDVBFrontendParametersSatellite.FEC_Auto
                    except:
                        pass

                    try:
                        self.scan_sat.pilot.value = eDVBFrontendParametersSatellite.Pilot_Auto
                    except:
                        pass

                    try:
                        self.scan_sat.rolloff.value = eDVBFrontendParametersSatellite.RollOff_alpha_0_35
                    except:
                        pass

                    try:
                        self.scan_sat.inversion.value = eDVBFrontendParametersSatellite.Inversion_Unknown
                    except:
                        pass

                try:
                    self.createSetup()
                    log_debug("createSetup called")
                except Exception as e:
                    log_debug("createSetup err: %s" % str(e))

                try:
                    if hasattr(self, 'retune'):
                        self.retune()
                        log_debug("retune called")
                except Exception as e:
                    log_debug("retune err: %s" % str(e))

                log_debug("--- params applied ---")

            except Exception as e:
                import traceback
                log_debug("_online4techfeeds_apply error: %s" % str(e))
                log_debug(traceback.format_exc())

    return Online4TechFeedsSatfinder


# ============================================================
# Entry point - v59.1 FINAL
# ============================================================
def _open_native_scan(session, feed, feid):
    # v1.0.7: Manual Scan (ScanSetup) extracted from open_signal_finder
    # so the Options menu can open it directly (GREEN now opens the
    # Signal Finder). Same createConfig-override pre-fill + skinName
    # fix as the ATV/PLi native scan.
    try:
        from Screens.ScanSetup import ScanSetup

        class Online4TechFeedsScanSetup(ScanSetup):
            # v1.0.5 first-paint fix: same createConfig override
            # as the ATV/PLi native scan — the feed values are set
            # during ScanSetup.__init__ (before createSetup builds
            # the list), not in onLayoutFinish (which left the
            # list empty on first paint).
            def __init__(self, session):
                # Feed values must be set BEFORE ScanSetup.__init__.
                self.online4techfeeds_feed = feed
                self.online4techfeeds_feid = feid
                try:
                    _satpos = _position_to_int(feed.get('position', '0'))
                    _sat_list = nimmanager.getSatListForNim(feid)
                    _idx = _find_sat_index(feid, _satpos, feed.get('sat', ''))
                    self.online4techfeeds_orbpos = (
                        _sat_list[_idx][0] if _idx is not None and _idx < len(_sat_list)
                        else _satpos)
                except:
                    self.online4techfeeds_orbpos = None
                ScanSetup.__init__(self, session)
                # v1.0.6 black-screen fix: Screen.__init__ sets
                # skinName to the subclass name
                # ("Online4TechFeedsScanSetup"), which has NO skin
                # entry, so the config list rendered empty/black.
                # Force the parent skin name so the image's own
                # ScanSetup skin (with its config list) is used.
                self.skinName = "ScanSetup"
                # Tune the frontend once laid out (live signal).
                # Retune only — it does not rebuild the list.
                self.onLayoutFinish.append(self._online4techfeeds_retune)

            def _online4techfeeds_retune(self):
                # v1.0.14: ScanSetup has NO retune() method (that is
                # a Satfinder method) — the old call always raised
                # AttributeError. The screen tunes its own frontend
                # in createSetup()/onShow, so there is nothing to
                # retune here; keep only the list repaint.
                # v1.0.6 belt-and-braces: force the config list to
                # repaint with the (already built) entries so the
                # first open is never empty/black.
                try:
                    self["config"].setList(self.list)
                except Exception as e:
                    log_debug("fallback ScanSetup list refresh err: %s" % str(e))

            def createConfig(self, *args, **kwargs):
                # v1.0.6: the two ScanSetup variants call createConfig
                # differently (oe-alliance passes frontendData,
                # openatv passes nothing) — forward whatever we get.
                ScanSetup.createConfig(self, *args, **kwargs)
                try:
                    feid = self.online4techfeeds_feid
                    try:
                        if hasattr(self, 'scan_nims') and self.scan_nims:
                            self.scan_nims.value = str(feid)
                    except:
                        pass
                    try:
                        if hasattr(self, 'scan_type') and self.scan_type:
                            self.scan_type.value = "single_transponder"
                    except:
                        pass
                    try:
                        orbpos = self.online4techfeeds_orbpos
                        if orbpos is not None and hasattr(self, 'scan_satselection'):
                            if feid < len(self.scan_satselection) and self.scan_satselection[feid] is not None:
                                self.scan_satselection[feid].value = orbpos
                    except:
                        pass
                    if hasattr(self, 'scan_sat'):
                        ss = self.scan_sat
                        try: ss.frequency.value = int(self.online4techfeeds_feed['freq'])
                        except: pass
                        try: ss.symbolrate.value = int(self.online4techfeeds_feed['sr'])
                        except: pass
                        try: ss.polarization.value = _pol_to_int(self.online4techfeeds_feed['pol'])
                        except: pass
                        try: ss.system.value = eDVBFrontendParametersSatellite.System_DVB_S2
                        except: pass
                        try: ss.modulation.value = eDVBFrontendParametersSatellite.Modulation_8PSK
                        except: pass
                        try: ss.fec_s2.value = eDVBFrontendParametersSatellite.FEC_Auto
                        except: pass
                    log_debug("fallback ScanSetup createConfig apply DONE")
                except Exception as e:
                    log_debug("fallback createConfig err: %s" % str(e))

            def startScanCallback(self, answer=None):
                session = self.session
                cw = self.online4techfeeds_feed.get('cw', '')
                self.doCloseRecursive()
                if not answer:
                    return
                push_key_to_keyadder(session, cw, self.online4techfeeds_feed, wait=True)

        session.open(Online4TechFeedsScanSetup)
        return True
    except Exception as e:
        log_debug("native ScanSetup error: %s" % str(e))
        return False


def open_manual_scan(session, feed):
    # v1.0.7: Manual Scan (ScanSetup) as a secondary option, reached
    # from the Options menu. GREEN now opens the Signal Finder
    # (Satfinder); the Manual Scan code is kept, just rebound.
    try:
        feid = _get_tuner()
        if feid is None:
            session.open(MessageBox,
                "No DVB-S tuner found!",
                MessageBox.TYPE_ERROR)
            return False
        return _open_native_scan(session, feed, feid)
    except Exception as e:
        log_debug("open_manual_scan err: %s" % str(e))
        return False


def open_signal_finder(session, feed):
    saved_ref = None
    try:
        saved_ref = session.nav.getCurrentlyPlayingServiceReference()
        log_debug("saved current ref for restore")
    except:
        pass

    try:
        log_debug("=" * 50)
        log_debug("=== START (OBH v59.1 FINAL) ===")
        log_debug("feed: " + str(feed))

        feid = _get_tuner()
        if feid is None:
            session.open(MessageBox,
                "No DVB-S tuner found!",
                MessageBox.TYPE_ERROR)
            return

        log_debug("using tuner: %d" % feid)

        try:
            CustomSatfinder = _open_satfinder_with_params(session, feed, feid)
        except ImportError as e:
            log_debug("Satfinder import error: %s" % str(e))
            CustomSatfinder = None
        except Exception as e:
            log_debug("Satfinder setup error: %s" % str(e))
            import traceback
            log_debug(traceback.format_exc())
            CustomSatfinder = None

        if CustomSatfinder is None:
            log_debug("falling back to ScanSetup")
            _open_native_scan(session, feed, feid)
        else:
            def on_close(answer=None):
                log_debug("Satfinder closed")
                cw = feed.get('cw', '')
                if cw:
                    push_key_to_keyadder(session, cw, feed, wait=True)

            session.openWithCallback(on_close, CustomSatfinder)

        log_debug("screen opened")

    except Exception as e:
        import traceback
        log_debug("ERROR: " + str(e))
        log_debug(traceback.format_exc())
        try:
            if saved_ref:
                session.nav.playService(saved_ref)
                log_debug("restored previous service after error")
        except:
            pass
        session.open(MessageBox, "Error: " + str(e),
                     MessageBox.TYPE_ERROR, timeout=8)