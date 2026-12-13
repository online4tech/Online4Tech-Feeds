#!/usr/bin/env python3
"""feeds.txt -> events.json: competition and event of every feed, taken
only from what the source wrote. Nothing is guessed: a feed with no
usable text stays unclassified.

    python3 tools/classify.py feeds.txt events.json
"""
import io
import json
import re
import sys

# first match wins, so the narrow names come before the broad ones
COMPETITIONS = (
    (u"كأس العالم تحت 17", (u"زیر ۱۷", "u17 world cup", "u-17 world cup")),
    (u"كأس القارات للأندية", (u"بین قاره", "intercontinental")),
    (u"دوري أبطال أوروبا", ("uefa champions", u"لیگ قهرمانان اروپا")),
    (u"دوري المؤتمر والدوري الأوروبي", (u"کنفرانس و اروپا", "europa league", "conference league")),
    (u"دوري أبطال آسيا للنخبة", ("afc champions", u"نخبگان آسیا")),
    (u"دوري أبطال أفريقيا", ("caf champions",)),
    (u"الدوري الإنجليزي الممتاز", ("premier league", u"لیگ برتر انگلیس")),
    (u"دوري البطولة الإنجليزية", ("efl championship",)),
    (u"الدوري الإسباني", ("la liga", "laliga", u"لالیگا")),
    (u"الدوري الإيطالي للسيدات", (u"سری آ ایتالیا/بانوان",)),
    (u"الدوري الإيطالي", ("serie a", u"سری آ")),
    (u"الدوري الألماني", ("bundesliga", u"بوندسلیگا")),
    (u"الدوري الفرنسي", (u"لیگ ۱ فرانسه", "ligue 1")),
    (u"كرة فرنسية", ("french football",)),
    (u"دوري الدرجة الثانية البرتغالي", (u"لیگ ۲ پرتغال",)),
    (u"كرة برتغالية", ("portugese football", "portuguese football")),
    (u"الدوري اليوناني", (u"سوپر لیگ یونان",)),
    (u"دوري نجوم العراق", (u"ستارگان عراق",)),
    (u"كرة أمريكا الجنوبية", ("south american football",)),
    (u"كأس العالم للبوبسليه والسكيليتون", ("ibsf",)),
    (u"كأس العالم للتزلج الحر", ("fis freestyle",)),
    (u"رياضات شتوية", ("winter sport",)),
    (u"الريشة الطائرة", ("badminton",)),
    (u"الفروسية", ("equestrian",)),
    (u"ألعاب القوى", ("athletics",)),
    (u"كرة السلة", ("basketball",)),
    (u"هوكي الجليد NHL", ("nhl",)),
    (u"فنون قتالية", ("ufc", "mma")),
    (u"المصارعة", ("wrestling",)),
    (u"الملاكمة", ("boxing",)),
    (u"الرجبي", ("rugby",)),
    (u"رياضة المحركات", ("motorsport", u"دریفت")),
    (u"أخبار", ("news",)),
)

TEAMS = {
    u"ایتالیا": u"إيطاليا", u"اسپانیا": u"إسبانيا",
    u"الاهلی عربستان": u"الأهلي السعودي", u"شباب الاهلی امارات": u"شباب الأهلي",
    u"پالمریاس": u"بالميراس", u"ماملودی سان داونز": u"صن داونز",
    u"پاری‌سن ژرمن": u"باريس سان جيرمان", u"پاریس اف سی": u"باريس إف سي",
    u"شارلتون اتلتیک": u"تشارلتون", u"سوان‌سی": u"سوانزي",
    u"آینتراخت فرانکفورت": u"آينتراخت فرانكفورت",
    u"مونشن گلادباخ": u"مونشنغلادباخ",
    u"رُزاریو سنترال": u"روزاريو سنترال", u"ریور پلاته": u"ريفر بليت",
    u"ایراکلیس": u"إيراكليس", u"آریس": u"آريس",
    u"الدیالی": u"ديالى", u"الشرطه": u"الشرطة",
    u"توندلا": u"تونديلا", u"لوسیتانیا": u"لوسيتانيا",
    u"رم": u"روما", u"اینتر": u"إنتر",
    "charlton athletic": u"تشارلتون", "swansea": u"سوانزي",
    "iraklis": u"إيراكليس", "aris": u"آريس",
}

VERSUS = re.compile(u"\\s*(?:\U0001F19A\uFE0F?|\\s[x×]\\s|\\svs?\\.?\\s)\\s*", re.I)
ARABIC_SCRIPT = re.compile(u"[\u0600-\u06FF]")
# Persian phrases the source uses for things that are not a match
PHRASES = {u"فید هایلایت و گل های چندگانه": u"ملخصات وأهداف"}
# emoji, flags and joiners: receiver fonts cannot draw them
JUNK = re.compile(u"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D\U000E0020-\U000E007F]")
NOT_AN_EVENT = re.compile(u"mb/s|telegram|@|^\\d[\\d:. |]*$", re.I)


def clean(text):
    return u" ".join(JUNK.sub(u" ", text).split()).strip(u" -|")


def team(name):
    name = clean(name)
    return TEAMS.get(name) or TEAMS.get(name.lower()) or name


def match(text):
    """"A x B" with Arabic team names, or "" when it is not a match."""
    parts = VERSUS.split(text.strip())
    # a dash separates teams only in the source's Persian text; in
    # English it also separates a title from its subtitle
    if len(parts) == 1 and ARABIC_SCRIPT.search(text):
        parts = text.strip().split(u" - ")
    if len(parts) != 2 or not all(clean(p) for p in parts):
        return u""
    return u"%s × %s" % (team(parts[0]), team(parts[1]))


def competition(category):
    low = category.lower()
    for name, words in COMPETITIONS:
        if any(w in low for w in words):
            return name
    return u""


def fields(line):
    parts = [p.strip() for p in line.split("=", 9)]
    return parts + [u""] * (10 - len(parts))


def key(parts):
    tuning = parts[0].split()
    return u"|".join(tuning[1:4] + [parts[5], parts[6]])


def classify(line):
    parts = fields(line)
    category, service, event = parts[2], parts[5], parts[6]
    text = u""
    if event and not NOT_AN_EVENT.search(event):
        text = match(event)
        if not text:
            text = clean(event)
            text = PHRASES.get(text, text)
            # a lone word ("DUTCH") or untranslated Persian says nothing
            if u" " not in text or (ARABIC_SCRIPT.search(event)
                                    and text not in PHRASES.values()):
                text = u""
    if not text:
        text = match(re.sub(u"^EFL ", u"", service))
    return {"comp": competition(category), "event": text,
            "off": "offline feed" in category.lower()}


def build(lines):
    out = {}
    for line in lines:
        parts = fields(line.strip())
        if len(parts[0].split()) < 4:
            continue
        item = classify(line.strip())
        if item["comp"] or item["event"] or item["off"]:
            out[key(parts)] = item
    return out


if __name__ == "__main__":
    with io.open(sys.argv[1], encoding="utf-8") as f:
        lines = f.read().splitlines()
    data = build(lines)
    with io.open(sys.argv[2], "w", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, sort_keys=True))
    print("%d of %d feeds classified" % (len(data), len([l for l in lines if l.strip()])))
