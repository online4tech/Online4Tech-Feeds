# -*- coding: utf-8 -*-
"""
softcam_keys - shared SoftCam.Key + emulator helper for Online4Tech Feeds
=========================================================================
One implementation used by signalfinder_atv / _obh / _pli_py2 and plugin.py
(they used to carry three diverging copies). No enigma2 imports at module
level, so the logic can be unit-tested on a PC. Python 2 and 3 compatible.

What it fixes
-------------
* WHERE the key is written
    - the running emulator's own config dir (from its /proc cmdline "-c DIR")
      is searched first, then its .version file, then the standard dirs;
    - a BISS line for the same service id is REPLACED in place (the old
      code appended a second line, and the emulator uses the first match,
      so a changed key kept the old, wrong CW);
    - the write is atomic (temp file + rename) so a full disk / power cut
      can never leave a truncated SoftCam.Key;
    - if no SoftCam.Key exists at all it is created in the running
      emulator's config dir instead of failing.
* HOW FAST the emulator restarts
    - the restart runs in a background thread (the GUI no longer freezes),
      SIGTERM waits at most 0.6 s before SIGKILL, kernel threads / zombies
      are never waited on, and the service is re-tuned as soon as the
      emulator is up (restart_and_replay).
    - a restart is only done when it is really needed (key written/changed
      or the emulator started before the key file was last modified).
"""

from __future__ import print_function

import errno
import glob
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import time

LOG_FILE = "/tmp/Online4TechFeeds.log"

EMU_KEYWORDS = ("oscam", "ncam", "gcam", "cccam", "mgcamd", "gbox",
                "wicardd", "doscam", "scam", "rqcamd", "evocamd",
                "newcs", "mpcs", "hypercam", "oscam-emu", "camd3",
                "icam", "powercam", "ultracam", "supcam")

STD_DIRS = [
    "/etc/tuxbox/config/oscam-emu",
    "/etc/tuxbox/config/oscam-trunk",
    "/etc/tuxbox/config/oscam-icam",
    "/etc/tuxbox/config/oscam-smod",
    "/etc/tuxbox/config/oscam-stable",
    "/etc/tuxbox/config/oscam",
    "/etc/tuxbox/config/ncam",
    "/etc/tuxbox/config/gcam",
    "/etc/tuxbox/config",
    "/var/tuxbox/config",
    "/usr/keys",
    "/var/keys",
    "/etc",
]

# Parent directories scanned 1-level deep for ANY installed emulator config dir
# (e.g. /etc/tuxbox/config/oscam-icam, /usr/keys/oscam_atv_emu, /var/tuxbox/config/ncam)
EMU_SCAN_ROOTS = (
    "/etc/tuxbox/config",
    "/var/tuxbox/config",
    "/usr/keys",
    "/var/keys",
)

EMU_MARKER_FILES = (
    "SoftCam.Key",
    "oscam.conf",
    "oscam.server",
    "ncam.conf",
    "ncam.server",
    "gcam.conf",
    "gcam.server",
    "CCcam.cfg",
    "wicardd.conf",
)

VERSION_FILES = [
    "/tmp/.oscam/oscam.version",
    "/tmp/.ncam/ncam.version",
    "/tmp/.gcam/gcam.version",
]

DEFAULT_KEY_FILE = "/usr/keys/SoftCam.Key"

# Set by upsert_key(): True when the last call added/replaced a line
# (i.e. the emulator has to reload its keys).
LAST_CHANGED = False
LAST_KEYSTR = ""

# "F 1A2B3C4D 00 0123456789ABCDEF" or "F 1A2B3C4D 00000000 01 23 45 67 89 AB CD EF"
_KEY_RE = re.compile(
    br"^\s*([A-Za-z])\s+([0-9A-Fa-f]+)\s+([0-9A-Fa-f]+)\s+((?:[0-9A-Fa-f]{2}\s*){8})(?![0-9A-Fa-f])")


def log_debug(msg):
    try:
        with open(LOG_FILE, "a") as f:
            f.write("[SoftcamKeys] %s\n" % msg)
    except Exception:
        pass


def _b(s):
    """text -> bytes (py2/py3)."""
    if isinstance(s, bytes):
        return s
    return s.encode("utf-8", "ignore")


# ============================================================
# Running emulators
# ============================================================
def _read_argv(pid):
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            raw = f.read()
    except Exception:
        return []
    parts = [p for p in raw.split(b"\x00") if p]
    out = []
    for p in parts:
        try:
            out.append(p.decode("utf-8", "ignore"))
        except Exception:
            out.append(str(p))
    return out


