# -*- coding: utf-8 -*-
"""Table skin (v1.0.37): the layout of the Online4Tech mockup - filter
tabs, one feed per row, the open channel and its signal on the side."""

from datetime import timedelta

from enigma import ePoint

ROWS = 5
ROW_Y, ROW_H = 437, 93

INK, SOFT, ACCENT = "#ffffff", "#c3d3ea", "#45d6f5"
GOLD, BACK = "#ffd54a", "#0a1424"

# id, label, x, width
CHIPS = (("all", u"All / الكل", 117, 145),
         ("active", u"Active / نشط الآن", 282, 237),
         ("sports", u"Sports / رياضة", 539, 204),
         ("news", u"News / أخبار", 763, 181),
         ("eutelsat", u"Eutelsat", 964, 145),
         ("astra", u"Astra", 1129, 115),
         ("hotbird", u"Hotbird", 1264, 139))

SPORTS = ("football", "sport", "rugby", "basket", "tennis", "golf", "uefa",
          "fifa", "motor", "cycling", "handball", "volley", "hockey",
          "boxing", "ufc", "mma", "cricket", "athletic", "racing", "ski",
          "league", " vs ", "olympic", "wrestling", "baseball", "snooker")
NEWS = ("news", "reuters", "aptn", "eurovision news", "parliament")

# cell: (x, y in the row, width, height, size, colour, align)
CELL_PLAN = {
    "event": (139, 8, 376, 44, 27, INK, "left"),
    "sub": (139, 52, 376, 34, 21, SOFT, "left"),
    "sat": (520, 10, 244, 42, 22, INK, "center"),
    "orbit": (520, 52, 244, 34, 21, SOFT, "center"),
    "freq": (768, 10, 184, 42, 22, INK, "center"),
    "kind": (768, 52, 184, 34, 21, SOFT, "center"),
    "biss": (956, 10, 288, 42, 23, INK, "center"),
    "key": (956, 52, 288, 34, 21, GOLD, "center"),
    "state": (1248, 10, 150, 42, 25, INK, "center"),
    "time": (1248, 52, 150, 34, 21, SOFT, "center"),
}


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

    def text(x, y, w, h, size, color, name=None, value="", face="Regular",
             align="left", z=6, bg=None):
        tag = 'widget name="%s"' % name if name else 'eLabel text="%s"' % value
        back = ('backgroundColor="%s"' % bg) if bg else 'transparent="1"'
        out.append('<%s position="%d,%d" size="%d,%d" font="%s;%d" %s '
                   'foregroundColor="%s" halign="%s" valign="center" '
                   'noWrap="1" zPosition="%d" />'
                   % (tag, x, y, w, h, face, size, back, color, align, z))

    def source(src, render, x, y, w, h, extra, convert):
        out.append('<widget source="%s" render="%s" position="%d,%d" '
                   'size="%d,%d" %s zPosition="6">%s</widget>'
                   % (src, render, x, y, w, h, extra, convert))

    def live(x, y, w, h, size, color, align, src, convert):
        source(src, "Label", x, y, w, h,
               'font="%s;%d" transparent="1" foregroundColor="%s" '
               'halign="%s" valign="center"' % (font, size, color, align),
               convert)

    pic("bg", 0, 0, 1920, 1080, 0)

    # header
    text(240, 90, 900, 60, 50, INK, value="ONLINE4TECH FEEDS", face=font)
    text(240, 152, 760, 38, 27, SOFT,
         value=u"Online4Tech Feeds - خليك دايما اونلاين")
    text(1010, 152, 220, 38, 24, ACCENT, name="feed_count")
    live(1420, 92, 190, 58, 52, INK, "right", "global.CurrentTime",
         '<convert type="ClockToText">Format:%H:%M</convert>')
    live(1390, 152, 220, 36, 25, SOFT, "right", "global.CurrentTime",
         '<convert type="ClockToText">Format:%d-%m-%Y</convert>')
    text(1660, 100, 140, 40, 24, ACCENT, name="header_text", align="center")
    text(1660, 152, 140, 36, 25, SOFT, name="version_label", align="center")

    # new-feed toast
    text(820, 96, 560, 64, 1, GOLD, name="newfeed_border", z=40, bg=GOLD)
    text(823, 99, 554, 58, 1, BACK, name="newfeed_fill", z=41, bg=BACK)
    text(835, 99, 270, 58, 30, INK, name="newfeed_sat", align="right", z=42)
    text(1125, 99, 240, 58, 30, GOLD, name="newfeed_tag", z=42)

    # filter tabs
    for i, (_, label, x, w) in enumerate(CHIPS):
        pic("chip_%d" % (i + 1), x, 255, w, 60, 2)
        pic("chip_on_%d" % (i + 1), x, 255, w, 60, 3, "chip_on_%d" % (i + 1))
        text(x + 4, 255, w - 8, 60, 27, INK, value=label, align="center")
    text(1437, 255, 365, 60, 27, SOFT, name="page_counter", align="right")

    # table head
    for name, arabic, english in (("event", u"الحدث", "Event"),
                                  ("sat", u"القمر", "Satellite"),
                                  ("freq", u"التردد", "Frequency"),
                                  ("biss", u"الشفرة", "CW - BISS Key"),
                                  ("state", u"الحالة", "Status")):
        x, _, w, _, _, _, align = CELL_PLAN[name]
        text(x, 356, w, 40, 29, INK, value=arabic, align=align)
        text(x, 396, w, 34, 22, SOFT, value=english, align=align)

    pic("row_sel", 118, ROW_Y, 1285, 92, 2, "row_sel")
    for i in range(1, ROWS + 1):
        y = ROW_Y + ROW_H * (i - 1)
        text(139, y + 24, 1240, 46, 29, ACCENT, name="row_head_%d" % i,
             align="right")
        for cell, (x, top, w, h, size, color, align) in CELL_PLAN.items():
            text(x, y + top, w, h, size, color, align=align,
                 name="row_%s_%d" % (cell, i))

    # side panel: the channel on the tuner now
    out.append('<widget source="session.VideoPicture" render="Pig" '
               'position="1462,372" size="315,188" zPosition="30" '
               'backgroundColor="transparent" />')
    text(1508, 576, 110, 36, 22, SOFT, value="SIGNAL:")
    live(1598, 576, 70, 36, 22, INK, "right", "session.FrontendStatus",
         '<convert type="FrontendInfo">SNR</convert>')
    text(1672, 576, 56, 36, 22, SOFT, value="SNR")
    source("session.FrontendStatus", "Progress", 1508, 620, 270, 12,
           'foregroundColor="#34d399" backgroundColor="#3a4c66"',
           '<convert type="FrontendInfo">SNR</convert>')
    text(1508, 636, 60, 22, 18, SOFT, value="AGC")
    live(1562, 636, 70, 22, 18, INK, "left", "session.FrontendStatus",
         '<convert type="FrontendInfo">AGC</convert>')
    text(1508, 670, 270, 40, 23, INK, name="label_id")
    text(1508, 728, 270, 40, 23, INK, name="label_category")
    text(1508, 786, 290, 40, 17, GOLD, name="label_tags")
    text(1508, 849, 290, 40, 18, INK,
         value=u"OK: Apply Key / طبّق الشفرة")
    text(1437, 902, 365, 32, 18, SOFT, name="label_datetime", align="center")

    # colour keys
    for x, w, label in ((117, 220, u"Refresh / تحديث"),
                        (360, 281, u"Auto Biss / جلب الشفرة"),
                        (664, 291, u"Sat Filter / تصفية الأقمار"),
                        (978, 249, u"Settings / الإعدادات")):
        text(x + 44, 956, w - 46, 50, 19, INK, value=label, align="center")
    text(1250, 956, 550, 50, 24, SOFT, value=u"Press OK to Watch | اضغط OK للمشاهدة",
         align="right")

    out.append("</screen>")
    return "\n".join(out)


