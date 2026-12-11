# -*- coding: utf-8 -*-
"""Tuner skin (v1.0.28): big frequency, key boxes and a frequency dial."""

import re

from enigma import ePoint, eSize

KEY_BOXES = 8
MARKS = 8
DOTS = 60
AXIS_LEFT, AXIS_RIGHT = 180, 1740
MARK_ROWS = (705, 785)
AXIS_BOTTOM = 914
BANDS = ((3400, 4800), (10700, 12750))

INK, MUTED, ACCENT = "#ffffff", "#b8c7da", "#ff8a3d"
BACK, TICK = "#0b1220", "#4b6180"


def build_skin(plugin_dir, font):
    pics = plugin_dir + "/picon/tuner/"
    out = ['<screen name="Online4TechFeedsList" position="0,0" '
           'size="1920,1080" title="Online4Tech Feeds" flags="wfNoBorder" '
           'backgroundColor="%s">' % BACK]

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

    # header
    text(80, 32, 520, 52, 32, INK, value="ONLINE4TECH · TUNER")
    text(610, 32, 120, 52, 20, MUTED, name="version_label")
    text(80, 88, 170, 36, 24, MUTED, name="feed_count", face="Regular")
    text(260, 88, 110, 36, 22, MUTED, name="page_counter")
    text(380, 88, 340, 36, 24, ACCENT, name="sat_filter", face="Regular")
    text(730, 88, 360, 36, 22, ACCENT, name="header_text", face="Regular")
    out.append('<widget source="global.CurrentTime" render="Label" '
               'position="1660,32" size="180,52" font="%s;36" transparent="1" '
               'foregroundColor="%s" halign="right" valign="center" '
               'zPosition="5"><convert type="ClockToText">Format:%%H:%%M'
               '</convert></widget>' % (font, INK))

    # new-feed toast
    text(1000, 28, 560, 64, 1, ACCENT, name="newfeed_border", z=40, bg=ACCENT)
    text(1003, 31, 554, 58, 1, BACK, name="newfeed_fill", z=41,
         bg=BACK)
    text(1015, 31, 270, 58, 26, INK, name="newfeed_sat", align="right", z=42)
    text(1305, 31, 240, 58, 26, ACCENT, name="newfeed_tag", z=42)

    # selected feed
    text(80, 132, 1010, 40, 28, MUTED, name="label_satellite", face="Regular")
    text(80, 168, 640, 216, 160, INK, name="label_frequency")
    text(730, 286, 370, 72, 52, ACCENT, name="label_pol")
    text(80, 384, 1030, 118, 32, INK, name="label_category", face="Regular",
         wrap=True)
    text(80, 502, 1010, 32, 23, MUTED, name="label_id", face="Regular")
    text(80, 534, 1010, 31, 22, ACCENT, name="label_tags", face="Regular")
    for i in range(KEY_BOXES):
        x = 80 + 106 * i
        pic("key_box", x, 568, 96, 96, 3)
        text(x, 568, 96, 96, 44, "#ffd54a", name="key_%d" % (i + 1),
             align="center")

    out.append('<widget source="session.VideoPicture" render="Pig" '
               'position="1120,140" size="720,405" zPosition="30" '
               'backgroundColor="transparent" />')
    text(1120, 552, 720, 32, 20, MUTED, name="label_datetime", align="right")

    # frequency dial
    pic("dial", 80, 680, 1760, 300, 1)
    for i in range(1, DOTS + 1):
        text(AXIS_LEFT, 880, 4, 34, 1, INK, name="dot_%d" % i, z=3, bg=INK)
    for i in range(1, MARKS + 1):
        text(AXIS_LEFT, 741, 2, 129, 1, TICK, name="mark_stem_%d" % i,
             z=2, bg=TICK)
        pic("mark_off", 95, MARK_ROWS[0], 170, 36, 4, "mark_off_%d" % i)
        text(99, MARK_ROWS[0], 162, 36, 19,
             BACK if i == MARKS else INK, name="mark_name_%d" % i,
             face="Regular", align="center", z=6)
    pic("mark_on", 95, MARK_ROWS[0], 170, 36, 5, "mark_on")
    text(AXIS_LEFT, 741, 6, 173, 1, ACCENT, name="sel_stem", z=3, bg=ACCENT)
    for i in range(5):
        x = AXIS_LEFT + (AXIS_RIGHT - AXIS_LEFT) * i // 4
        text(x - 60, 930, 120, 34, 23, MUTED, name="scale_%d" % (i + 1),
             align="center")

    # key hints (laid out right to left)
    pic("arrows_h", 1808, 1010, 32, 32, 3)
    text(1620, 1008, 180, 36, 24, MUTED, value="الفيد على التردد",
         face="Regular", align="right")
    pic("arrows_v", 1560, 1010, 32, 32, 3)
    text(1460, 1008, 92, 36, 24, MUTED, value="القمر", face="Regular",
         align="right")
    text(1360, 1008, 50, 36, 20, INK, value="OK")
    text(1240, 1008, 110, 36, 24, MUTED, value="فتح الفيد", face="Regular",
         align="right")
    text(1120, 1008, 80, 36, 20, INK, value="MENU")
    text(1000, 1008, 112, 36, 24, MUTED, value="الخيارات", face="Regular",
         align="right")
    for dot, x, w, label in (("dot_blue", 80, 160, "مسح المفاتيح"),
                             ("dot_yellow", 286, 90, "تحديث"),
                             ("dot_green", 422, 150, "بحث الإشارة"),
                             ("dot_red", 618, 80, "خروج")):
        pic(dot, x, 1018, 16, 16, 3)
        text(x + 24, 1008, w, 36, 24, INK, value=label, face="Regular")

    out.append("</screen>")
    return "\n".join(out)


