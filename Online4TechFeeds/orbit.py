# -*- coding: utf-8 -*-
"""Orbit interface (v1.0.26): skin, satellite helpers and snapshot loader."""

import hashlib
import os
import threading

import requests

CARDS = 5
SAT_SLOTS = 7          # slot 1 = all satellites, 2..7 = satellites
CARD_X, CARD_STEP, CARD_Y = 64, 363, 624
NODE_STEP = 256
SHOT_SIZE = (331, 136)
SHOT_DIR = "/tmp/o4tfeeds_shots"
SHOT_MAX_BYTES = 600 * 1024
SHOT_KEEP = 80


def node_x(slot):
    """Left edge of the 200 px column of satellite slot 1..7."""
    return 92 + NODE_STEP * (slot - 1)


def build_skin(plugin_dir, font):
    pics = plugin_dir + "/picon/orbit/"
    out = ['<screen name="Online4TechFeedsList" position="0,0" '
           'size="1920,1080" title="Online4Tech Feeds" flags="wfNoBorder" '
           'backgroundColor="#ff000000">']

    def pic(png, x, y, w, h, z, name=None):
        tag = 'widget name="%s"' % name if name else "ePixmap"
        out.append('<%s position="%d,%d" size="%d,%d" pixmap="%s%s.png" '
                   'alphatest="blend" zPosition="%d" />'
                   % (tag, x, y, w, h, pics, png, z))

    def text(x, y, w, h, size, color, name=None, value="", face=None,
             align="left", z=5, bg=None, wrap=False):
        tag = 'widget name="%s"' % name if name else 'eLabel text="%s"' % value
        back = ('backgroundColor="%s"' % bg) if bg else 'transparent="1"'
        out.append('<%s position="%d,%d" size="%d,%d" font="%s;%d" %s '
                   'foregroundColor="%s" halign="%s" valign="center" '
                   '%szPosition="%d" />'
                   % (tag, x, y, w, h, face or font, size, back, color,
                      align, "" if wrap else 'noWrap="1" ', z))

    # top bar over the live picture
    pic("pill_brand", 64, 40, 520, 64, 1)
    text(94, 40, 230, 64, 30, "#ffffff", value="ONLINE4TECH")
    text(330, 40, 110, 64, 30, "#ff7a45", value="FEEDS")
    text(446, 40, 120, 64, 20, "#9fbccd", name="version_label",
         align="right")
    pic("pill_status", 64, 116, 640, 44, 1)
    text(86, 116, 150, 44, 20, "#c7d9e4", name="feed_count", face="Regular")
    text(240, 116, 90, 44, 20, "#9fbccd", name="page_counter")
    text(336, 116, 346, 44, 21, "#ffd166", name="header_text",
         face="Regular", align="right")
    pic("pill_clock", 1676, 40, 180, 64, 1)
    out.append('<widget source="global.CurrentTime" render="Label" '
               'position="1676,40" size="180,64" font="%s;36" transparent="1" '
               'foregroundColor="#ffffff" halign="center" valign="center" '
               'zPosition="5"><convert type="ClockToText">Format:%%H:%%M'
               '</convert></widget>' % font)

    # new-feed toast
    text(680, 40, 560, 64, 1, "#ff7a45", name="newfeed_border", z=40,
         bg="#ff7a45")
    text(683, 43, 554, 58, 1, "#07121a", name="newfeed_fill", z=41,
         bg="#07121a")
    text(695, 43, 270, 58, 26, "#ffffff", name="newfeed_sat",
         align="right", z=42)
    text(985, 43, 240, 58, 26, "#ff7a45", name="newfeed_tag", z=42)

    # selected feed
    pic("info_panel", 64, 356, 980, 224, 1)
    text(96, 372, 660, 32, 22, "#ff7a45", name="label_satellite",
         face="Regular")
    text(760, 372, 252, 32, 19, "#9fbccd", name="label_datetime",
         align="right")
    # two lines when the feed has no second line (see _show_orbit_title)
    text(96, 404, 916, 100, 36, "#ffffff", name="label_category",
         face="Regular", wrap=True)
    text(96, 466, 916, 34, 23, "#9fbccd", name="label_id", face="Regular")
    text(96, 512, 300, 46, 30, "#c7d9e4", name="label_frequency")
    text(400, 512, 612, 46, 28, "#ffd166", name="label_cw", align="right")

    # bottom deck
    text(0, 600, 1920, 480, 1, "#07121a", value="", z=0, bg="#07121a")
    for i in range(1, CARDS + 1):
        x = CARD_X + CARD_STEP * (i - 1)
        pic("card", x, CARD_Y, 339, 264, 2, "card_bg_%d" % i)
        # shown under the snapshot: seen when a feed has none
        pic("noshot", x + 4, CARD_Y + 4, SHOT_SIZE[0], SHOT_SIZE[1], 3,
            "card_ph_%d" % i)
        out.append('<widget name="card_shot_%d" position="%d,%d" '
                   'size="%d,%d" alphatest="blend" zPosition="4" />'
                   % (i, x + 4, CARD_Y + 4, SHOT_SIZE[0], SHOT_SIZE[1]))
        text(x + 12, CARD_Y + 106, 150, 28, 18, "#e6f0f6",
             name="card_sat_%d" % i, align="center", z=6, bg="#07121a")
        text(x + 16, CARD_Y + 146, 307, 40, 24, "#ffffff",
             name="card_name_%d" % i, face="Regular")
        text(x + 16, CARD_Y + 188, 307, 32, 21, "#9fbccd",
             name="card_freq_%d" % i)
        text(x + 16, CARD_Y + 224, 260, 28, 18, "#6cb6ff",
             name="card_tag_%d" % i)
        out.append('<widget name="card_chk_%d" position="%d,%d" '
                   'size="28,28" pixmap="%s/picon/icon_checked.png" '
                   'alphatest="blend" zPosition="6" />'
                   % (i, x + 295, CARD_Y + 224, plugin_dir))
    pic("card_sel", CARD_X, CARD_Y, 339, 264, 8, "sel_frame")

    # satellite orbit
    text(64, 933, 1792, 3, 1, "#2c4a5e", value="", z=1, bg="#2c4a5e")
    for i in range(1, SAT_SLOTS + 1):
        x = node_x(i)
        pic("node_off", x + 71, 905, 58, 58, 3, "node_off_%d" % i)
        pic("node_on", x + 71, 905, 58, 58, 4, "node_on_%d" % i)
        text(x + 71, 905, 58, 58, 20, "#ffffff", name="node_count_%d" % i,
             align="center")
        text(x, 968, 200, 32, 21, "#9fbccd", name="node_pos_%d" % i,
             face="Regular", align="center")

    text(268, 905, 60, 44, 26, "#9fbccd", name="more_west",
         align="center")
    text(1840, 905, 60, 44, 26, "#9fbccd", name="more_east",
         align="center")

    # key hints (laid out right to left)
    pic("arrows_v", 1824, 1030, 32, 32, 3)
    text(1710, 1028, 106, 36, 21, "#9fbccd", value="القمر", face="Regular",
         align="right")
    pic("arrows_h", 1650, 1030, 32, 32, 3)
    text(1550, 1028, 92, 36, 21, "#9fbccd", value="الفيد", face="Regular",
         align="right")
    text(1440, 1028, 50, 36, 20, "#ffffff", value="OK")
    text(1300, 1028, 130, 36, 21, "#9fbccd", value="فتح الفيد",
         face="Regular", align="right")
    text(1176, 1028, 80, 36, 20, "#ffffff", value="MENU")
    text(1050, 1028, 118, 36, 21, "#9fbccd", value="الخيارات",
         face="Regular", align="right")
    for dot, x, w, label in (("dot_blue", 64, 160, "مسح المفاتيح"),
                             ("dot_yellow", 270, 90, "تحديث"),
                             ("dot_green", 406, 150, "بحث الإشارة"),
                             ("dot_red", 602, 80, "خروج")):
        pic(dot, x, 1038, 16, 16, 3)
        text(x + 24, 1028, w, 36, 21, "#c7d9e4", value=label,
             face="Regular")

    out.append("</screen>")
    return "\n".join(out)


