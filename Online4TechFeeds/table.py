# -*- coding: utf-8 -*-
"""Table skin (v1.0.40): competition badge over the event in every row,
the selected satellite and the open channel on the side."""

from enigma import ePoint, eSize

ROWS = 5
ROW_Y, ROW_H = 392, 117

INK, SOFT, ACCENT = "#ffffff", "#b4c5de", "#4aa8e0"
GOLD, BACK = "#ffd54a", "#111b2b"

# id, label, x, width
CHIPS = (("all", u"All / الكل", 50, 104),
         ("football", u"Football / كرة قدم", 164, 188),
         ("sports", u"Sports / رياضات أخرى", 362, 206),
         ("news", u"News / أخبار", 578, 132),
         ("70", u"Eutelsat 7°E", 720, 136),
         ("100", u"Eutelsat 10°E", 866, 147),
         ("216", u"Eutelsat 21°E", 1023, 149),
         ("badr", u"Badr &amp; Astra", 1182, 140))

FOOTBALL = ("football", "uefa", "fifa", "liga", "bundesliga", "serie a",
            "premier league", "eredivisie", "1. lig", "ekstraklasa", u"كرة قدم",
            u"⚽")
SPORTS = ("sport", "rugby", "basket", "tennis", "golf", "motor", "cycling",
          "handball", "volley", "hockey", "boxing", "ufc", "mma", "cricket",
          "athletic", "racing", "ski", "olympic", "wrestling", "baseball",
          "snooker", "equestrian", "badminton", "nhl", "nfl", "t20", "darts",
          "isu ", "fis ", u"كرة سلة", u"كرة طائرة", u"كرة يد", u"رجبي",
          u"رياض", u"فنون", u"فروسية", u"دراجات", u"كريكيت")
NEWS = ("news", "reuters", "aptn", "parliament")

# badge colour of a competition: first matching word wins
BADGES = ((u"أوروبا", 0x2563a8), (u"الإنجليز", 0xc02636),
          (u"الإيطالي", 0x2878b8), (u"أفريقيا", 0xc87f1e),
          (u"آسيا", 0x6b46b8), (u"العالم", 0xa8821c),
          (u"الدوري", 0x2878b8), (u"دوري", 0x2878b8),
          (u"كرة", 0x1f8a5b), (u"أخبار", 0xc02636))
OTHER_BADGE, NO_BADGE = 0x8a5a2b, 0x4a5a72

# cell: (x, y in the row, width, height, size, colour, align)
CELL_PLAN = {
    "event": (75, 57, 405, 44, 28, INK, "left"),
    "sat": (496, 18, 176, 44, 31, INK, "left"),
    "orbit": (496, 66, 180, 32, 20, SOFT, "left"),
    "freq": (678, 18, 190, 44, 31, INK, "left"),
    "kind": (678, 66, 190, 32, 22, SOFT, "left"),
    "biss": (874, 18, 300, 44, 30, INK, "left"),
    "key": (874, 66, 300, 32, 22, SOFT, "left"),
    "state": (1216, 18, 98, 44, 25, INK, "center"),
    "time": (1180, 66, 128, 32, 22, SOFT, "center"),
}
BOLD_CELLS = ("event", "sat", "freq", "biss", "state")
BADGE_X, BADGE_Y, BADGE_H, BADGE_MAX = 75, 16, 36, 400


