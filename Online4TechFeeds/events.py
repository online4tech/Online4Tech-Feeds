# -*- coding: utf-8 -*-
"""Competition and event names of the feeds, read on the receiver from
the feed lines themselves (classify.py), with ESPN's fixtures for the
ones that name no match (fixtures.py)."""

from datetime import datetime, timedelta
from email.utils import parsedate

try:
    from . import classify, fixtures
except (ImportError, ValueError):
    import classify
    import fixtures

NONE = "غير مصنف"
MAX_LOOKUPS_PER_REFRESH = 8


def _native(value):
    if not isinstance(value, str):
        value = value.encode("utf-8")  # Python 2
    return value


def _text(value):
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    return value


def _stamp(parts):
    try:
        return datetime.strptime(parts[8][:16], "%Y-%m-%d %H:%M")
    except ValueError:
        return None


def build(lines, get=None):
    """{key: {"comp", "event", "off"}}. get is requests.get; without it
    nothing is looked up online."""
    data = {}
    budget = [MAX_LOOKUPS_PER_REFRESH]
    for line in lines:
        line = line.strip()
        try:
            text = _text(line)
            parts = classify.fields(text)
            if len(parts[0].split()) < 4:
                continue
            item = classify.classify(text)
            stamp = _stamp(parts)
            if get is not None and stamp and not item["event"]:
                item["event"] = fixtures.find(
                    get, item["comp"], (parts[5], parts[2]), stamp, budget)
            data[key(line)] = {"comp": _native(item["comp"]),
                               "event": _native(item["event"]),
                               "off": item["off"]}
        except Exception:
            continue  # one odd line must not lose the rest
    return data


def key(line):
    """The feed: tuning, service name and event text."""
    parts = [p.strip() for p in line.split("=", 9)] + [""] * 10
    return "|".join(parts[0].split()[1:4] + [parts[5], parts[6]])


def lookup(data, line):
    return data.get(key(line)) or {"comp": "", "event": "", "off": False}


def feed_name(line):
    """The name the feed came with."""
    parts = [p.strip() for p in line.split("=", 9)] + [""] * 10
    service = parts[5]
    if len(service) < 3 or "4:2" in service or "4.2" in service:
        return parts[2] or service
    return service


def title(info, line):
    return info["event"] or feed_name(line)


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