def _proc_start_epoch(pid):
    """Wall-clock start time of a pid (None when unknown)."""
    try:
        with open("/proc/%d/stat" % pid, "r") as f:
            stat_txt = f.read()
        fields = stat_txt[stat_txt.rfind(")") + 2:].split()
        start_ticks = float(fields[19])          # field 22 overall
        hz = float(os.sysconf(os.sysconf_names["SC_CLK_TCK"]))
        with open("/proc/uptime", "r") as f:
            uptime = float(f.read().split()[0])
        return time.time() - uptime + start_ticks / hz
    except Exception:
        return None


def running_emus():
    """Running softcam processes: list of dicts (pid, comm, exe, argv,
    start). Kernel threads (empty cmdline / no exe), enigma2, zombies
    and this process are skipped -- they can never be restarted and the
    old code wasted its whole 2 s kill-wait on them."""
    found = []
    me = os.getpid()
    for proc_dir in glob.glob("/proc/[0-9]*"):
        try:
            pid = int(os.path.basename(proc_dir))
            if pid == me:
                continue
            with open(os.path.join(proc_dir, "comm"), "r") as f:
                comm = f.read().strip()
            low = comm.lower()
            if "enigma" in low or low.startswith("python"):
                continue
            if not any(kw in low for kw in EMU_KEYWORDS):
                continue
            try:
                exe = os.readlink(os.path.join(proc_dir, "exe"))
            except Exception:
                exe = ""
            argv = _read_argv(pid)
            if not exe or not argv:
                continue
            if exe.endswith(" (deleted)"):
                exe = exe[:-len(" (deleted)")]
            if _pid_is_gone(pid):
                continue
            found.append({"pid": pid, "comm": comm, "exe": exe,
                          "argv": argv, "start": _proc_start_epoch(pid)})
        except Exception:
            continue
    return found


def _config_dir_from_argv(argv):
    """-c DIR | -c=DIR | -cDIR | --config-dir DIR | --config-dir=DIR."""
    for i, a in enumerate(argv):
        if a in ("-c", "--config-dir"):
            if i + 1 < len(argv):
                return argv[i + 1]
        elif a.startswith("--config-dir="):
            return a.split("=", 1)[1]
        elif a.startswith("-c=") and len(a) > 3:
            return a[3:]
        elif a.startswith("-c/"):
            return a[2:]
    return None


def _version_file_dir(path):
    try:
        if os.path.exists(path):
            with open(path, "r") as f:
                for line in f:
                    if "configdir:" in line.lower():
                        d = line.split(":", 1)[1].strip()
                        if d:
                            return d
    except Exception:
        pass
    return None


def _version_files():
    """Known + dynamically discovered /tmp/.*/*.version files."""
    files = list(VERSION_FILES)
    try:
        for p in glob.glob("/tmp/.*/*.version"):
            if p not in files:
                files.append(p)
    except Exception:
        pass
    return files


def _server_key_paths(cfg_dir):
    """Extract any explicit SoftCam.Key path from oscam.server / ncam.server / gcam.server."""
    found = []
    for fn in ("oscam.server", "ncam.server", "gcam.server"):
        sp = os.path.join(cfg_dir, fn)
        if not os.path.isfile(sp):
            continue
        try:
            with open(sp, "r") as f:
                for line in f:
                    low = line.strip()
                    if not low or low.startswith("#") or low.startswith(";"):
                        continue
                    if low.lower().startswith("device") and "=" in low:
                        val = low.split("=", 1)[1].strip()
                        if "softcam.key" in val.lower() and os.path.isabs(val):
                            found.append(val)
        except Exception:
            pass
    return found


def _installed_emu_dirs():
    """Discover ALL installed emulator config directories on the receiver."""
    found = []
    for root in EMU_SCAN_ROOTS:
        if not os.path.isdir(root):
            continue
        try:
            for name in sorted(os.listdir(root)):
                sub = os.path.join(root, name)
                if not os.path.isdir(sub):
                    continue
                if any(os.path.isfile(os.path.join(sub, m)) for m in EMU_MARKER_FILES):
                    found.append(sub)
        except Exception:
            pass
    return found