def widget_names():
    """(label names, pixmap names) the screen has to create."""
    labels = ["version_label", "feed_count", "page_counter", "sat_filter",
              "header_text", "label_satellite", "label_frequency",
              "label_pol", "label_category", "label_id", "label_tags",
              "label_datetime", "label_cw", "sel_stem"]
    labels += ["key_%d" % i for i in range(1, KEY_BOXES + 1)]
    labels += ["dot_%d" % i for i in range(1, DOTS + 1)]
    labels += ["mark_stem_%d" % i for i in range(1, MARKS + 1)]
    labels += ["mark_name_%d" % i for i in range(1, MARKS + 1)]
    labels += ["scale_%d" % i for i in range(1, 6)]
    pixmaps = ["mark_on"] + ["mark_off_%d" % i for i in range(1, MARKS + 1)]
    return labels, pixmaps


def readable(title):
    """Source titles glue list items together: SkiingBobsleigh."""
    return re.sub(r"(?<=[a-z]{3})(?=[A-Z][a-z]{2})", " / ", title)


def frequency(feed):
    try:
        return int(float(feed["freq"]))
    except (TypeError, ValueError, KeyError):
        return 0


def show_keys(screen, cw):
    """One byte of the control word per box."""
    value = cw.replace(" ", "")
    valid = re.match(r"^[0-9A-Fa-f]{16}$", value) is not None
    for i in range(KEY_BOXES):
        screen["key_%d" % (i + 1)].setText(
            value[i * 2:i * 2 + 2] if valid else "")


def _move(widget, x, y):
    if widget.instance is not None:
        widget.instance.move(ePoint(x, y))


def _drop(stem, x, top, width):
    """Stretch a stem from the bottom of its label down to the axis."""
    _move(stem, x, top)
    if stem.instance is not None:
        stem.instance.resize(eSize(width, AXIS_BOTTOM - top))


def band_for(freq):
    low, high = BANDS[0] if freq < BANDS[0][1] else BANDS[1]
    return low, high


def place_marks(positions, current):
    """Rows for the name labels, nearest to the selection first, so that
    two labels in one row never overlap: {index: row}."""
    placed = {}
    order = sorted(positions, key=lambda i: (abs(i - current), i))
    for index in order:
        for row in (0, 1):
            if all(r != row or abs(positions[index] - positions[other]) >= 176
                   for other, r in placed.items()):
                placed[index] = row
                break
        if len(placed) == MARKS:
            break
    return placed


def draw_dial(screen, feeds, current):
    selected = feeds[current] if 0 <= current < len(feeds) else None
    low, high = band_for(frequency(selected) if selected else BANDS[1][0])
    for i in range(5):
        screen["scale_%d" % (i + 1)].setText(
            "%d" % round(low + (high - low) * i / 4.0))

    positions = {}
    for index, feed in enumerate(feeds):
        freq = frequency(feed) if feed else 0
        if low <= freq <= high:
            positions[index] = AXIS_LEFT + int(
                (AXIS_RIGHT - AXIS_LEFT) * (freq - low) / float(high - low))

    spots = sorted(set(positions.values()))[:DOTS]
    for i in range(1, DOTS + 1):
        dot = screen["dot_%d" % i]
        if i <= len(spots):
            _move(dot, spots[i - 1] - 2, 880)
            dot.show()
        else:
            dot.hide()

    rows = place_marks(positions, current)
    others = [i for i in sorted(rows) if i != current]
    for slot in range(1, MARKS + 1):
        stem = screen["mark_stem_%d" % slot]
        pill = screen["mark_off_%d" % slot]
        name = screen["mark_name_%d" % slot]
        if slot > len(others):
            stem.hide()
            pill.hide()
            name.setText("")
            continue
        index = others[slot - 1]
        x, y = positions[index], MARK_ROWS[rows[index]]
        _drop(stem, x - 1, y + 36, 2)
        _move(pill, x - 85, y)
        _move(name, x - 81, y)
        stem.show()
        pill.show()
        name.setText(_short(feeds[index]))

    # the selected feed uses the last label slot's position for its name
    if current in positions:
        x, y = positions[current], MARK_ROWS[rows[current]]
        _move(screen["mark_on"], x - 85, y)
        _drop(screen["sel_stem"], x - 3, y + 36, 6)
        _move(screen["mark_name_%d" % MARKS], x - 81, y)
        screen["mark_name_%d" % MARKS].setText(_short(selected))
        screen["mark_on"].show()
        screen["sel_stem"].show()
    else:
        screen["mark_on"].hide()
        screen["sel_stem"].hide()


def _short(feed):
    name = feed.get("feed_id") or feed.get("name") or ""
    try:
        name = name.decode("utf-8")  # Python 2
        return (name if len(name) <= 12 else name[:11] + u"…").encode("utf-8")
    except AttributeError:
        return name if len(name) <= 12 else name[:11] + u"…"
