# -*- coding: utf-8 -*-
"""Table skin (v1.0.34): one feed per row, the current picture and
signal on the side."""

from enigma import ePoint

ROWS = 6
CHIPS = 6
TABLE_Y, ROW_Y, ROW_H = 250, 340, 102

INK, SOFT, ACCENT = "#ffffff", "#d5e2f2", "#38d5ff"
GOLD, BACK = "#ffd54a", "#0a1424"

# column name: (x, width)
COLUMNS = (("event", 64, 560), ("sat", 640, 190), ("freq", 846, 220),
           ("key", 1082, 210), ("state", 1308, 132))
HEADS = (("event", u"الحدث"), ("sat", u"القمر"), ("freq", u"التردد"),
         ("key", u"الشفرة BISS"), ("state", u"الحالة"))
CELLS = ("event", "sub", "sat", "kind", "freq", "sr", "key1", "key2",
         "state", "time")


def build_skin(plugin_dir, font):
    pics = plugin_dir + "/picon/table/"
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

    def source(src, render, x, y, w, h, extra, convert):
        out.append('<widget source="%s" render="%s" position="%d,%d" '
                   'size="%d,%d" %s zPosition="5">%s</widget>'
                   % (src, render, x, y, w, h, extra, convert))

    # header
    text(40, 26, 760, 66, 52, INK, value="ONLINE4TECH FEEDS")
    text(40, 94, 300, 40, 28, ACCENT, value=u"خليك دايما اونلاين",
         face="Regular")
    text(360, 94, 110, 40, 24, SOFT, name="version_label")
    text(490, 94, 180, 40, 28, SOFT, name="feed_count", face="Regular")
    text(690, 94, 260, 40, 28, GOLD, name="header_text", face="Regular")
    clock = ('font="%s;%d" transparent="1" foregroundColor="%s" '
             'halign="right" valign="center"')
    source("global.CurrentTime", "Label", 1600, 30, 280, 60,
           clock % (font, 48, INK),
           '<convert type="ClockToText">Format:%H:%M</convert>')
    source("global.CurrentTime", "Label", 1600, 92, 280, 40,
           clock % (font, 28, SOFT),
           '<convert type="ClockToText">Format:%d-%m-%Y</convert>')

    # new-feed toast
    text(1000, 40, 560, 64, 1, GOLD, name="newfeed_border", z=40, bg=GOLD)
    text(1003, 43, 554, 58, 1, BACK, name="newfeed_fill", z=41, bg=BACK)
    text(1015, 43, 270, 58, 30, INK, name="newfeed_sat", align="right", z=42)
    text(1305, 43, 240, 58, 30, GOLD, name="newfeed_tag", z=42)

    # satellite chips
    for i in range(CHIPS):
        x = 40 + 204 * i
        pic("chip", x, 164, 190, 56, 2)
        pic("chip_on", x, 164, 190, 56, 3, "chip_on_%d" % (i + 1))
        text(x + 8, 164, 174, 56, 27, INK, name="chip_%d" % (i + 1),
             face="Regular", align="center")
    text(1280, 164, 160, 56, 28, SOFT, name="page_counter", align="right")

    # table
    pic("table", 40, TABLE_Y, 1400, 704, 1)
    for column, x, w in COLUMNS:
        text(x, TABLE_Y + 16, w, 56, 30, ACCENT, value=dict(HEADS)[column],
             face="Regular", align="left" if column == "event" else "center")
    text(64, ROW_Y - 4, 1360, 3, 1, "#3d5a80", bg="#3d5a80", z=2)
    pic("row_sel", 46, ROW_Y, 1388, 100, 2, "row_sel")
    place = dict((c, (x, w)) for c, x, w in COLUMNS)
    for i in range(1, ROWS + 1):
        y = ROW_Y + ROW_H * (i - 1)

        def cell(name, column, top, height, size, color, face=None,
                 align="center"):
            x, w = place[column]
            text(x, y + top, w, height, size, color, face=face, align=align,
                 name="row_%s_%d" % (name, i), z=6)

        cell("event", "event", 6, 50, 34, INK, "Regular", "left")
        cell("sub", "event", 56, 36, 25, SOFT, "Regular", "left")
        cell("sat", "sat", 8, 48, 30, INK)
        cell("kind", "sat", 56, 36, 25, SOFT)
        cell("freq", "freq", 8, 48, 34, INK)
        cell("sr", "freq", 56, 36, 25, SOFT)
        cell("key1", "key", 8, 46, 30, GOLD)
        cell("key2", "key", 52, 40, 30, GOLD)
        cell("state", "state", 8, 48, 26, INK, "Regular")
        cell("time", "state", 56, 36, 23, SOFT, "Regular")

    # side panel: the channel on the tuner now
    pic("side", 1460, TABLE_Y, 420, 704, 1)
    out.append('<widget source="session.VideoPicture" render="Pig" '
               'position="1470,260" size="400,225" zPosition="30" '
               'backgroundColor="transparent" />')
    text(1480, 494, 380, 36, 24, SOFT, value=u"القناة المفتوحة دلوقتي",
         face="Regular", align="center")
    for top, label, kind in ((544, "SNR", "SNR"), (612, "AGC", "AGC")):
        text(1484, top, 90, 36, 28, INK, value=label)
        source("session.FrontendStatus", "Label", 1740, top, 116, 36,
               'font="%s;28" transparent="1" foregroundColor="%s" '
               'halign="right" valign="center"' % (font, INK),
               '<convert type="FrontendInfo">%s</convert>' % kind)
        source("session.FrontendStatus", "Progress", 1484, top + 42, 372, 12,
               'foregroundColor="#34d399" backgroundColor="#2b4262"',
               '<convert type="FrontendInfo">%s</convert>' % kind)
    text(1484, 684, 372, 2, 1, "#3d5a80", bg="#3d5a80", z=2)
    text(1484, 694, 372, 96, 30, INK, name="label_category",
         face="Regular", align="center", wrap=True)
    text(1484, 794, 372, 68, 22, SOFT, name="label_id", face="Regular",
         align="center", wrap=True)
    text(1484, 866, 372, 36, 24, GOLD, name="label_tags", face="Regular",
         align="center")
    text(1484, 904, 372, 34, 22, SOFT, name="label_datetime", align="center")

    # colour keys and hints
    for x, color, label in ((40, "red", u"خروج"),
                            (360, "green", u"بحث الإشارة"),
                            (680, "yellow", u"تحديث"),
                            (1000, "blue", u"مسح المفاتيح")):
        pic("btn_" + color, x, 984, 300, 60, 2)
        text(x + 10, 984, 280, 60, 30, INK, value=label, face="Regular",
             align="center")
    # key names and their actions as separate labels, so that a
    # right-to-left line never reorders them
    for x, w, value in ((1330, 60, "OK"), (1500, 90, "MENU"),
                        (1690, 60, u"◄ ►")):
        text(x, 984, w, 60, 26, ACCENT, value=value, face="Regular",
             align="center")
    for x, w, value in ((1392, 90, u"فتح"), (1592, 90, u"خيارات"),
                        (1752, 130, u"القمر")):
        text(x, 984, w, 60, 26, SOFT, value=value, face="Regular")

    out.append("</screen>")
    return "\n".join(out)