def config_dirs(emus=None):
    """Ordered, de-duplicated config dirs: the running emu's own dir
    first (the place its SoftCam.Key is really read from), followed by
    all installed emulators' config dirs and standard dirs."""
    dirs = []
    try:
        for e in (emus if emus is not None else running_emus()):
            d = _config_dir_from_argv(e["argv"])
            if d:
                dirs.append(d)
    except Exception:
        pass
    for vf in _version_files():
        d = _version_file_dir(vf)
        if d:
            dirs.append(d)
    dirs.extend(_installed_emu_dirs())
    dirs.extend(STD_DIRS)
    out = []
    seen = set()
    for d in dirs:
        d = d.rstrip("/") or "/"
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


def find_key_files(emus=None):
    """All EXISTING SoftCam.Key files (symlinks de-duplicated), the
    running emulator's file first, including any explicit device path
    configured in oscam.server / ncam.server / gcam.server."""
    found = []
    seen = set()

    def _add(k):
        if not os.path.isfile(k):
            return
        real = os.path.realpath(k)
        if real in seen:
            return
        seen.add(real)
        found.append(k)

    for d in config_dirs(emus):
        for explicit in _server_key_paths(d):
            _add(explicit)
        _add(os.path.join(d, "SoftCam.Key"))
    return found


def primary_key_file():
    files = find_key_files()
    return files[0] if files else DEFAULT_KEY_FILE


def ensure_key_file():
    """Ensure SoftCam.Key exists in the running emulator's config dir
    AND in every installed emulator config dir (so switching emulators
    always has the key ready). Returns the primary SoftCam.Key path."""
    emus = running_emus()
    target_dirs = []
    for e in emus:
        d = _config_dir_from_argv(e["argv"])
        if d and os.path.isdir(d):
            target_dirs.append(d)
    for vf in _version_files():
        d = _version_file_dir(vf)
        if d and os.path.isdir(d):
            target_dirs.append(d)
    for d in _installed_emu_dirs():
        if os.path.isdir(d):
            target_dirs.append(d)

    seen_dirs = set()
    for d in target_dirs:
        rd = os.path.realpath(d)
        if rd in seen_dirs:
            continue
        seen_dirs.add(rd)
        target = os.path.join(d, "SoftCam.Key")
        if not os.path.isfile(target):
            try:
                with open(target, "ab"):
                    pass
                log_debug("created missing %s" % target)
            except Exception as ex:
                log_debug("cannot create %s: %s" % (target, ex))

    files = find_key_files(emus)
    if files:
        return files[0]
    # Fallback: create in /usr/keys if writable
    if os.path.isdir("/usr/keys"):
        try:
            with open(DEFAULT_KEY_FILE, "ab"):
                pass
            log_debug("created fallback %s" % DEFAULT_KEY_FILE)
            return DEFAULT_KEY_FILE
        except Exception as ex:
            log_debug("cannot create %s: %s" % (DEFAULT_KEY_FILE, ex))
    return None


# ============================================================
# Key writing
# ============================================================
def _norm_cw_bytes(raw_cw):
    return re.sub(br"\s+", b"", raw_cw).upper()


def parse_key_line(keystr):
    """'F 1A2B3C4D 00 0123456789ABCDEF' -> (kind, id, slot, cw) or None."""
    m = _KEY_RE.match(_b(keystr))
    if not m:
        return None
    cw = _norm_cw_bytes(m.group(4))
    if len(cw) != 16:
        return None
    return (m.group(1).upper(), m.group(2).upper(),
            int(m.group(3), 16), cw)


def _same_id(a, b):
    return a[0] == b[0] and a[1] == b[1] and a[2] == b[2]


def _atomic_write(path, data):
    """Write `data` to `path` via temp file + rename (never truncates
    the live file). Falls back to an in-place rewrite only when rename
    is impossible (bind-mounted single file)."""
    real = os.path.realpath(path)
    tmp = real + ".o4t.tmp"
    try:
        try:
            st = os.stat(real)
            mode = stat.S_IMODE(st.st_mode)
        except Exception:
            st = None
            mode = 0o644
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        try:
            os.chmod(tmp, mode)
            if st is not None:
                os.chown(tmp, st.st_uid, st.st_gid)
        except Exception:
            pass
        getattr(os, "replace", os.rename)(tmp, real)
        return
    except Exception as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        code = getattr(e, "errno", None)
        if code in (errno.EBUSY, errno.EXDEV, errno.EPERM, errno.EACCES):
            with open(real, "r+b") as f:
                f.write(data)
                f.truncate()
            return
        raise


