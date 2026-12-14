# -*- coding: utf-8 -*-
"""Competition and event names, prepared by tools/classify.py on GitHub
(branch feeds-data). The receiver only looks them up; frequency and key
always come from the feed line itself."""

from datetime import datetime, timedelta
from email.utils import parsedate

URL = ("https://raw.githubusercontent.com/online4tech/Online4Tech-Feeds/"
       "feeds-data/events.json")
NONE = "غير مصنف"
# the title when the source wrote no event: never the feed's own name
UNKNOWN = "الحدث غير محدد"


def _native(value):
    if not isinstance(value, str):
        value = value.encode("utf-8")  # Python 2
    return value


def fetch(get):
    """{key: {"comp", "event", "off"}}; None when it cannot be had.
    get is requests.get."""
    try:
        reply = get(URL, timeout=8, verify=False)
        if reply.status_code != 200:
            return None
        data = reply.json()
        return dict((_native(k), {"comp": _native(v.get("comp", "")),
                                  "event": _native(v.get("event", "")),
                                  "off": bool(v.get("off"))})
                    for k, v in data.items())
    except Exception:
        return None


def key(line):
    """Must match key() in tools/classify.py."""
    parts = [p.strip() for p in line.split("=", 9)] + [""] * 10
    return "|".join(parts[0].split()[1:4] + [parts[5], parts[6]])


def lookup(data, line):
    return data.get(key(line)) or {"comp": "", "event": "", "off": False}


def title(info):
    return info["event"] or UNKNOWN


def heading(info):
    return info["comp"] or NONE


def grouped(data, lines):
    """The lines put competition by competition, in the order each one
    first appears; unclassified feeds go last."""
    groups, order = {}, []
    for line in lines:
        name = lookup(data, line)["comp"]
        if name not in groups:
            groups[name] = []
            order.append(name)
        groups[name].append(line)
    order.sort(key=lambda name: not name)  # stable: only "" moves
    return [line for name in order for line in groups[name]]


# ---- expiry -------------------------------------------------------

MATCH_HOURS = 6
# the source stamps its feeds in Egypt's winter time, UTC+2
SOURCE_UTC_OFFSET = 2
MATCH_WORDS = ("دوري", "كرة", "هوكي", "الرجبي", "تحت 17", "القارات")


def is_match(info, line):
    """A game with two sides, which is over a few hours after it starts."""
    parts = [p.strip() for p in line.split("=", 9)] + [""] * 10
    names = " %s %s " % (parts[5], parts[6])
    return ("×" in info["event"]
            or any(w in info["comp"] for w in MATCH_WORDS)
            or "🆚" in names or " vs " in names.lower()
            or " v " in names.lower())


def server_time(header):
    """The HTTP Date header as the source's local time, so that the
    receiver's own clock does not matter. None when unusable."""
    parsed = parsedate(header or "")
    if not parsed:
        return None
    return datetime(*parsed[:6]) + timedelta(hours=SOURCE_UTC_OFFSET)