def widget_names():
    """(label names, pixmap names) the screen has to create."""
    labels = ["version_label", "feed_count", "page_counter", "header_text",
              "label_category", "label_id", "label_tags", "label_datetime"]
    labels += ["chip_%d" % i for i in range(1, CHIPS + 1)]
    labels += ["row_%s_%d" % (c, i)
               for c in CELLS for i in range(1, ROWS + 1)]
    pixmaps = ["row_sel"] + ["chip_on_%d" % i for i in range(1, CHIPS + 1)]
    return labels, pixmaps


def draw_chips(screen, ring, current, name_of):
    """ring is [None, satellite, ...]; None is "all". The row of chips
    scrolls so that the current one is always visible."""
    here = ring.index(current) if current in ring else 0
    first = max(0, min(here - CHIPS // 2, len(ring) - CHIPS))
    for slot in range(CHIPS):
        label = screen["chip_%d" % (slot + 1)]
        lit = screen["chip_on_%d" % (slot + 1)]
        index = first + slot
        if index >= len(ring):
            label.setText("")
            lit.hide()
            continue
        token = ring[index]
        label.setText("الكل" if token is None else name_of(token))
        if index == here:
            lit.show()
        else:
            lit.hide()


def key_lines(cw):
    value = cw.replace(" ", "").upper()
    if len(value) != 16:
        return value, ""
    pairs = [value[i:i + 2] for i in range(0, 16, 2)]
    return " ".join(pairs[:4]), " ".join(pairs[4:])


def clear_row(screen, i):
    for c in CELLS:
        screen["row_%s_%d" % (c, i)].setText("")


def move_selection(screen, slot):
    bar = screen["row_sel"]
    if bar.instance is not None:
        bar.instance.move(ePoint(46, ROW_Y + ROW_H * slot))
    bar.show()