def _upsert_file(path, new_key, new_line_text):
    """-> 'present' | 'added' | 'replaced' (raises on I/O error)."""
    with open(path, "rb") as f:
        data = f.read()
    lines = data.split(b"\n")
    hits = []
    for i, ln in enumerate(lines):
        m = _KEY_RE.match(ln)
        if not m:
            continue
        cur = (m.group(1).upper(), m.group(2).upper(),
               int(m.group(3), 16), _norm_cw_bytes(m.group(4)))
        if _same_id(cur, new_key):
            hits.append((i, cur[3]))

    if len(hits) == 1 and hits[0][1] == new_key[3]:
        return "present"            # exactly one line and it is right

    new_bytes = _b(new_line_text)
    if hits:
        # Keep ONE line per id (parsers differ on first-wins / last-wins):
        # the first line that already has the right CW, else the first
        # line rewritten with the new key. Every other line of that id
        # is dropped.
        right = [i for i, cw in hits if cw == new_key[3]]
        keep_i = right[0] if right else hits[0][0]
        crlf = lines[keep_i].endswith(b"\r")
        drop = set(i for i, _cw in hits if i != keep_i)
        out = []
        for i, ln in enumerate(lines):
            if i in drop:
                continue
            if i == keep_i and not right:
                out.append(new_bytes + (b"\r" if crlf else b""))
            else:
                out.append(ln)
        _atomic_write(path, b"\n".join(out))
        return "replaced"

    # not there yet: plain append (needs no temp file / extra space)
    prefix = b""
    if data and not data.endswith(b"\n"):
        prefix = b"\n"
    with open(path, "ab") as f:
        f.write(prefix + new_bytes + b"\n")
        f.flush()
        try:
            os.fsync(f.fileno())
        except Exception:
            pass
    return "added"


def upsert_key(keystr, datastr=None):
    """Put the BISS key line `keystr` into every SoftCam.Key file.

    A line for the same id with another CW is replaced in place, an
    identical line is left alone, a missing one is appended. No file is
    created unless none exists (then the running emu's dir is used).
    Returns (ok, n_present, n_written); sets LAST_CHANGED."""
    global LAST_CHANGED, LAST_KEYSTR
    LAST_CHANGED = False
    LAST_KEYSTR = keystr
    new_key = parse_key_line(keystr)
    text = (datastr if datastr is not None else keystr)
    text = text.strip("\r\n")
    ensure_key_file()
    n_present = 0
    n_written = 0
    for kp in find_key_files():
        try:
            if new_key is None:      # unparsable: exact-line fallback
                with open(kp, "rb") as f:
                    if _b(keystr) in f.read():
                        n_present += 1
                        continue
                with open(kp, "ab") as f:
                    f.write(b"\n" + _b(text) + b"\n")
                n_present += 1
                n_written += 1
                continue
            res = _upsert_file(kp, new_key, text)
            n_present += 1
            if res != "present":
                n_written += 1
            log_debug("SoftCam.Key %s -> %s" % (kp, res))
        except Exception as e:
            log_debug("write SoftCam.Key %s err: %s" % (kp, e))
    LAST_CHANGED = n_written > 0
    log_debug("BISS key in %d SoftCam.Key file(s), %d changed" % (n_present, n_written))
    return (n_present > 0), n_present, n_written


def key_present(keystr):
    """True when the effective (first) line for this id in the primary
    SoftCam.Key already holds exactly this CW."""
    try:
        want = parse_key_line(keystr)
        if want is None:
            return False
        files = find_key_files()
        if not files:
            return False
        with open(files[0], "rb") as f:
            for ln in f.read().split(b"\n"):
                m = _KEY_RE.match(ln)
                if not m:
                    continue
                cur = (m.group(1).upper(), m.group(2).upper(),
                       int(m.group(3), 16), _norm_cw_bytes(m.group(4)))
                if _same_id(cur, want):
                    return cur[3] == want[3]
        return False
    except Exception:
        return False


def remove_marked_lines(markers):
    """Remove every line containing one of `markers` from ALL SoftCam.Key
    files (backup `<file>.bak.online4techfeeds` first). -> (n_removed,
    n_files_changed)."""
    total = 0
    changed = 0
    for kp in find_key_files():
        try:
            with open(kp, "rb") as f:
                data = f.read()
            lines = data.split(b"\n")
            keep = [ln for ln in lines
                    if not any(_b(m) in ln for m in markers)]
            n = len(lines) - len(keep)
            if n <= 0:
                continue
            try:
                with open(kp + ".bak.online4techfeeds", "wb") as bf:
                    bf.write(data)
            except Exception as e:
                log_debug("backup %s err: %s" % (kp, e))
            _atomic_write(kp, b"\n".join(keep))
            total += n
            changed += 1
        except Exception as e:
            log_debug("clear %s err: %s" % (kp, e))
    return total, changed


