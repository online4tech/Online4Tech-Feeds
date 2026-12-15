# -*- coding: utf-8 -*-
"""Feeds that name no match: look the fixture up in ESPN's public
scoreboard. A match is taken only when exactly one fits; otherwise the
feed keeps its own name."""

import time
from datetime import datetime, timedelta

BASE = "https://site.api.espn.com/apis/site/v2/sports/"
# Egypt's winter time: the clock the source stamps its feeds with
OFFSET = timedelta(hours=2)
# competition badge (from classify.py) -> ESPN scoreboard
LEAGUES = {
    u"الدوري الإنجليزي الممتاز": "soccer/eng.1",
    u"دوري البطولة الإنجليزية": "soccer/eng.2",
    u"الدوري الإسباني": "soccer/esp.1",
    u"الدوري الإيطالي": "soccer/ita.1",
    u"الدوري الألماني": "soccer/ger.1",
    u"الدوري الفرنسي": "soccer/fra.1",
    u"الدوري الهولندي": "soccer/ned.1",
    u"الدوري التركي الدرجة الأولى": "soccer/tur.2",
    u"الدوري البلجيكي": "soccer/bel.1",
    u"الدوري اليوناني": "soccer/gre.1",
    u"دوري أبطال أوروبا": "soccer/uefa.champions",
    u"دوري NFL الأمريكي": "football/nfl",
}
ALL_SOCCER = "soccer/all"
UFC = "mma/ufc"
CACHE_SECONDS = 1800
MAX_DOWNLOADS = 8
_cache = {}


def _scoreboard(get, path, day, budget):
    """[{"start": local datetime, "name", "teams": [[names]]}]"""
    url = "%s%s/scoreboard?dates=%s" % (BASE, path, day.strftime("%Y%m%d"))
    hit = _cache.get(url)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    if budget[0] <= 0:
        return []
    budget[0] -= 1
    events = []
    try:
        reply = get(url, timeout=6, verify=False)
        if reply.status_code == 200:
            for item in reply.json().get("events", []):
                start = datetime.strptime(item["date"][:16], "%Y-%m-%dT%H:%M")
                teams = []
                for comp in item.get("competitions", [])[:1]:
                    for side in comp.get("competitors", []):
                        team = side.get("team")
                        if team:
                            teams.append((side.get("homeAway"), team))
                teams.sort(key=lambda pair: pair[0] != "home")
                events.append({"start": start + OFFSET,
                               "name": item.get("name", u""),
                               "teams": [pair[1] for pair in teams]})
    except Exception:
        budget[0] = 0  # offline or changed: stop, feeds keep their names
    _cache[url] = (time.time(), events)
    return events


def _names(team):
    found = set()
    for field in ("displayName", "shortDisplayName", "name"):
        if team.get(field):
            found.add(team[field].strip().lower())
    short = team.get("abbreviation") or u""
    if len(short) >= 3:
        found.add(short.lower())
    return found


def _title(event):
    if len(event["teams"]) == 2:
        sides = [t.get("displayName", u"") for t in event["teams"]]
        if all(sides):
            return u"%s × %s" % tuple(sides)
    return event["name"]


def _only(events):
    titles = set(_title(e) for e in events)
    return titles.pop() if len(titles) == 1 else u""


def find(get, comp, hints, stamp, budget):
    """The event of one feed, or u"". hints are the feed's service and
    category texts, stamp the local time the source published it."""
    day = (stamp - OFFSET).date()
    words = u" ".join(hints).lower()
    # a channel that jumps between games has no single match
    if u"redzone" in words:
        return u""

    def near(path, before, after):
        return [e for e in _scoreboard(get, path, day, budget)
                if stamp - before <= e["start"] <= stamp + after]

    hour = timedelta(hours=1)
    if u"ufc" in words:
        return _only(_scoreboard(get, UFC, day, budget))
    wanted = set(h.strip().lower() for h in hints if len(h.strip()) >= 3)
    path = LEAGUES.get(comp)
    if path is None and comp.startswith(u"كرة قدم"):
        path = ALL_SOCCER
    if path:
        # a team the feed names
        named = [e for e in near(path, 3 * hour, 3 * hour)
                 if any(wanted & _names(t) for t in e["teams"])]
        if named:
            return _only(named)
    if comp in LEAGUES:
        # or the league's one game around the time of the feed
        return _only(near(path, hour * 3 / 4, hour * 3 / 2))
    return u""