def widget_names():
    """(label names, pixmap names) the screen has to create."""
    labels = ["version_label", "feed_count", "page_counter", "header_text",
              "label_category", "label_id", "label_tags", "label_datetime"]
    labels += ["row_%s_%d" % (c, i)
               for c in list(CELL_PLAN) + ["head"]
               for i in range(1, ROWS + 1)]
    pixmaps = ["row_sel"] + ["chip_on_%d" % i
                             for i in range(1, len(CHIPS) + 1)]
    return labels, pixmaps


def matches(chip, line, stamp, newest):
    """Does a feed line belong under this tab? stamp and newest are the
    source's times of this feed and of the latest one."""
    if chip == "all":
        return True
    if chip == "active":
        return bool(stamp) and newest - stamp <= timedelta(hours=2)
    fields = [p.strip() for p in line.split("=")] + [""] * 8
    if chip in ("sports", "news"):
        words = " %s %s %s " % (fields[2], fields[4], fields[5])
        words = words.lower()
        return any(w in words for w in (SPORTS if chip == "sports" else NEWS))
    return chip in fields[3].lower()


def chip_ids():
    return [c[0] for c in CHIPS]


def draw_chips(screen, current):
    for i, chip in enumerate(chip_ids()):
        widget = screen["chip_on_%d" % (i + 1)]
        if chip == current:
            widget.show()
        else:
            widget.hide()


def key_line(cw):
    value = cw.replace(" ", "").upper()
    return " ".join(value[i:i + 2] for i in range(0, len(value), 2))


def satellite(label, short):
    """("HotBird 13F/13G", "(13.0°E)")"""
    name = label.split("(")[0].strip() or short
    position = short.split(" ")[0]
    if position[-1:] in ("E", "W"):
        position = u"%s°%s" % (position[:-1], position[-1])
        if not isinstance(position, str):
            position = position.encode("utf-8")  # Python 2
    return name, "(%s)" % position


def clear_row(screen, i):
    for c in list(CELL_PLAN) + ["head"]:
        screen["row_%s_%d" % (c, i)].setText("")


def move_selection(screen, slot):
    bar = screen["row_sel"]
    if bar.instance is not None:
        bar.instance.move(ePoint(118, ROW_Y + ROW_H * slot))
    bar.show()