# ============================================================
# Emulator restart
# ============================================================
def _pid_is_gone(pid):
    """True when the pid no longer exists or is a zombie."""
    try:
        with open("/proc/%d/stat" % pid, "r") as f:
            s = f.read()
        r = s.rfind(")")
        if r != -1:
            fields = s[r + 2:].split()
            if fields and fields[0] in ("Z", "X"):
                return True
        return False
    except Exception:
        return True


def _wait_gone(pids, timeout_s, step=0.02):
    start = time.time()
    while time.time() - start < timeout_s:
        if all(_pid_is_gone(p) for p in pids):
            break
        time.sleep(step)
    return time.time() - start


def _wait_up(exes, timeout_s, step=0.03, exclude_pids=None):
    wanted = set(exes)
    old = set(exclude_pids or ())
    start = time.time()
    while time.time() - start < timeout_s:
        for e in running_emus():
            if e["exe"] in wanted and e["pid"] not in old:
                return time.time() - start
        time.sleep(step)
    return time.time() - start


def emu_needs_reload():
    """True when a softcam is running that STARTED BEFORE a SoftCam.Key
    it uses was last modified (it never loaded that key)."""
    try:
        emus = running_emus()
        if not emus:
            return False
        files = find_key_files(emus)
        newest = 0
        for k in files:
            try:
                newest = max(newest, os.path.getmtime(k))
            except Exception:
                pass
        if not newest:
            return False
        for e in emus:
            if e["start"] is not None and newest > e["start"]:
                return True
    except Exception:
        pass
    return False


def _devnull():
    return open(os.devnull, "r+b")


_RESTART_LOCK = threading.Lock()


def restart_emulator(term_wait=0.6, kill_wait=0.6, up_wait=2.0):
    """Kill and relaunch every running softcam with its own command
    line. Blocking (use RestartJob / restart_and_replay from the GUI
    thread). Serialised: two restarts can never overlap and leave a
    duplicate emulator. True when at least one emu was relaunched."""
    with _RESTART_LOCK:
        return _restart_emulator_locked(term_wait, kill_wait, up_wait)


def _restart_emulator_locked(term_wait, kill_wait, up_wait):
    emus = running_emus()
    if not emus:
        log_debug("restart_emulator: no emu running")
        return False
    pids = [e["pid"] for e in emus]
    log_debug("restart_emulator: %s" % ", ".join(
        "%s[%d]" % (e["comm"], e["pid"]) for e in emus))
    for p in pids:
        try:
            os.kill(p, signal.SIGTERM)
        except Exception:
            pass
    waited = _wait_gone(pids, term_wait)
    for p in pids:
        if not _pid_is_gone(p):
            try:
                os.kill(p, signal.SIGKILL)
            except Exception:
                pass
    waited += _wait_gone(pids, kill_wait)
    log_debug("restart_emulator: stopped in %.2fs" % waited)

    started = set()
    seen = set()
    for e in emus:
        exe = e["exe"]
        if not exe or not os.path.exists(exe):
            continue
        argv = list(e["argv"])
        if argv and argv[0] != exe:
            argv[0] = exe
        cmd = argv if argv else [exe]
        key = "\x00".join(cmd)
        if key in seen:
            continue
        seen.add(key)
        dn = None
        try:
            dn = _devnull()
            kw = {"stdin": dn, "stdout": dn, "stderr": dn, "close_fds": True}
            if sys.version_info[0] >= 3:
                kw["start_new_session"] = True    # thread-safe on py3
            elif hasattr(os, "setsid"):
                kw["preexec_fn"] = os.setsid      # py2
            subprocess.Popen(cmd, **kw)
            started.add(exe)
            log_debug("restart_emulator: started %s" % " ".join(cmd))
        except Exception as ex:
            log_debug("restart_emulator: Popen err %s: %s" % (exe, ex))
        finally:
            try:
                if dn is not None:
                    dn.close()
            except Exception:
                pass
    if started:
        log_debug("restart_emulator: up after %.2fs" % _wait_up(
            started, up_wait, exclude_pids=pids))
    return bool(started)