def sat_window(positions, selected):
    """Up to SAT_SLOTS-1 positions, scrolled so `selected` is visible."""
    size = SAT_SLOTS - 1
    if selected not in positions or len(positions) <= size:
        return positions[:size]
    start = max(0, min(positions.index(selected) - size // 2,
                       len(positions) - size))
    return positions[start:start + size]


def longitude_key(token):
    """West to east order for tokens such as "130" (13.0E) or "3550" (5W)."""
    try:
        value = int(token)
    except (TypeError, ValueError):
        return 99999
    return value - 3600 if value > 1800 else value


class SnapshotLoader(object):
    """Downloads feed snapshots one at a time in a background thread."""

    def __init__(self, directory=SHOT_DIR):
        self.directory = directory
        self._queue = []
        self._failed = set()
        self._lock = threading.Lock()
        self._busy = False
        self._updated = False

    def path_for(self, url):
        digest = hashlib.md5(url.encode("utf-8")).hexdigest()
        return os.path.join(self.directory, digest + ".jpg")

    def request(self, url):
        """Local file if already downloaded, else None (and queue it)."""
        if not url or not url.startswith(("http://", "https://")):
            return None
        path = self.path_for(url)
        if os.path.isfile(path):
            return path
        with self._lock:
            if url in self._failed or url in self._queue:
                return None
            self._queue.append(url)
            if self._busy:
                return None
            self._busy = True
        worker = threading.Thread(target=self._work)
        worker.daemon = True
        worker.start()
        return None

    def take_update(self):
        updated, self._updated = self._updated, False
        return updated

    def _work(self):
        while True:
            with self._lock:
                if not self._queue:
                    self._busy = False
                    return
                url = self._queue[0]
            ok = False
            try:
                ok = self._download(url)
            except Exception:
                ok = False
            with self._lock:
                self._queue.pop(0)
                if ok:
                    self._updated = True
                else:
                    self._failed.add(url)

    def _download(self, url):
        response = requests.get(url, timeout=8, verify=False)
        data = response.content
        if response.status_code != 200 or not data:
            return False
        if len(data) > SHOT_MAX_BYTES or not data.startswith(b"\xff\xd8"):
            return False
        if not os.path.isdir(self.directory):
            os.makedirs(self.directory)
        path = self.path_for(url)
        with open(path + ".part", "wb") as handle:
            handle.write(data)
        os.rename(path + ".part", path)
        self._trim()
        return True

    def _trim(self):
        files = [os.path.join(self.directory, name)
                 for name in os.listdir(self.directory)]
        files.sort(key=os.path.getmtime)
        for old in files[:-SHOT_KEEP]:
            os.remove(old)
