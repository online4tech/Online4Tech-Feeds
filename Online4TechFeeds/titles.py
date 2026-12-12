# -*- coding: utf-8 -*-
"""Arabic and English event names, written by a Cloudflare Worker (see
worker/ai-titles.js). Only the text shown on screen changes; frequency
and key always come from the feed line."""

import io
import json
import os
import threading

# Address of the deployed worker. Empty = feature off, names are shown
# exactly as the source wrote them.
AI_TITLES_URL = ""
BATCH = 20
KEEP = 500

_cache = {}
_path = None
_busy = False
_fresh = False
_failed = set()


def _text(value):
    try:
        return value.decode("utf-8", "replace")  # Python 2
    except AttributeError:
        return value


def _native(value):
    if not isinstance(value, str):
        value = value.encode("utf-8")  # Python 2
    return value


def load(folder):
    global _path
    _path = os.path.join(folder, "o4t_titles.json")
    try:
        with io.open(_path, encoding="utf-8") as f:
            _cache.update(json.load(f))
    except (IOError, OSError, ValueError):
        pass


def get(name):
    """(arabic, english) for a source name, or None."""
    item = _cache.get(_text(name))
    if not item:
        return None
    return _native(item.get("ar", "")), _native(item.get("en", ""))


def take_update():
    global _fresh
    fresh, _fresh = _fresh, False
    return fresh


def request(names, post):
    """Ask for the names not seen yet, in the background. post is
    requests.post."""
    global _busy
    if not AI_TITLES_URL or _busy:
        return
    wanted = []
    for name in names:
        name = _text(name)
        if name and name not in _cache and name not in _failed \
                and name not in wanted:
            wanted.append(name)
    if not wanted:
        return
    _busy = True
    thread = threading.Thread(target=_work, args=(wanted[:BATCH], post))
    thread.daemon = True
    thread.start()


def _work(wanted, post):
    global _busy, _fresh
    try:
        reply = post(AI_TITLES_URL, data=json.dumps({"titles": wanted}),
                     headers={"Content-Type": "application/json"},
                     timeout=20, verify=False)
        items = reply.json()["items"]
        for name in wanted:
            item = items.get(name)
            if item and item.get("ar"):
                _cache[name] = {"ar": item["ar"][:80],
                                "en": item.get("en", "")[:80]}
                _fresh = True
            else:
                _failed.add(name)
        if _fresh:
            _save()
    except Exception:
        # no retry until the plugin restarts
        _failed.update(wanted)
    finally:
        _busy = False


def _save():
    if not _path:
        return
    for name in list(_cache)[:-KEEP]:
        _cache.pop(name, None)
    try:
        data = json.dumps(_cache, ensure_ascii=False)
        with io.open(_path, "w", encoding="utf-8") as f:
            f.write(_text(data))
    except (IOError, OSError):
        pass