def build_skin(plugin_dir, font, bold):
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
             align="left", z=6, bg=None, fit=True):
        face = face or font
        # grow a box that is too low for one line of this size
        need = (size * 143 + 99) // 100
        if fit and value + (name or "") and h < need:
            y, h = y - (need - h) // 2, need
        tag = 'widget name="%s"' % name if name else 'eLabel text="%s"' % value
        back = ('backgroundColor="%s"' % bg) if bg else 'transparent="1"'
        out.append('<%s position="%d,%d" size="%d,%d" font="%s;%d" %s '
                   'foregroundColor="%s" halign="%s" valign="center" '
                   'noWrap="1" zPosition="%d" />'
                   % (tag, x, y, w, h, face, size, back, color, align, z))

    def source(src, x, y, w, h, size, color, align, convert, face=None):
        out.append('<widget source="%s" render="Label" position="%d,%d" '
                   'size="%d,%d" font="%s;%d" transparent="1" '
                   'foregroundColor="%s" halign="%s" valign="center" '
                   'zPosition="6">%s</widget>'
                   % (src, x, y, w, h, face or font, size, color, align,
                      convert))

    pic("bg", 0, 0, 1920, 1080, 0)

    # header
    text(162, 42, 545, 58, 46, INK, value="ONLINE4TECH FEEDS", face=bold)
    text(652, 42, 120, 58, 46, ACCENT, value="PRO", face=bold)
    text(162, 108, 900, 40, 27, SOFT,
         value=u"Satellite Feeds Radar - خليك دايما اونلاين")
    source("global.CurrentTime", 1340, 60, 215, 64, 56, INK, "right",
           '<convert type="ClockToText">Format:%H:%M</convert>', bold)
    text(1612, 50, 150, 56, 50, ACCENT, name="feed_count", face=bold)
    text(1612, 108, 170, 30, 20, SOFT, value="FEEDS ACTIVE")
    text(1790, 62, 100, 30, 20, SOFT, value="SNR", align="center")
    source("session.FrontendStatus", 1790, 96, 100, 36, 28, "#34d399",
           "center", '<convert type="FrontendInfo">SNR</convert>')
    text(1010, 42, 300, 40, 26, GOLD, name="header_text", align="right")
    text(1100, 108, 210, 36, 22, SOFT, name="version_label", align="right")

    # new-feed toast
    text(770, 44, 560, 64, 1, GOLD, name="newfeed_border", z=40, bg=GOLD)
    text(773, 47, 554, 58, 1, BACK, name="newfeed_fill", z=41, bg=BACK)
    text(785, 47, 270, 58, 30, INK, name="newfeed_sat", align="right", z=42)
    text(1075, 47, 240, 58, 30, GOLD, name="newfeed_tag", z=42)

    # filter tabs
    for i, (_, label, x, w) in enumerate(CHIPS):
        pic("chip_%d" % (i + 1), x, 218, w, 46, 2)
        pic("chip_on_%d" % (i + 1), x, 218, w, 46, 3, "chip_on_%d" % (i + 1))
        text(x + 2, 218, w - 4, 46, 20, INK, value=label, align="center")

    # table head
    for name, arabic, english in (("event", u"الحدث", "Broadcast Event"),
                                  ("sat", u"القمر", "Sat"),
                                  ("freq", u"التردد", "TP Frequency"),
                                  ("biss", u"الشفرة", "Encryption &amp; BISS"),
                                  ("state", u"الحالة", "Status")):
        x, _, w, _, _, _, align = CELL_PLAN[name]
        text(x, 304, w, 40, 28, INK, value=arabic, align=align, face=bold)
        text(x, 346, w, 34, 23, SOFT, value=english, align=align)
    text(1190, 268, 128, 24, 18, SOFT, name="page_counter", align="right")

    pic("row_sel", 50, ROW_Y, 1268, 111, 2, "row_sel")
    for i in range(1, ROWS + 1):
        y = ROW_Y + ROW_H * (i - 1)
        text(BADGE_X, y + BADGE_Y, BADGE_MAX, BADGE_H, 23, INK,
             name="row_badge_%d" % i, align="center", bg="#4a5a72",
             face=bold, fit=False)
        for cell, (x, top, w, h, size, color, align) in CELL_PLAN.items():
            text(x, y + top, w, h, size, color, align=align,
                 name="row_%s_%d" % (cell, i),
                 face=bold if cell in BOLD_CELLS else font)
        text(1188, y + 8, 30, 66, 46, "#34d399", name="row_dot_%d" % i,
             face=bold, align="center")

    # side panel: the selected satellite, then the channel on the tuner
    text(1718, 244, 140, 40, 30, INK, name="label_satpos", face=bold)
    text(1718, 286, 150, 30, 20, SOFT, name="label_satname")
    text(1430, 462, 250, 34, 20, INK, value=u"القناة المفتوحة دلوقتي",
         align="center", bg="#c02636")
    out.append('<widget source="session.VideoPicture" render="Pig" '
               'position="1430,502" size="416,234" zPosition="30" '
               'backgroundColor="transparent" />')
    text(1430, 776, 140, 30, 22, SOFT, value="Resolution:")
    source("session.CurrentService", 1580, 776, 80, 30, 22, INK, "right",
           '<convert type="ServiceInfo">VideoWidth</convert>')
    text(1662, 776, 24, 30, 22, SOFT, value="x", align="center")
    source("session.CurrentService", 1688, 776, 80, 30, 22, INK, "left",
           '<convert type="ServiceInfo">VideoHeight</convert>')
    text(1430, 816, 140, 30, 22, SOFT, value="Chroma:")
    text(1580, 816, 270, 30, 22, INK, name="label_id")
    text(1430, 856, 140, 30, 22, SOFT, value="Provider:")
    source("session.CurrentService", 1580, 856, 270, 30, 22, INK, "left",
           '<convert type="ServiceName">Provider</convert>')
    text(1430, 914, 120, 30, 22, SOFT, value="BISS Key:")
    text(1556, 914, 300, 30, 21, "#34d399", name="label_tags")
    text(1430, 948, 416, 36, 23, INK, name="label_category", align="center")
    text(1430, 990, 416, 24, 17, SOFT, name="label_datetime", align="center")

    # colour keys
    for x, w, label in ((84, 250, u"Refresh / تحديث الفيدات"),
                        (374, 310, u"تحديث الشفرة / Update Key"),
                        (724, 250, u"بحث بالقمر / Search Sat"),
                        (1019, 250, u"Settings / الإعدادات")):
        text(x, 1028, w, 44, 22, SOFT, value=label)
    text(1400, 1028, 270, 44, 22, SOFT, value=u"OK: فتح الفيد / Play Feed",
         align="right")
    text(1700, 1028, 180, 44, 22, SOFT, value=u"EXIT: خروج / Exit",
         align="right")

    out.append("</screen>")
    return "\n".join(out)