class RestartJob(object):
    """restart_emulator() in a daemon thread. `finished` flips to True
    when done, `restarted` holds the result."""

    def __init__(self):
        self.finished = False
        self.restarted = False
        self.started_at = time.time()

    def _run(self):
        try:
            self.restarted = restart_emulator()
        except Exception as e:
            log_debug("RestartJob err: %s" % e)
        self.finished = True

    def start(self):
        try:
            t = threading.Thread(target=self._run)
            t.daemon = True
            t.start()
        except Exception as e:
            log_debug("RestartJob thread err: %s" % e)
            self._run()
        return self


_replay_state = {"timer": None, "job": None, "ref": None, "session": None,
                 "settle": 0.80, "on_done": None, "up_at": None}


# gap between closing and reopening the channel, like a manual zap
REPLAY_GAP_MS = 500
RETRY_GAPS_MS = (400, 1000, 2000, 3000)
# False for 4:2:2 feeds: they decrypt but the box can never show them
PICTURE_EXPECTED = True
_gap_state = {"timer": None}


def _force_retune(session, ref, gap_ms=None):
    """Close `ref`, wait a moment, open it again, so Enigma2 sends a new
    PMT to the softcam. Closing and reopening in the same instant is not
    always seen as a channel change (the user then had to zap away and
    back by hand)."""
    try:
        session.nav.stopService()
    except Exception:
        pass
    try:
        from enigma import eTimer
    except Exception:
        session.nav.playService(ref)
        return

    def _play():
        try:
            # the user picked another channel during the gap: leave it
            if session.nav.getCurrentlyPlayingServiceReference() is None:
                session.nav.playService(ref)
        except Exception as e:
            log_debug("replay err: %s" % e)

    t = eTimer()
    try:
        t.timeout.connect(_play)
    except Exception:
        t.callback.append(_play)
    _gap_state["timer"] = t
    t.start(gap_ms or REPLAY_GAP_MS, True)


def _has_picture(session):
    """True / False for the service on screen, None when unknown."""
    try:
        from enigma import iServiceInformation
        info = session.nav.getCurrentService().info()
        return info.getInfo(iServiceInformation.sVideoHeight) > 0
    except Exception:
        return None


def _needs_zap(picture, state, fresh):
    """Zap again? A good ECM is not enough: the decoder can sit on
    0x0 although the emu answered (seen on openATV / Vu+ Duo 4K SE)."""
    if PICTURE_EXPECTED:
        return picture is False
    return state == "bad"


def _ecm_is_fresh(since):
    try:
        return os.path.getmtime(ECM_INFO) >= since
    except Exception:
        return False


def restart_and_replay(session, ref=None, settle_ms=800, on_done=None,
                       timeout_s=8.0):
    """Restart the emulator in the background and force re-tune `ref`
    (default: the service playing now) as soon as it is up and settled --
    but only if that service is still the one on screen. GUI never blocks."""
    try:
        from enigma import eTimer
    except Exception:
        # not inside enigma2 (tests) -> blocking fallback
        ok = restart_emulator()
        if on_done:
            on_done(ok)
        return None

    st = _replay_state
    try:
        if st["timer"] is not None:
            st["timer"].stop()
    except Exception:
        pass
    if ref is None:
        try:
            ref = session.nav.getCurrentlyPlayingServiceReference()
        except Exception:
            ref = None
    st.update({"session": session, "ref": ref, "on_done": on_done,
               "up_at": None, "settle": settle_ms / 1000.0})
    st["job"] = RestartJob().start()
    started = time.time()

    def _same_service():
        try:
            cur = session.nav.getCurrentlyPlayingServiceReference()
            return (ref is not None and cur is not None and
                    cur.toString() == ref.toString())
        except Exception:
            return False

    def _tick():
        job = st["job"]
        if not job.finished and time.time() - started < timeout_s:
            return                       # keep polling
        try:
            st["timer"].stop()
        except Exception:
            pass
        if st["up_at"] is None and job.restarted:
            st["up_at"] = time.time()
            # settle: let the emu connect to enigma2's camd.socket
            try:
                st["timer"].start(int(st["settle"] * 1000), True)
                return
            except Exception:
                pass
        # emu is up (or restart failed): force re-tune so dvbapi re-sends the PMT
        try:
            if _same_service():
                # also when no emu could be restarted: the key is written
                log_debug("restart_and_replay: force re-tune after %.2fs "
                          "(restarted=%s)" %
                          (time.time() - started, job.restarted))
                _force_retune(session, ref)
                schedule_ecm_check(session, ref)
        except Exception as e:
            log_debug("restart_and_replay retune err: %s" % e)
        cb = st["on_done"]
        if cb:
            try:
                cb(job.restarted)
            except Exception:
                pass

    timer = eTimer()
    try:
        timer.timeout.connect(_tick)
    except Exception:
        timer.callback.append(_tick)
    st["timer"] = timer
    timer.start(80, False)
    return st["job"]


