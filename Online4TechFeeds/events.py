# -*- coding: utf-8 -*-
"""Competition and event names, prepared by tools/classify.py on GitHub
(branch feeds-data). The receiver only looks them up; frequency and key
always come from the feed line itself."""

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


def pages(names, rows):
    """names[i] is the competition of feed i. -> pages of slots, each
    ("head", name) or ("feed", i). A page starts with its heading, and a
    heading is never the last slot."""
    out, page, shown = [], [], None
    for index, name in enumerate(names):
        need = 1 if page and name == shown else 2
        if len(page) + need > rows:
            out.append(page)
            page = []
        if not page or name != shown:
            page.append(("head", name or NONE))
            shown = name
        page.append(("feed", index))
    if page:
        out.append(page)
    return out
