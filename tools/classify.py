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
# checked before COMPETITIONS: names that a broader word would swallow
NARROW = (
    (u"كأس العالم تحت 17", ("u-17", "u17")),
    (u"كأس أبطال العالم للسيدات", ("women's champions cup",)),
    (u"الدوري الألماني للسيدات", ("frauen bundesliga",)),
    (u"الدرجة الثالثة الألمانية", ("3.bundesliga", "3. bundesliga")),
    (u"الدوري الكويتي", ("kuwait",)),
    (u"الدوري السوري", ("syrian league",)),
    (u"الدوري البلجيكي", ("belgian pro",)),
    (u"كأس الاتحاد الإنجليزي للسيدات", ("womens fa cup", "women's fa cup")),
    (u"يورو كرة اليد للسيدات", ("ehf euro", "ehf women")),
    (u"الدوري الفرنسي لكرة اليد", ("starligue",)),
    (u"الدوري المجري لكرة اليد", ("nb i:",)),
    (u"الدوري اليوناني لكرة السلة", ("stoiximan gbl",)),
    (u"الدوري الإسباني لكرة السلة", ("liga endesa",)),
    (u"دوري ABA لكرة السلة", ("aba admiral", "aba league")),
    (u"الدوري اليوناني", ("greece super league", "greek super league")),
    (u"الدوري الإيطالي للكرة الطائرة", ("superlega",)),
    (u"الدوري الهولندي", ("eredivisie",)),
    (u"الدوري البولندي الدرجة الأولى", ("betclic 1",)),
    (u"الدوري التركي الدرجة الأولى", ("1. lig", "tff 1")),
    (u"الدوري البولندي", ("ekstraklasa",)),
    (u"دوري الدرجة الثانية البرتغالي", ("liga portugal 2",)),
    (u"كأس أبطال أوروبا للرجبي", ("rugby champions cup",)),
    (u"كأس التحدي الأوروبي للرجبي", ("challenge cup",)),
    (u"دوري T20 الدولي للكريكيت", ("t20",)),
    (u"دوري NFL الأمريكي", ("nfl",)),
    (u"بطولة العالم للدارتس", ("darts",)),
    (u"التزلج على الجليد", ("isu ",)),
    (u"هوكي الجليد", ("ice hockey",)),
    (u"الدوري الإماراتي", (u"لیگ امارات",)),
    (u"رياضات شتوية", ("fis ",)),
)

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
    u"کاونتری سیتی": u"كوفنتري سيتي", u"استون ویلا": u"أستون فيلا",
    "spain": u"إسبانيا", "italy": u"إيطاليا", "germany": u"ألمانيا",
    "france": u"فرنسا", "croatia": u"كرواتيا", "poland": u"بولندا",
}

VERSUS = re.compile(u"\\s*(?:\U0001F19A\uFE0F?|\\s[x×]\\s|\\svs?\\.?\\s|\\sv's\\s)\\s*", re.I)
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


# what broadcasters put in front of a match in the service name
TAGS = re.compile(u"^(?:(?:EFL|INTER|DIRTY|UK|NEP|ICC)\\s+)+")
# too broad to be a badge
VAGUE = (u"", u"غير مصنف", "cup", "europe")


def named(text):
    low = text.lower()
    for name, words in NARROW + COMPETITIONS:
        if any(w in low for w in words):
            return name
    return u""


def trim(text):
    """A source title without round numbers and seasons."""
    text = re.sub(u"(?i),?\\s*(?:round|week|matchday)\\s*\\d+.*$", u"", clean(text))
    return clean(re.sub(u"\\b20\\d\\d(?:/\\d\\d(?:\\d\\d)?)?\\b.*$", u"", text))


def competition(label, category, event):
    """label is the source's own competition or sport (field 7)."""
    exact = named(label)
    if exact:
        return exact
    # a general sport in Arabic: a named league elsewhere says more
    other = named(u"%s | %s" % (category, event))
    if other:
        return other
    label = trim(label)
    return u"" if label.lower() in VAGUE else label


def bare(text):
    """Only the two sides: no "League:", "Round 14," or "(venue)"."""
    text = re.sub(u"\\([^)]*\\)", u" ", text)
    text = re.sub(u"(?i)\\s*\\d\\d/\\d\\d/\\d{4}|^ice hockey\\s+", u"", text)
    text = re.sub(u"^.*(?::|match -)\\s+", u"", text.strip())
    if VERSUS.search(text):
        text = [p for p in text.split(u",") if VERSUS.search(p)][-1:] or [text]
        text = text[0]
    return text.strip(u" .")


# a dash joins two sides in the event field, unless it names a league
NOT_SIDES = re.compile(u"(?i)league|liga|cup|week|round|chain|grand prix|\\d{4}")
# tournaments without two sides: their own name is the event
SOLO = (u"بطولة العالم للدارتس", u"التزلج على الجليد", u"رياضات شتوية")


def dashed(text):
    sides = text.split(u" - ")
    if len(sides) == 2 and all(clean(s) and not NOT_SIDES.search(s)
                               for s in sides):
        return u"%s × %s" % (team(sides[0]), team(sides[1]))
    return u""


def fields(line):
    parts = [p.strip() for p in line.split("=", 9)]
    return parts + [u""] * (10 - len(parts))


def key(parts):
    tuning = parts[0].split()
    return u"|".join(tuning[1:4] + [parts[5], parts[6]])


def classify(line):
    parts = fields(line)
    category, service = parts[2], parts[5]
    event, label = parts[6], parts[7]
    text = u""
    event = re.sub(u"\\s*\\d\\d/\\d\\d/\\d{4}|^(?i:ice hockey)\\s+", u"", event)
    # the event field, then the category, then the service name
    for source in (event, category, TAGS.sub(u"", service)):
        if source and not NOT_AN_EVENT.search(source):
            text = match(bare(source))
        if text:
            break
    if not text and event and not NOT_AN_EVENT.search(event):
        text = dashed(bare(event))
    if not text and event and not NOT_AN_EVENT.search(event):
        plain = clean(bare(event))
        plain = PHRASES.get(plain, plain)
        # a lone word ("DUTCH") or untranslated Persian says nothing
        if u" " in plain and not (ARABIC_SCRIPT.search(event)
                                  and plain not in PHRASES.values()):
            # a league's own name is the badge, not an event
            if plain.lower() != trim(label).lower():
                text = plain
    if not text:
        # a tournament without two sides is its own event
        title = trim(label)
        if (named(label) in SOLO and title.lower() not in VAGUE
                and not ARABIC_SCRIPT.search(title)):
            text = title
    return {"comp": competition(label, category, event), "event": text,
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