# ============================================================
# Did the emulator really pick the key up?  (v1.0.26)
# ============================================================
ECM_INFO = "/tmp/ecm.info"
DIAG_FILE = "/tmp/Online4TechFeeds_diag.txt"


def read_ecm_info():
    """/tmp/ecm.info as a dict of lower-case keys, or None."""
    try:
        with open(ECM_INFO, "r") as f:
            txt = f.read()
    except Exception:
        return None
    d = {}
    for ln in txt.splitlines():
        if ":" in ln:
            k, v = ln.split(":", 1)
            d[k.strip().lower()] = v.strip()
    return d or None


def ecm_state():
    """'good' | 'bad' | 'none' for the service on screen.
    bad = BISS (caid 2600) answered with a dummy CW (all zero or
    10 00 00 ...) i.e. the emulator did not find / load the key."""
    d = read_ecm_info()
    if not d:
        return "none", d
    caid = d.get("caid", "").lower().replace("0x", "")
    if caid and caid != "2600":
        return "none", d
    cw0 = d.get("cw0", "").replace(" ", "").upper()
    cw1 = d.get("cw1", "").replace(" ", "").upper()
    if not (cw0 or cw1):
        return "none", d

    def dummy(c):
        return (not c) or set(c) <= set("0") or (c[:2] == "10" and set(c[2:]) <= set("0"))

    if dummy(cw0) and dummy(cw1):
        return "bad", d
    return "good", d