def widget_names():
    """(label names, pixmap names) the screen has to create."""
    labels = ["version_label", "feed_count", "page_counter", "header_text",
              "label_category", "label_id", "label_tags", "label_datetime",
              "label_satpos", "label_satname"]
    labels += ["row_%s_%d" % (c, i)
               for c in list(CELL_PLAN) + ["badge", "dot"]
               for i in range(1, ROWS + 1)]
    pixmaps = ["row_sel"] + ["chip_on_%d" % i
                             for i in range(1, len(CHIPS) + 1)]
    return labels, pixmaps


def _has(words, text):
    return any(w in text for w in words)


def matches(chip, line):
    """Does a feed line belong under this tab?"""
    if chip == "all":
        return True
    fields = [p.strip() for p in line.split("=")] + [""] * 8
    position = (fields[0].split() or [""])[0]
    if chip.isdigit():
        return position == chip
    if chip == "badr":
        low = fields[3].lower()
        return "badr" in low or "astra" in low or "es'hail" in low
    words = " %s %s %s %s %s " % (fields[2], fields[4], fields[5],
                                 fields[6], fields[7])
    words = words.lower()
    try:
        words = words.decode("utf-8")  # Python 2
    except AttributeError:
        pass
    if chip == "news":
        return _has(NEWS, words)
    football = _has(FOOTBALL, words) and "nfl" not in words
    if chip == "football":
        return football
    return _has(SPORTS, words) and not football


def chip_ids():
    return [c[0] for c in CHIPS]


def draw_chips(screen, current):
    for i, chip in enumerate(chip_ids()):
        widget = screen["chip_on_%d" % (i + 1)]
        if chip == current:
            widget.show()
        else:
            widget.hide()


def badge(comp):
    """(colour, width) of the label behind a competition name."""
    try:
        comp = comp.decode("utf-8")  # Python 2
    except AttributeError:
        pass
    color = NO_BADGE
    if comp:
        color = OTHER_BADGE
        for word, value in BADGES:
            if word in comp:
                color = value
                break
    length = len(comp) if comp else 9
    return color, min(BADGE_MAX, 30 + 12 * length)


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
    for c in list(CELL_PLAN) + ["badge", "dot"]:
        screen["row_%s_%d" % (c, i)].setText("")
    screen["row_badge_%d" % i].hide()


def move_selection(screen, slot):
    bar = screen["row_sel"]
    if bar.instance is not None:
        bar.instance.move(ePoint(50, ROW_Y + ROW_H * slot))
    bar.show()
