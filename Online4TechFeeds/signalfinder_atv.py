# -*- coding: utf-8 -*-
"""
Signalfinder for Online4TechFeeds - OpenATV - v59.1 FINAL
- FIX: restart_emulator with subprocess.Popen (no os.system crash)
- FIX: SIGTERM then SIGKILL (no duplicate OSCam)
- FIX: deduplication of emu processes
- FIX: _do_close with GLOBAL timer (callback runs reliably)
- FIX: restart_after_close ALWAYS runs with retune
- FIX: check None in _get_hash / _get_orb / info / ref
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
from Components.config import config, ConfigSubsection
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Screens.ServiceScan import ServiceScan
from Components.Label import Label
from Components.ActionMap import ActionMap

try:
    from Tools.Directories import resolveFilename, SCOPE_PLUGINS
    _PLUGIN_DIR = resolveFilename(SCOPE_PLUGINS, "Extensions/Online4TechFeeds")
except:
    _PLUGIN_DIR = "/usr/lib/enigma2/python/Plugins/Extensions/Online4TechFeeds"


def log_debug(msg):
    try:
        with open("/tmp/Online4TechFeeds.log", "a") as f:
            f.write("[Signalfinder-ATV] %s\n" % msg)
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


def _get_nim_config_mode(slot):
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
    return mode


def _get_all_dvbs_tuners():
    tuners = []
    for slot in nimmanager.nim_slots:
        try:
            if not slot.isCompatible("DVB-S"):
                continue
        except:
            continue
        mode = _get_nim_config_mode(slot)
        if mode is None:
            mode = "simple"
        if mode in ("loopthrough", "satposdepends", "nothing"):
            continue
        try:
            sat_list = nimmanager.getSatListForNim(slot.slot)
            if not sat_list:
                continue
        except:
            continue
        tuners.append((slot.slot, sat_list))
    return tuners


def _get_tuner_for_position(satpos):
    tuners = _get_all_dvbs_tuners()
    log_debug("Available DVB-S tuners: %s" % str([t[0] for t in tuners]))
    for slot_id, sat_list in tuners:
        for idx, sat in enumerate(sat_list):
            if int(sat[0]) == int(satpos):
                log_debug("Found exact match: tuner=%d sat_idx=%d" % (slot_id, idx))
                return slot_id, idx
    if tuners:
        return tuners[0][0], 0
    return None, None


# ============================================================
# BISS
# ============================================================
def _find_softcam_key():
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
    for path in paths:
        k = os.path.join(path, "SoftCam.Key")
        if os.path.exists(k):
            return k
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
    _crc = 0; _b = _byte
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


def _get_hash(session):
    try:
        ref = session.nav.getCurrentlyPlayingServiceReference()
        if ref is None:
            log_debug("_get_hash: ref is None")
            return None
        sid = ref.getUnsignedData(1)
        tsid = ref.getUnsignedData(2)
        onid = ref.getUnsignedData(3)
        ns = ref.getUnsignedData(4) | 0xA0000000
        if ns & 0xFFFF == 0:
            data = "%04X%04X%04X%08X" % (sid, tsid, onid, ns)
        else:
            data = "%04X%08X" % (sid, ns)
        return _crc32(binascii.unhexlify(data))
    except Exception as e:
        log_debug("_get_hash error: %s" % str(e))
        return None


def _get_orb(session):
    try:
        ref = session.nav.getCurrentlyPlayingServiceReference()
        if ref is None:
            return "?"
        op = ref.getUnsignedData(4) >> 16
        if op == 0xFFFF: return "C"
        elif op == 0xEEEE: return "T"
        else:
            if op > 1800: op = 3600 - op; h = "W"
            else: h = "E"
            return ("%d.%d%s") % (op / 10, op % 10, h)
    except Exception as e:
        log_debug("_get_orb error: %s" % str(e))
        return "?"


def _clean_cw(cw):
    cw = re.sub(r'[^0-9A-Fa-f]', '', str(cw or '')).upper()
    if re.match(r'^[0-9A-F]{16}$', cw):
        return cw
    return ""


def _save_biss_key_directly(session, softcam_path, cw):
    from ServiceReference import ServiceReference
    try:
        service = session.nav.getCurrentService()
        info = service and service.info()
        orb = _get_orb(session)
        if orb == "21.5E" or orb == "21.6E":
            if info is None:
                log_debug("_save_biss_key: info is None")
                return False, ""
            sid = info.getInfo(iServiceInformation.sSID)
            vpid = info.getInfo(iServiceInformation.sVideoPID)
            keystr = "F %s%s 00 %s" % ("{:04X}".format(sid), "{:04X}".format(vpid), cw)
        else:
            h = _get_hash(session)
            if h is None:
                log_debug("_save_biss_key: hash is None")
                return False, ""
            keystr = "F %08X 00 %s" % (h, cw)

        ref = session.nav.getCurrentlyPlayingServiceReference()
        name = ServiceReference(ref).getServiceName() if ref else "Unknown"
        
        datastr = "\n%s ; Added by Online4Tech Feeds on %s for %s at %s ; Edited by Online4Tech Feeds" % (
            keystr, datetime.now(), name, orb)
        # v1.0.12: write to ALL SoftCam.Key files (all emus), not just
        # the primary one -- whichever emu runs finds the key ready.
        # softcam_path is the primary file; it is always included in
        # the list _find_all_softcam_keys() returns.
        ok, _n_present, _n_written = _append_key_to_all_files(keystr, datastr)
        if ok:
            log_debug("BISS key written: %s" % keystr)
            return True, keystr
        log_debug("BISS key write failed: no SoftCam.Key file accepted it")
        return False, ""
    except Exception as e:
        log_debug("write err: %s" % str(e))
        return False, ""


# ============================================================
# ⭐ v59.1: Save Service Reference for M3U (Same as OBH)
# ============================================================
def _get_hash_from_ref(ref):
    """CRC32 hash of an explicit service reference (same formula as
    _get_hash, but for a given ref instead of the currently playing
    service). Used by the pre-zap key write so the key can be in
    SoftCam.Key BEFORE the zap."""
    try:
        sid = ref.getUnsignedData(1)
        tsid = ref.getUnsignedData(2)
        onid = ref.getUnsignedData(3)
        ns = ref.getUnsignedData(4) | 0xA0000000
        if ns & 0xFFFF == 0:
            data = "%04X%04X%04X%08X" % (sid, tsid, onid, ns)
        else:
            data = "%04X%08X" % (sid, ns)
        return _crc32(binascii.unhexlify(data))
    except Exception as e:
        log_debug("_get_hash_from_ref err: %s" % str(e))
        return None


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
# Restart emulator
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

    for info in found_pids:
        try:
            os.kill(info["pid"], signal.SIGTERM)
        except:
            pass

    # v1.0.17: poll instead of a fixed 2 s sleep — the emu
    # usually dies in ~100 ms. Cap stays 2 s.
    _elapsed = _wait_pids_gone([info["pid"] for info in found_pids], 2.0)
    log_debug("restart_emulator: SIGTERM wait %.2fs" % _elapsed)

    for info in found_pids:
        try:
            os.kill(info["pid"], signal.SIGKILL)
        except:
            pass

    _elapsed = _wait_pids_gone([info["pid"] for info in found_pids], 1.0)
    log_debug("restart_emulator: SIGKILL wait %.2fs" % _elapsed)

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
POLL_MAX_TRIES_WAIT = 300  # 5 min @ 1 s polls (native ScanSetup wait mode)


def _service_has_biss(session):
    try:
        service = session.nav.getCurrentService()
        info = service and service.info()
        caids = info and info.getInfoObject(iServiceInformation.sCAIDs)
        return bool(caids and CAID_BISS in caids)
    except:
        return False


# ============================================================
# Global timers
# ============================================================
_success_close_timer = None
_restart_timer = None


# ============================================================
# Success screen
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
            try: self.timer.stop()
            except: pass
            self._do_close()
        else:
            try:
                self["msg"].setText(_safe_text("%s  (%d)" % (self.base_msg, self.countdown)))
            except: pass

    def _do_close(self):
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
# KeyPusher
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
        # wait=True: native ScanSetup flow — keep polling until the user
        # scans and zaps to the feed instead of aborting off-transponder.
        self.wait = wait
        self.tries = 0
        self.timer = eTimer()
        try: self.timer_conn = self.timer.timeout.connect(self._tick)
        except: self.timer.callback.append(self._tick)

    def start(self):
        self.timer.start(POLL_MS, True)

    def stop(self):
        """Stop the poll timer (a newer pusher replaces this one)."""
        try:
            self.timer.stop()
        except Exception:
            pass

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
            except: pass

            try:
                if feed_sr and abs(int(current_sr_ksym) - int(feed_sr)) > 10:
                    log_debug("mismatch sr: cur=%d exp=%s" % (current_sr_ksym, feed_sr))
                    return False
            except: pass

            try:
                if feed_pos:
                    exp_orb = _position_to_int(feed_pos)
                    if int(current_orb) != exp_orb:
                        log_debug("mismatch orb: cur=%d exp=%d" % (current_orb, exp_orb))
                        return False
            except: pass

            log_debug("OK: transponder matches")
            return True
        except Exception as e:
            log_debug("_is_on_expected_transponder err: %s" % str(e))
            return False

    def _tick(self):
        global _pusher
        self.tries += 1
        if self.tries % 5 == 0:
            log_debug("KeyPusher waiting... tries=%d" % self.tries)

        # Wait mode (native ScanSetup flow): do NOT abort when the user is
        # not on the feed transponder yet — they still have to scan and zap
        # to the feed. Keep polling until the feed is reached or we time out.
        max_tries = POLL_MAX_TRIES_WAIT if self.wait else POLL_MAX_TRIES
        if self.tries > 1 and not self.wait:
            if not self._is_on_expected_transponder():
                log_debug("ABORT: wrong transponder")
                _pusher = None
                return

        # Only save when the user is actually on the feed (BISS CAID and
        # matching transponder). Otherwise keep waiting (wait mode) or let
        # the abort above end the poller (normal mode).
        if _service_has_biss(self.session) and self._is_on_expected_transponder():
            log_debug("BISS CAID found after %d tries" % self.tries)
            _pusher = None
            self._auto_save_and_restart()
        elif self.tries >= max_tries:
            log_debug("BISS CAID not found, giving up")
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
            session.open(MessageBox,
                         "Emu misses SoftCam.Key (%s)" % softcam,
                         MessageBox.TYPE_ERROR, timeout=8)
            return

        try:
            ok, keystr = _save_biss_key_directly(session, softcam, self.cw)
            if not ok:
                session.open(MessageBox, "Failed to write SoftCam.Key",
                             MessageBox.TYPE_ERROR, timeout=8)
                return
        except Exception as e:
            import traceback
            log_debug("save key error: %s" % str(e))
            log_debug(traceback.format_exc())
            session.open(MessageBox, "Save error: %s" % str(e),
                         MessageBox.TYPE_ERROR, timeout=8)
            return

        service_name = ""
        orb = "?"
        try:
            from ServiceReference import ServiceReference
            ref = session.nav.getCurrentlyPlayingServiceReference()
            if ref:
                service_name = ServiceReference(ref).getServiceName()
            orb = _get_orb(session)
        except:
            pass
        freq_info = ""
        try:
            freq_info = "%s %s %s" % (
                self.feed.get("freq", ""),
                self.feed.get("pol", ""),
                self.feed.get("sr", ""))
        except:
            pass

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
                         service_name, freq_info, orb, self.cw,
                         5, restart_after_close)
        except Exception as e:
            log_debug("Success screen err: %s" % str(e))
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
# the tuner itself through the resource manager, so the
# direct-frontend allocation problem that killed the custom
# fallback finder never applies), then auto-zaps to the first
# service in LastScanned and pushes the CW key. The feed just
# starts playing. GREEN keeps the Manual Scan path (signal
# viewing / manual pick).
def _build_fast_parm(feed, feid, sat_idx):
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
        sat_list = nimmanager.getSatListForNim(feid)
        satpos = _position_to_int(feed.get('position', '0'))
        orb = None
        for sat in sat_list:
            if int(sat[0]) == int(satpos):
                orb = sat[0]
                break
        if orb is None and sat_idx is not None and sat_idx < len(sat_list):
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
        log_debug("=== FAST OPEN ===")
        log_debug("feed: " + str(feed))
        # v1.0.14: stop a stale wait-mode pusher from an earlier
        # GREEN session before scanning (see _stop_pusher).
        _stop_pusher()
        satpos = _position_to_int(feed.get('position', '0'))
        feid, sat_idx = _get_tuner_for_position(satpos)
        if feid is None:
            session.open(MessageBox,
                "No DVB-S tuner found!",
                MessageBox.TYPE_ERROR)
            return
        try:
            parm = _build_fast_parm(feed, feid, sat_idx)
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
            # The feed is now playing. Close the feed list so it
            # shows fullscreen (the key pusher shows its own
            # success / 4:2:2 screens once the key is saved).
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
# Self-contained signal finder (v1.0.5)
# Used when the OE-Alliance system SignalFinder plugin is NOT
# installed (e.g. EGAMI — no SignalFinder package in its feeds
# and no *signal* directory under Plugins). Tunes the frontend
# directly, shows live SNR/AGC/BER, scans the transponder,
# zaps to the found feed service and pushes the BISS key.
# No dependency on any system SignalFinder/Satfinder plugin.
# ============================================================
class Online4TechFeedsFallbackFinder(Screen):
    skin = '''
    <screen name="Online4TechFeedsFallbackFinder" position="center,center" size="900,560"
            title="Online4Tech Feeds - Signal Finder" flags="wfNoBorder" backgroundColor="#0a0a1a">
        <widget name="feed_name" position="0,15" size="900,40" zPosition="5"
                font="Regular;28" transparent="1" foregroundColor="#ffffff"
                halign="center" valign="center" />
        <widget name="tp_info" position="0,60" size="900,32" zPosition="5"
                font="Regular;22" transparent="1" foregroundColor="#00ffff"
                halign="center" valign="center" />
        <widget name="line_top" position="30,105" size="840,3" zPosition="5"
                font="Regular;1" transparent="0" backgroundColor="#00aaff" />
        <widget name="status" position="0,125" size="900,36" zPosition="5"
                font="Regular;24" transparent="1" foregroundColor="#ffaa00"
                halign="center" valign="center" />
        <widget name="lock" position="0,170" size="900,60" zPosition="5"
                font="Regular;40" transparent="1" foregroundColor="#ffffff"
                halign="center" valign="center" />
        <widget name="snr" position="0,250" size="900,36" zPosition="5"
                font="Regular;26" transparent="1" foregroundColor="#ffffff"
                halign="center" valign="center" />
        <widget name="agc" position="0,295" size="900,36" zPosition="5"
                font="Regular;26" transparent="1" foregroundColor="#ffffff"
                halign="center" valign="center" />
        <widget name="ber" position="0,340" size="900,36" zPosition="5"
                font="Regular;26" transparent="1" foregroundColor="#ffffff"
                halign="center" valign="center" />
        <widget name="hint" position="0,420" size="900,30" zPosition="5"
                font="Regular;20" transparent="1" foregroundColor="#8888aa"
                halign="center" valign="center" />
        <widget name="line_bot" position="30,470" size="840,3" zPosition="5"
                font="Regular;1" transparent="0" backgroundColor="#00aaff" />
        <widget name="keys" position="0,490" size="900,30" zPosition="5"
                font="Regular;20" transparent="1" foregroundColor="#00ff88"
                halign="center" valign="center" />
    </screen>'''

    POLL_MS = 500
    POLL_MAX = 40  # 40 x 500ms = 20s without lock

    def __init__(self, session, feed, feid, sat_idx, freq, sr, pol_int):
        Screen.__init__(self, session)
        self.feed = feed or {}
        self.feid = feid
        self.sat_idx = sat_idx
        self.freq = freq
        self.sr = sr
        self.pol = pol_int
        self._frontend = None
        self._parm = None
        self._locked = False
        self._zapped = False
        self._scanning = False
        self._cleaned = False
        self._poll_count = 0
        self._alloc_timer = None
        self._prev_ref = None
        try:
            self._prev_ref = session.nav.getCurrentlyPlayingServiceReference()
        except:
            pass

        sat_name = _safe_text(self.feed.get("sat", ""))
        tp_text = "%s  %s  %s" % (freq, _safe_text(self.feed.get("pol", "")), sr)
        if sat_name:
            tp_text = "%s  |  %s" % (sat_name, tp_text)

        self["feed_name"] = Label(_safe_text(self.feed.get("name", "Feed")))
        self["tp_info"] = Label(tp_text)
        self["line_top"] = Label("")
        self["status"] = Label("Tuning...")
        self["lock"] = Label("NO LOCK")
        self["snr"] = Label("SNR: --")
        self["agc"] = Label("AGC: --")
        self["ber"] = Label("BER: --")
        self["hint"] = Label("")
        self["line_bot"] = Label("")
        self["keys"] = Label("GREEN: retry    RED: exit")

        self["actions"] = ActionMap(["OkCancelActions", "ColorActions"],
            {"ok": self.keyOK, "cancel": self.keyCancel,
             "green": self.keyGreen, "red": self.keyCancel}, -1)

        self._timer = eTimer()
        try:
            self._timer.timeout.connect(self._poll)
        except:
            self._timer.callback.append(self._poll)
        self.onLayoutFinish.append(self._start_tune)

    # --- transponder params (same values as the SignalFinder keyGo) ---
    def _build_parm(self, feid=None):
        SP = eDVBFrontendParametersSatellite
        parm = SP()
        parm.frequency = self.freq * 1000
        parm.symbol_rate = self.sr * 1000
        parm.polarisation = self.pol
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
            fid = self.feid if feid is None else feid
            sat_list = nimmanager.getSatListForNim(fid)
            satpos = _position_to_int(self.feed.get('position', '0'))
            orb = None
            for sat in sat_list:
                if int(sat[0]) == int(satpos):
                    orb = sat[0]
                    break
            if orb is None and self.sat_idx is not None and self.sat_idx < len(sat_list):
                orb = sat_list[self.sat_idx][0]
            if orb is None:
                orb = satpos
            parm.orbital_position = orb
        except:
            pass
        return parm

    def _candidate_feids(self):
        """Preferred tuner first, then every other usable DVB-S tuner."""
        cands = []
        if self.feid is not None:
            cands.append(self.feid)
        try:
            for slot_id, _sat_list in _get_all_dvbs_tuners():
                if slot_id not in cands:
                    cands.append(slot_id)
        except:
            pass
        return cands

    def _start_tune(self):
        log_debug("FallbackFinder: start tune feid=%d freq=%d sr=%d pol=%d" % (
            self.feid, self.freq, self.sr, self.pol))
        self["status"].setText("Tuning...")
        self["lock"].setText("NO LOCK")
        self["hint"].setText("")
        # stop any pending deferred allocation (retry case)
        try:
            if self._alloc_timer is not None:
                self._alloc_timer.stop()
        except:
            pass
        try:
            self.session.nav.stopService()
        except Exception as e:
            log_debug("FallbackFinder stopService err: %s" % str(e))
        # stopService() is asynchronous — the tuner is not actually
        # released yet. Defer the allocation so the frontend has time
        # to free up, then allocate in the timer callback.
        try:
            self._alloc_timer = eTimer()
        except Exception as e:
            log_debug("FallbackFinder alloc timer err: %s" % str(e))
            self._do_allocate()
            return
        try:
            self._alloc_timer.timeout.connect(self._do_allocate)
        except:
            self._alloc_timer.callback.append(self._do_allocate)
        self._alloc_timer.start(1000, True)

    def _do_allocate(self):
        if getattr(self, "_cleaned", False):
            return
        try:
            from enigma import eDVBResourceManager
            res_mgr = eDVBResourceManager.getInstance()
        except Exception as e:
            log_debug("FallbackFinder res mgr err: %s" % str(e))
            self["status"].setText("Could not access tuner")
            self["hint"].setText("Press RED to exit")
            return
        last_err = None
        for cand in self._candidate_feids():
            if getattr(self, "_cleaned", False):
                return
            try:
                parm = self._build_parm(cand)
            except Exception as e:
                log_debug("FallbackFinder build parm err (feid=%s): %s" % (cand, str(e)))
                continue
            fe = None
            try:
                fe = res_mgr.allocateFrontend(cand)
                if fe is None:
                    log_debug("FallbackFinder allocateFrontend None (feid=%s)" % cand)
                    continue
                fe.tune(parm)
            except Exception as e:
                log_debug("FallbackFinder tune err (feid=%s): %s" % (cand, str(e)))
                try:
                    if fe is not None:
                        fe.closeFrontend()
                except:
                    pass
                last_err = e
                continue
            # success — remember the tuner we actually got (ServiceScan
            # and the parm must use it, not the preferred one)
            self.feid = cand
            self._frontend = fe
            self._parm = parm
            log_debug("FallbackFinder: frontend tuned feid=%d" % cand)
            self._poll_count = 0
            self._locked = False
            self._timer.start(self.POLL_MS, False)
            return
        log_debug("FallbackFinder: no tuner available (%s)" % str(last_err))
        self["status"].setText("Could not access tuner")
        self["hint"].setText("Press RED to exit")

    def _poll(self):
        self._poll_count += 1
        locked = False
        snr_pct = 0
        agc_pct = 0
        ber = 0
        try:
            if self._frontend is None:
                self._timer.stop()
                return
            st = self._frontend.getFrontendStatus()
            if st:
                try:
                    locked = bool(st.get('tuner_locked', False))
                except:
                    pass
                if not locked:
                    try:
                        locked = (int(st.get('tuner_state', 0)) == 3)
                    except:
                        pass
                try:
                    snr_pct = int(st.get('tuner_signal_quality', 0)) * 100 // 65535
                except:
                    pass
                try:
                    agc_pct = int(st.get('tuner_signal_power', 0)) * 100 // 65535
                except:
                    pass
                try:
                    ber = int(st.get('tuner_bit_error_rate', 0))
                except:
                    pass
        except Exception as e:
            log_debug("FallbackFinder poll err: %s" % str(e))
        try:
            self["snr"].setText("SNR: %d%%" % snr_pct)
            self["agc"].setText("AGC: %d%%" % agc_pct)
            self["ber"].setText("BER: %d" % ber)
        except:
            pass
        if locked and not self._locked:
            self._locked = True
            log_debug("FallbackFinder: LOCKED snr=%d agc=%d ber=%d" % (snr_pct, agc_pct, ber))
            try:
                self["lock"].setText("LOCKED")
            except:
                pass
            self._on_locked()
            return
        if self._poll_count >= self.POLL_MAX:
            try:
                self._timer.stop()
            except:
                pass
            self["status"].setText("No lock - check dish / LNB")
            self["hint"].setText("GREEN: retry    RED: exit")
            log_debug("FallbackFinder: no lock after 20s")

    def _on_locked(self):
        try:
            self._timer.stop()
        except:
            pass
        self["status"].setText("Locked - scanning for service...")
        self["hint"].setText("Please wait...")
        # release the frontend so ServiceScan can allocate it
        self._release_frontend()
        self._scanning = True
        try:
            self.session.openWithCallback(
                self._scan_finished,
                ServiceScan,
                [{"transponders": [self._parm], "feid": self.feid, "flags": 0}]
            )
        except Exception as e:
            log_debug("FallbackFinder ServiceScan err: %s" % str(e))
            import traceback
            log_debug(traceback.format_exc())
            self._scanning = False
            self["status"].setText("Scan failed")
            self["hint"].setText("GREEN: retry    RED: exit")

    def _scan_finished(self, answer=None):
        self._scanning = False
        log_debug("FallbackFinder scan finished: %s" % str(answer))
        if answer is not True:
            self["status"].setText("No service found on this transponder")
            self["hint"].setText("GREEN: retry    RED: exit")
            return
        first = self._first_last_scanned_service()
        if first is None:
            self["status"].setText("Scan OK but no service found")
            self["hint"].setText("GREEN: retry    RED: exit")
            return
        log_debug("FallbackFinder zapping to %s" % str(first))
        try:
            self.session.nav.playService(first)
            self._zapped = True
        except Exception as e:
            log_debug("FallbackFinder zap err: %s" % str(e))
            self["status"].setText("Zap failed")
            self["hint"].setText("GREEN: retry    RED: exit")
            return
        cw = self.feed.get('cw', '')
        if cw:
            try:
                push_key_to_keyadder(self.session, cw, self.feed)
            except Exception as e:
                log_debug("FallbackFinder push key err: %s" % str(e))
        # close so the feed picture shows fullscreen
        try:
            self.close()
        except:
            pass

    def _first_last_scanned_service(self):
        try:
            from enigma import eServiceCenter
            ref = eServiceReference('1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.LastScanned.tv" ORDER BY bouquet')
            center = eServiceCenter.getInstance()
            lst = center.list(ref)
            if lst is None:
                return None
            for _ in range(20):
                sref = lst.getNext()
                if sref is None:
                    break
                if str(sref).startswith("1:0:"):
                    return sref
            return None
        except Exception as e:
            log_debug("FallbackFinder last-scanned err: %s" % str(e))
            return None

    def keyOK(self):
        self.keyGreen()

    def keyGreen(self):
        if self._scanning:
            return
        if self._locked:
            # locked but scan did not run/finish -> scan again
            self._on_locked()
        else:
            # retry tuning
            try:
                self._timer.stop()
            except:
                pass
            self._release_frontend()
            self["status"].setText("Tuning...")
            self["lock"].setText("NO LOCK")
            self["snr"].setText("SNR: --")
            self["agc"].setText("AGC: --")
            self["ber"].setText("BER: --")
            self["hint"].setText("")
            self._start_tune()

    def keyCancel(self):
        try:
            self.close()
        except:
            pass

    def _release_frontend(self):
        try:
            if self._frontend is not None:
                self._frontend.closeFrontend()
        except:
            pass
        self._frontend = None

    def _cleanup(self):
        if getattr(self, "_cleaned", False):
            return
        self._cleaned = True
        try:
            self._timer.stop()
        except:
            pass
        try:
            if self._alloc_timer is not None:
                self._alloc_timer.stop()
        except:
            pass
        self._release_frontend()
        if not self._zapped:
            try:
                if self._prev_ref is not None:
                    self.session.nav.playService(self._prev_ref)
                    log_debug("FallbackFinder: previous service restored")
            except Exception as e:
                log_debug("FallbackFinder restore err: %s" % str(e))

    def close(self):
        try:
            self._cleanup()
        except:
            pass
        Screen.close(self)


# ============================================================
# Entry point
# ============================================================
# ============================================================
# Native image Manual Scan (Screens.ScanSetup.ScanSetup)
# ============================================================
# Second SCAN attempt (after the OE-Alliance system SignalFinder):
# open the IMAGE's own Manual Scan screen, pre-filled with the feed's
# transponder. This is the screen EGAMI/OpenATV itself provides, so it
# always works on images that have no SignalFinder plugin.
# The CW key pusher is armed FIRST in wait mode: it keeps polling until
# the user scans and zaps to the feed, then writes the key + restarts
# the emu. (The key line is built from the service reference, which
# does not exist until the scan finds the service — so it cannot be
# written before the scan; the wait-mode pusher is the correct way to
# have it ready the moment the feed is reached.)
# Returns True if the native screen was opened, False otherwise.
def _open_satfinder(session, feed, feid, sat_idx, freq, sr, pol_int):
    # v1.0.7 GREEN = the image's own Signal Finder (Satfinder).
    # Satfinder (Plugins.SystemPlugins.Satfinder.plugin.Satfinder) is
    # the screen behind Menu > Setup > Tuners, Scanning & Reception >
    # Signal Finder on OpenATV / EGAMI / OpenPLi — it auto-tunes on
    # open and shows live SNR/AGC/BER + LOCK, and OK/Green scans the
    # transponder. It is a subclass of ScanSetup, so the same
    # createConfig-override pre-fill works as for Manual Scan.
    # (The OE-Alliance "SignalFinder" plugin is a different, optional
    # plugin that EGAMI does not ship — it is tried first in
    # open_signal_finder and falls through to here.)
    try:
        from Plugins.SystemPlugins.Satfinder.plugin import Satfinder
    except ImportError as e:
        log_debug("Satfinder import error: %s" % str(e))
        return False
    try:
        SP = eDVBFrontendParametersSatellite
        NO_STREAM = getattr(SP, 'No_Stream_Id_Filter', 0xFFFFFFFF)
        NO_T2MI = getattr(SP, 'No_T2MI_PLP_Id', 0xFFFFFFFF)
        T2MI_DEFAULT_PID = getattr(SP, 'T2MI_Default_Pid', 0x1FFF)
        PLS_DEFAULT_GOLD = getattr(SP, 'PLS_Default_Gold_Code', 0)
        PLS_GOLD = getattr(SP, 'PLS_Gold', 0)

        # Orbital position of the feed's satellite (ConfigSatlist values
        # are orbital positions, not indexes).
        orbpos = None
        try:
            sat_list = nimmanager.getSatListForNim(feid)
            if sat_idx is not None and 0 <= sat_idx < len(sat_list):
                orbpos = sat_list[sat_idx][0]
        except:
            orbpos = None
        log_debug("Satfinder: feid=%d sat_idx=%s orbpos=%s freq=%d sr=%d pol=%d" % (
            feid, str(sat_idx), str(orbpos), freq, sr, pol_int))

        # Arm the key pusher FIRST (wait mode): it writes the CW key
        # once the user scans and zaps to the feed.
        cw = feed.get('cw', '')
        if cw:
            push_key_to_keyadder(session, cw, feed, wait=True)

        # Same first-paint pattern as the native ScanSetup subclass:
        # the feed values are injected by overriding createConfig(),
        # NOT after the screen is shown. ScanSetup.__init__ calls
        # self.createConfig() and then createSetup(), so the list is
        # built with the feed values from the very first paint.
        # Satfinder.__init__ then appends prepareFrontend to onShow,
        # which opens the frontend and retunes to the feed's
        # transponder — live SNR/AGC/BER + LOCK from the first frame.
        class Online4TechFeedsSatfinder(Satfinder):
            def __init__(self, session):
                # Feed values must be set BEFORE Satfinder.__init__,
                # because it calls ScanSetup.__init__ -> self.createConfig().
                self.online4techfeeds_feed = feed
                self.online4techfeeds_feid = feid
                self.online4techfeeds_sat_idx = sat_idx
                self.online4techfeeds_orbpos = orbpos
                self.online4techfeeds_freq = freq
                self.online4techfeeds_sr = sr
                self.online4techfeeds_pol = pol_int
                Satfinder.__init__(self, session)
                # v1.0.6 black-screen fix (same as ScanSetup): Screen.__init__
                # sets skinName to the subclass name
                # ("Online4TechFeedsSatfinder"), which has NO skin
                # entry, so the screen would render empty/black.
                # Force the parent skin name so the image's own
                # Satfinder skin (with its signal bars) is used.
                self.skinName = "Satfinder"
                # Belt-and-braces: retune once laid out (live signal
                # bars) and force the config list to repaint.
                self.onLayoutFinish.append(self._online4techfeeds_retune)

            def _online4techfeeds_retune(self):
                # v1.0.14: the parent Satfinder only sets self.tuner
                # when the frontend is prepared (onShow
                # prepareFrontend) — at layout time it does not exist
                # yet, so an unguarded retune() always raised
                # AttributeError (log noise; the parent's own onShow
                # retune is what actually tunes the frontend).
                # Retune only when the tuner is already prepared.
                try:
                    if getattr(self, "tuner", None) is not None:
                        self.retune()
                except Exception as e:
                    log_debug("Satfinder retune err: %s" % str(e))
                try:
                    self["config"].setList(self.list)
                except Exception as e:
                    log_debug("Satfinder list refresh err: %s" % str(e))

            def createConfig(self, *args, **kwargs):
                # Satfinder.createConfig() calls ScanSetup.createConfig()
                # (builds all config objects) and adds the retune
                # notifiers; then we set the feed values, so the
                # createSetup() that ScanSetup.__init__ runs next builds
                # the list with the feed's transponder already in place.
                # (Satfinder.createConfig takes no args — do not forward
                # the *args/**kwargs; the oe-alliance frontendData variant
                # only applies to ScanSetup itself.)
                Satfinder.createConfig(self)
                try:
                    feid = self.online4techfeeds_feid
                    # Tuner
                    try:
                        if hasattr(self, 'scan_nims') and self.scan_nims:
                            self.scan_nims.value = str(feid)
                    except:
                        pass
                    # Single transponder scan
                    try:
                        if hasattr(self, 'scan_type') and self.scan_type:
                            self.scan_type.value = "single_transponder"
                    except:
                        pass
                    # Satellite (value = orbital position, not index)
                    try:
                        orbpos = self.online4techfeeds_orbpos
                        if orbpos is not None and hasattr(self, 'scan_satselection'):
                            if feid < len(self.scan_satselection) and self.scan_satselection[feid] is not None:
                                self.scan_satselection[feid].value = orbpos
                    except:
                        pass
                    # Transponder
                    if hasattr(self, 'scan_sat'):
                        ss = self.scan_sat
                        try: ss.frequency.value = self.online4techfeeds_freq
                        except: pass
                        try: ss.symbolrate.value = self.online4techfeeds_sr
                        except: pass
                        try: ss.polarization.value = self.online4techfeeds_pol
                        except: pass
                        try: ss.system.value = SP.System_DVB_S2
                        except: pass
                        try: ss.modulation.value = SP.Modulation_8PSK
                        except: pass
                        try: ss.fec_s2.value = SP.FEC_Auto
                        except: pass
                        try: ss.inversion.value = SP.Inversion_Unknown
                        except: pass
                        try:
                            if hasattr(SP, 'RollOff_alpha_0_35'):
                                ss.rolloff.value = SP.RollOff_alpha_0_35
                        except: pass
                        try:
                            if hasattr(SP, 'Pilot_Unknown'):
                                ss.pilot.value = SP.Pilot_Unknown
                            elif hasattr(SP, 'Pilot_Auto'):
                                ss.pilot.value = SP.Pilot_Auto
                        except: pass
                        try:
                            if hasattr(ss, 'is_id_bool'):
                                ss.is_id_bool.value = False
                            if hasattr(ss, 'is_id'):
                                ss.is_id.value = NO_STREAM
                        except: pass
                        try:
                            if hasattr(ss, 'pls_mode'):
                                ss.pls_mode.value = PLS_GOLD
                            if hasattr(ss, 'pls_code'):
                                ss.pls_code.value = PLS_DEFAULT_GOLD
                        except: pass
                        try:
                            if hasattr(ss, 't2mi_plp_id_bool'):
                                ss.t2mi_plp_id_bool.value = False
                            if hasattr(ss, 't2mi_plp_id'):
                                ss.t2mi_plp_id.value = NO_T2MI
                            if hasattr(ss, 't2mi_pid'):
                                ss.t2mi_pid.value = T2MI_DEFAULT_PID
                        except: pass
                    log_debug("Satfinder createConfig apply DONE")
                except Exception as e:
                    import traceback
                    log_debug("Satfinder createConfig err: %s" % str(e))
                    log_debug(traceback.format_exc())

        session.open(Online4TechFeedsSatfinder)
        log_debug("Satfinder opened")
        return True
    except Exception as e:
        import traceback
        log_debug("Satfinder error: %s" % str(e))
        log_debug(traceback.format_exc())
        return False


def _open_native_scan(session, feed, feid, sat_idx, freq, sr, pol_int):
    try:
        from Screens.ScanSetup import ScanSetup
    except ImportError as e:
        log_debug("native ScanSetup import error: %s" % str(e))
        return False
    try:
        SP = eDVBFrontendParametersSatellite
        NO_STREAM = getattr(SP, 'No_Stream_Id_Filter', 0xFFFFFFFF)
        NO_T2MI = getattr(SP, 'No_T2MI_PLP_Id', 0xFFFFFFFF)
        T2MI_DEFAULT_PID = getattr(SP, 'T2MI_Default_Pid', 0x1FFF)
        PLS_DEFAULT_GOLD = getattr(SP, 'PLS_Default_Gold_Code', 0)
        PLS_GOLD = getattr(SP, 'PLS_Gold', 0)

        # Orbital position of the feed's satellite (ConfigSatlist values
        # are orbital positions, not indexes).
        orbpos = None
        try:
            sat_list = nimmanager.getSatListForNim(feid)
            if sat_idx is not None and 0 <= sat_idx < len(sat_list):
                orbpos = sat_list[sat_idx][0]
        except:
            orbpos = None
        log_debug("native ScanSetup: feid=%d sat_idx=%s orbpos=%s freq=%d sr=%d pol=%d" % (
            feid, str(sat_idx), str(orbpos), freq, sr, pol_int))

        # Arm the key pusher FIRST (wait mode): it writes the CW key +
        # restarts the emu once the user scans and zaps to the feed.
        cw = feed.get('cw', '')
        if cw:
            push_key_to_keyadder(session, cw, feed, wait=True)

        # v1.0.5 first-paint fix: the feed values are injected by
        # overriding createConfig(), NOT in onLayoutFinish.
        # ScanSetup.__init__ calls self.createConfig() and then
        # createSetup(), so the list is built with the feed values
        # from the very first paint. (the old onLayoutFinish approach set them in
        # onLayoutFinish + createSetup(), which left the list empty
        # until a second green press forced a re-render.)
        # There is no global config.scan that ScanSetup reads — its
        # config is built fresh in createConfig — so the override is
        # the only way to pre-fill before first paint.
        class Online4TechFeedsNativeScan(ScanSetup):
            def __init__(self, session):
                # Feed values must be set BEFORE ScanSetup.__init__,
                # because it calls self.createConfig() (our override).
                self.online4techfeeds_feed = feed
                self.online4techfeeds_feid = feid
                self.online4techfeeds_sat_idx = sat_idx
                self.online4techfeeds_orbpos = orbpos
                self.online4techfeeds_freq = freq
                self.online4techfeeds_sr = sr
                self.online4techfeeds_pol = pol_int
                ScanSetup.__init__(self, session)
                # v1.0.6 black-screen fix: Screen.__init__ sets
                # skinName to the subclass name
                # ("Online4TechFeedsNativeScan"), which has NO skin
                # entry, so the config list rendered empty/black.
                # Force the parent skin name so the image's own
                # ScanSetup skin (with its config list) is used.
                self.skinName = "ScanSetup"
                # Tune the frontend to the feed's transponder once the
                # screen is laid out (live signal bars). This only
                # tunes — it does not rebuild the list, so it cannot
                # cause the empty first paint (that was createSetup()).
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
                    log_debug("native ScanSetup list refresh err: %s" % str(e))

            def createConfig(self, *args, **kwargs):
                # Parent creates all config objects with defaults...
                # v1.0.6: the two ScanSetup variants call createConfig
                # differently (oe-alliance passes frontendData,
                # openatv passes nothing) — forward whatever we get.
                ScanSetup.createConfig(self, *args, **kwargs)
                # ...then we set the feed values, so the createSetup()
                # that ScanSetup.__init__ runs next builds the list
                # with the feed's transponder already in place.
                try:
                    feid = self.online4techfeeds_feid
                    # Tuner
                    try:
                        if hasattr(self, 'scan_nims') and self.scan_nims:
                            self.scan_nims.value = str(feid)
                    except:
                        pass
                    # Single transponder scan
                    try:
                        if hasattr(self, 'scan_type') and self.scan_type:
                            self.scan_type.value = "single_transponder"
                    except:
                        pass
                    # Satellite (value = orbital position, not index)
                    try:
                        orbpos = self.online4techfeeds_orbpos
                        if orbpos is not None and hasattr(self, 'scan_satselection'):
                            if feid < len(self.scan_satselection) and self.scan_satselection[feid] is not None:
                                self.scan_satselection[feid].value = orbpos
                    except:
                        pass
                    # Transponder
                    if hasattr(self, 'scan_sat'):
                        ss = self.scan_sat
                        try: ss.frequency.value = self.online4techfeeds_freq
                        except: pass
                        try: ss.symbolrate.value = self.online4techfeeds_sr
                        except: pass
                        try: ss.polarization.value = self.online4techfeeds_pol
                        except: pass
                        try: ss.system.value = SP.System_DVB_S2
                        except: pass
                        try: ss.modulation.value = SP.Modulation_8PSK
                        except: pass
                        try: ss.fec_s2.value = SP.FEC_Auto
                        except: pass
                        try: ss.inversion.value = SP.Inversion_Unknown
                        except: pass
                        try:
                            if hasattr(SP, 'RollOff_alpha_0_35'):
                                ss.rolloff.value = SP.RollOff_alpha_0_35
                        except: pass
                        try:
                            if hasattr(SP, 'Pilot_Unknown'):
                                ss.pilot.value = SP.Pilot_Unknown
                            elif hasattr(SP, 'Pilot_Auto'):
                                ss.pilot.value = SP.Pilot_Auto
                        except: pass
                        try:
                            if hasattr(ss, 'is_id_bool'):
                                ss.is_id_bool.value = False
                            if hasattr(ss, 'is_id'):
                                ss.is_id.value = NO_STREAM
                        except: pass
                        try:
                            if hasattr(ss, 'pls_mode'):
                                ss.pls_mode.value = PLS_GOLD
                            if hasattr(ss, 'pls_code'):
                                ss.pls_code.value = PLS_DEFAULT_GOLD
                        except: pass
                        try:
                            if hasattr(ss, 't2mi_plp_id_bool'):
                                ss.t2mi_plp_id_bool.value = False
                            if hasattr(ss, 't2mi_plp_id'):
                                ss.t2mi_plp_id.value = NO_T2MI
                            if hasattr(ss, 't2mi_pid'):
                                ss.t2mi_pid.value = T2MI_DEFAULT_PID
                        except: pass
                    log_debug("native ScanSetup createConfig apply DONE")
                except Exception as e:
                    import traceback
                    log_debug("native ScanSetup createConfig err: %s" % str(e))
                    log_debug(traceback.format_exc())

        session.open(Online4TechFeedsNativeScan)
        log_debug("native ScanSetup opened")
        return True
    except Exception as e:
        import traceback
        log_debug("native ScanSetup error: %s" % str(e))
        log_debug(traceback.format_exc())
        return False


def open_manual_scan(session, feed):
    # v1.0.7: Manual Scan (ScanSetup) as a secondary option, reached
    # from the Options menu. GREEN now opens the Signal Finder
    # (Satfinder); the Manual Scan code is kept, just rebound.
    try:
        satpos = _position_to_int(feed.get('position', '0'))
        feid, sat_idx = _get_tuner_for_position(satpos)
        if feid is None:
            session.open(MessageBox,
                "No DVB-S tuner found!",
                MessageBox.TYPE_ERROR)
            return False
        freq = int(feed.get('freq', 0))
        sr = int(feed.get('sr', 0))
        pol_int = _pol_to_int(feed.get('pol', 'H'))
        return _open_native_scan(session, feed, feid, sat_idx, freq, sr, pol_int)
    except Exception as e:
        log_debug("open_manual_scan err: %s" % str(e))
        return False


def open_signal_finder(session, feed):
    try:
        log_debug("=" * 50)
        log_debug("=== START (ATV v59.1 FINAL) ===")
        log_debug("feed: " + str(feed))

        satpos = _position_to_int(feed.get('position', '0'))
        log_debug("Calculated satpos = %d" % satpos)

        feid, sat_idx = _get_tuner_for_position(satpos)
        if feid is None:
            session.open(MessageBox,
                "No DVB-S tuner found!",
                MessageBox.TYPE_ERROR)
            return

        log_debug("Selected tuner=%d, sat_idx=%s" % (feid, str(sat_idx)))

        freq = int(feed.get('freq', 0))
        sr = int(feed.get('sr', 0))
        pol_int = _pol_to_int(feed.get('pol', 'H'))

        try:
            from Plugins.SystemPlugins.Signalfinder.plugin import SignalFinder
            log_debug("SignalFinder imported OK")
        except ImportError as e:
            log_debug("SignalFinder import error: %s" % str(e))
            # No system SignalFinder (e.g. EGAMI) -> try the image's own
            # Signal Finder (Satfinder) first, then Manual Scan, then
            # the self-contained finder.
            if _open_satfinder(session, feed, feid, sat_idx, freq, sr, pol_int):
                return
            if _open_native_scan(session, feed, feid, sat_idx, freq, sr, pol_int):
                return
            log_debug("opening self-contained fallback finder")
            session.open(Online4TechFeedsFallbackFinder, feed, feid, sat_idx, freq, sr, pol_int)
            return

        FEED_FREQ = freq
        FEED_SR = sr
        FEED_POL = pol_int
        FEED_FEID = feid
        FEED_SAT_IDX = sat_idx

        SP = eDVBFrontendParametersSatellite
        NO_STREAM = getattr(SP, 'No_Stream_Id_Filter', 0xFFFFFFFF)
        NO_T2MI = getattr(SP, 'No_T2MI_PLP_Id', 0xFFFFFFFF)
        T2MI_DEFAULT_PID = getattr(SP, 'T2MI_Default_Pid', 0x1FFF)
        PLS_DEFAULT_GOLD = getattr(SP, 'PLS_Default_Gold_Code', 0)
        PLS_GOLD = getattr(SP, 'PLS_Gold', 0)

        log_debug("constants: NO_STREAM=0x%X NO_T2MI=0x%X T2MI_PID=0x%X" % (
            NO_STREAM, NO_T2MI, T2MI_DEFAULT_PID))

        class Online4TechFeedsSignalFinder(SignalFinder):
            def __init__(self, session):
                SignalFinder.__init__(self, session)
                self.online4techfeeds_feed_cw = feed.get('cw', '')
                self.online4techfeeds_feed_data = feed
                self._online4techfeeds_ready = False
                self._online4techfeeds_timer = eTimer()
                try:
                    self._online4techfeeds_timer.timeout.connect(self._online4techfeeds_apply)
                except:
                    self._online4techfeeds_timer.callback.append(self._online4techfeeds_apply)
                self._online4techfeeds_timer.start(300, False)

            def _online4techfeeds_apply(self):
                if self._online4techfeeds_ready:
                    return
                if not hasattr(self, 'frontend') or self.frontend is None:
                    return
                if not hasattr(self, 'tuner') or self.tuner is None:
                    return

                self._online4techfeeds_ready = True
                self._online4techfeeds_timer.stop()
                log_debug("Online4TechFeeds applying (frontend ready)")

                try:
                    if hasattr(self, 'scan_nims') and self.scan_nims:
                        try: self.scan_nims.value = str(FEED_FEID)
                        except: pass

                    if FEED_SAT_IDX is not None and hasattr(self, 'scan_satselection'):
                        try:
                            if len(self.scan_satselection) > FEED_FEID:
                                self.scan_satselection[FEED_FEID].value = FEED_SAT_IDX
                        except: pass

                    if hasattr(self, 'scan_type') and self.scan_type:
                        try: self.scan_type.value = "single_transponder"
                        except: pass

                    if hasattr(self, 'scan_sat') and self.scan_sat:
                        ss = self.scan_sat
                        try: ss.frequency.value = FEED_FREQ
                        except: pass
                        try: ss.symbolrate.value = FEED_SR
                        except: pass
                        try: ss.polarization.value = FEED_POL
                        except: pass

                        try:
                            if hasattr(ss, 'system'):
                                ss.system.value = SP.System_DVB_S2
                                log_debug("system = System_DVB_S2")
                        except: pass

                        try:
                            if hasattr(ss, 'modulation'):
                                ss.modulation.value = SP.Modulation_8PSK
                        except: pass
                        try:
                            if hasattr(ss, 'fec'):
                                ss.fec.value = SP.FEC_Auto
                        except: pass
                        try:
                            if hasattr(ss, 'fec_s2'):
                                ss.fec_s2.value = SP.FEC_Auto
                        except: pass
                        try:
                            if hasattr(ss, 'pilot'):
                                if hasattr(SP, 'Pilot_Unknown'):
                                    ss.pilot.value = SP.Pilot_Unknown
                                elif hasattr(SP, 'Pilot_Auto'):
                                    ss.pilot.value = SP.Pilot_Auto
                        except: pass
                        try:
                            if hasattr(ss, 'rolloff'):
                                ss.rolloff.value = SP.RollOff_alpha_0_35
                        except: pass
                        try:
                            if hasattr(ss, 'inversion'):
                                ss.inversion.value = SP.Inversion_Unknown
                        except: pass

                        try:
                            if hasattr(ss, 'is_id_bool'):
                                ss.is_id_bool.value = False
                            if hasattr(ss, 'is_id'):
                                ss.is_id.value = NO_STREAM
                                log_debug("scan_sat.is_id = 0x%X" % NO_STREAM)
                        except: pass
                        try:
                            if hasattr(ss, 'pls_mode'):
                                ss.pls_mode.value = PLS_GOLD
                            if hasattr(ss, 'pls_code'):
                                ss.pls_code.value = PLS_DEFAULT_GOLD
                        except: pass
                        try:
                            if hasattr(ss, 't2mi_plp_id_bool'):
                                ss.t2mi_plp_id_bool.value = False
                            if hasattr(ss, 't2mi_plp_id'):
                                ss.t2mi_plp_id.value = NO_T2MI
                            if hasattr(ss, 't2mi_pid'):
                                ss.t2mi_pid.value = T2MI_DEFAULT_PID
                        except: pass

                    try: self.createSetup()
                    except Exception as e:
                        log_debug("createSetup err: %s" % str(e))
                    try: self.retune()
                    except Exception as e:
                        log_debug("retune err: %s" % str(e))

                    log_debug("Online4TechFeeds apply DONE")
                except Exception as e:
                    import traceback
                    log_debug("_online4techfeeds_apply err: %s" % str(e))
                    log_debug(traceback.format_exc())

            def keyGo(self):
                log_debug("=== keyGo OVERRIDE (ATV v59.1) ===")
                if not self._online4techfeeds_ready:
                    log_debug("not ready yet")
                    return

                try:
                    parm = SP()
                    parm.frequency = FEED_FREQ * 1000
                    parm.symbol_rate = FEED_SR * 1000
                    parm.polarisation = FEED_POL
                    parm.system = SP.System_DVB_S2
                    parm.modulation = SP.Modulation_8PSK
                    parm.fec = SP.FEC_Auto
                    parm.inversion = SP.Inversion_Unknown

                    try:
                        if hasattr(SP, 'RollOff_alpha_0_35'):
                            parm.rolloff = SP.RollOff_alpha_0_35
                    except: pass
                    try:
                        if hasattr(SP, 'Pilot_Unknown'):
                            parm.pilot = SP.Pilot_Unknown
                        elif hasattr(SP, 'Pilot_Auto'):
                            parm.pilot = SP.Pilot_Auto
                    except: pass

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
                        except: pass

                    try:
                        sat_list = nimmanager.getSatListForNim(FEED_FEID)
                        if FEED_SAT_IDX is not None and FEED_SAT_IDX < len(sat_list):
                            parm.orbital_position = sat_list[FEED_SAT_IDX][0]
                    except: pass

                    try:
                        log_debug("transponder: freq=%d sr=%d pol=%d sys=%d mod=%d fec=%d is_id=0x%X" % (
                            parm.frequency, parm.symbol_rate, parm.polarisation,
                            parm.system, parm.modulation, parm.fec,
                            getattr(parm, 'is_id', 0)))
                    except: pass

                    tlist = [parm]
                except Exception as e:
                    import traceback
                    log_debug("transponder build err: %s" % str(e))
                    log_debug(traceback.format_exc())
                    return

                flags = 0
                try:
                    if hasattr(self, 'scan_networkScan') and self.scan_networkScan.value:
                        flags |= eComponentScan.scanNetworkSearch
                    if hasattr(self, 'scan_onlyfree') and self.scan_onlyfree.value:
                        flags |= eComponentScan.scanOnlyFree
                    for x in self["config"].list:
                        try: x[1].save()
                        except: pass
                except: pass

                try: self.tuneTimer.stop()
                except: pass
                try: self.deInitFrontend()
                except: pass

                log_debug("opening ServiceScan feid=%d flags=%d" % (FEED_FEID, flags))
                session = self.session
                session.openWithCallback(
                    self.serviceScanFinished,
                    ServiceScan,
                    [{"transponders": tlist, "feid": FEED_FEID, "flags": flags}]
                )

            def serviceScanFinished(self, answer=None):
                log_debug("ServiceScan finished: %s" % str(answer))
                try:
                    if answer is not True:
                        self.session.openWithCallback(
                            self.restartSignalFinder,
                            MessageBox,
                            "Do you want to scan another transponder/satellite?",
                            MessageBox.TYPE_YESNO,
                            timeout=10)
                    elif answer is True:
                        self.restartPrevService(True)
                except Exception as e:
                    log_debug("serviceScanFinished err: %s" % str(e))

        def on_closed(answer=None):
            log_debug("SignalFinder closed")
            cw = feed.get('cw', '')
            if cw:
                push_key_to_keyadder(session, cw, feed)

        session.openWithCallback(on_closed, Online4TechFeedsSignalFinder)
        log_debug("screen opened")

    except Exception as e:
        import traceback
        log_debug("FATAL: " + str(e))
        log_debug(traceback.format_exc())
        session.open(MessageBox, "Error: " + str(e),
                     MessageBox.TYPE_ERROR, timeout=8)