def write_diag(note=""):
    """Everything needed to see WHY a feed does not decrypt, in one
    file:  cat /tmp/Online4TechFeeds_diag.txt"""
    out = []
    out.append("Online4Tech Feeds diag  %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    if note:
        out.append("note: %s" % note)
    try:
        out.append("kernel: %s" % " ".join(os.uname()[2:3] + os.uname()[4:5]))
    except Exception:
        pass
    out.append("python: %s" % sys.version.split()[0])
    emus = []
    try:
        emus = running_emus()
    except Exception:
        pass
    for e in emus:
        out.append("emu: pid=%s %s" % (e["pid"], " ".join(e["argv"])))
    if not emus:
        out.append("emu: NONE RUNNING")
    out.append("last key: %s" % (LAST_KEYSTR or "-"))
    want = parse_key_line(LAST_KEYSTR) if LAST_KEYSTR else None
    try:
        for kp in find_key_files(emus):
            line = "-"
            n = 0
            try:
                with open(kp, "rb") as f:
                    for ln in f.read().split(b"\n"):
                        m = _KEY_RE.match(ln)
                        if m and want and (m.group(1).upper(), m.group(2).upper()) == (want[0], want[1]):
                            n += 1
                            if line == "-":
                                line = ln.decode("utf-8", "ignore")[:90]
            except Exception as ex:
                line = "read err %s" % ex
            out.append("keyfile: %s  lines-for-id=%d  first=%s" % (kp, n, line))
    except Exception as ex:
        out.append("keyfiles err: %s" % ex)
    try:
        for d in config_dirs(emus)[:6]:
            cwf = os.path.join(d, "constant.cw")
            if os.path.isfile(cwf):
                with open(cwf, "r") as f:
                    hits = [l.strip() for l in f if l.strip().startswith("2600")]
                out.append("constant.cw: %s  caid2600-lines=%d %s" % (
                    cwf, len(hits), " | ".join(hits[:3])))
    except Exception:
        pass
    d = read_ecm_info()
    out.append("ecm.info: %s" % (d if d else "missing"))
    try:
        with open(DIAG_FILE, "w") as f:
            f.write("\n".join(out) + "\n")
    except Exception:
        pass
    return out


def find_known_service(orb_pos, freq_mhz, pol, feed_id="", strict=False):
    """The feed's service from the receiver's own service list, found
    by satellite / frequency / polarisation. Used when the quick scan
    comes back with nothing although the service is already known (the
    scan only lists what it newly finds). None when not found."""
    try:
        from enigma import eServiceCenter, eServiceReference
        orb = int(orb_pos)
        freq = int(freq_mhz)
        vertical = str(pol).strip().upper().startswith(("V", "R", "1"))
        ns = ((orb & 0xFFFF) << 16) | (freq & 0x7FFF) | (0x8000 if vertical else 0)
        center = eServiceCenter.getInstance()
        types = ("1:7:1:0:0:0:0:0:0:0:(type == 1) || (type == 17) || "
                 "(type == 22) || (type == 25) || (type == 31) || "
                 "(type == 134) || (type == 195)")
        sats = center.list(eServiceReference(
            types + " FROM SATELLITES ORDER BY satellitePosition"))
        if sats is None:
            return None
        found = []
        for _ in range(400):
            sat = sats.getNext()
            if sat is None or not sat.valid():
                break
            if ("satellitePosition == %d" % orb) not in sat.toString():
                continue
            lst = center.list(sat)
            if lst is None:
                continue
            for _i in range(3000):
                s = lst.getNext()
                if s is None or not s.valid():
                    break
                parts = s.toString().split(":")
                if len(parts) > 6 and parts[0] == "1" and parts[1] == "0":
                    try:
                        if int(parts[6], 16) == ns:
                            found.append(s)
                    except Exception:
                        pass
            break
        log_debug("known service lookup: ns=%08X found=%d" % (ns, len(found)))
        if not found:
            return None
        fid = (feed_id or "").strip().lower()
        if len(found) == 1:
            return found[0]
        if fid:
            try:
                from ServiceReference import ServiceReference
                for s in found:
                    if fid in (ServiceReference(s).getServiceName() or "").lower():
                        return s
            except Exception:
                pass
        # strict: several services and none is clearly the feed -> let
        # the caller scan instead of guessing
        return None if strict else found[0]
    except Exception as e:
        log_debug("known service lookup err: %s" % e)
        return None


_check_state = {"timer": None}


def schedule_ecm_check(session, ref=None, delay_ms=2200, tries=5):
    """After a feed was opened: while there is no picture (or the emu
    answers with a dummy CW) zap to it again, like the user would. When
    that does not help and the CW is dummy, say where the diagnosis is.
    Never blocks."""
    try:
        from enigma import eTimer
    except Exception:
        return
    st = _check_state
    try:
        if st["timer"] is not None:
            st["timer"].stop()
    except Exception:
        pass
    left = [tries]
    since = [time.time()]
    if ref is None:
        try:
            ref = session.nav.getCurrentlyPlayingServiceReference()
        except Exception:
            ref = None

    def _tick():
        try:
            cur = session.nav.getCurrentlyPlayingServiceReference()
            if ref is None or cur is None or cur.toString() != ref.toString():
                return                           # user moved on
            state, d = ecm_state()
            log_debug("ecm check: %s %s" % (state, d.get("reader", "") if d else ""))
            picture = _has_picture(session)
            fresh_good = state == "good" and _ecm_is_fresh(since[0])
            if not _needs_zap(picture, state, fresh_good):
                if picture or fresh_good:
                    write_diag("decrypting OK")
                return
            left[0] -= 1
            if left[0] > 0:
                n = tries - left[0]
                gap = RETRY_GAPS_MS[min(n, len(RETRY_GAPS_MS)) - 1]
                log_debug("ecm check: no picture (ecm %s) -> zap again #%d, gap %dms" % (state, n, gap))
                since[0] = time.time()
                _force_retune(session, ref, gap)
                st["timer"].start(delay_ms + gap, True)
                return
            if state != "bad":
                write_diag("no picture after %d tries" % tries)
                return
            write_diag("emu still answers with a dummy CW")
            try:
                from Tools import Notifications
                from Screens.MessageBox import MessageBox
                Notifications.AddPopup(
                    "Online4Tech Feeds\nالإيمو لسه مش بيفك القناة (المفتاح ممكن يكون غلط أو الفيد خلص).\n"
                    "التفاصيل: cat /tmp/Online4TechFeeds_diag.txt",
                    MessageBox.TYPE_INFO, timeout=10, id="o4tfeeds_ecm")
            except Exception as ex:
                log_debug("ecm popup err: %s" % ex)
        except Exception as ex:
            log_debug("ecm check err: %s" % ex)

    t = eTimer()
    try:
        t.timeout.connect(_tick)
    except Exception:
        t.callback.append(_tick)
    st["timer"] = t
    t.start(delay_ms, True)
