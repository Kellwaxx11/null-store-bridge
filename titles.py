"""Release-title parsing, tag patterns and grouping (no Flask dependency)."""

import json, os, re, unicodedata
from collections import Counter
from config import COVER_DIR

EDITION_BASE = [
    ("Game of the Year Edition", r"game of the year(?: edition)?|goty(?: edition)?"),
    ("Definitive Edition", r"definitive edition"),
    ("Complete Edition", r"complete edition"),
    ("Komplete Edition", r"komplete edition"),
    ("Premium Edition", r"premium edition"),
    ("Digital Deluxe Edition", r"digital deluxe edition"),
    ("Deluxe Edition", r"deluxe edition"),
    ("Ultimate Edition", r"ultimate edition"),
    ("Gold Edition", r"gold edition"),
    ("Legendary Edition", r"legendary edition"),
    ("Special Edition", r"special edition"),
    ("Collector's Edition", r"collector[\u2019']?s edition"),
    ("Anniversary Edition", r"anniversary edition"),
    ("Enhanced Edition", r"enhanced edition"),
    ("Director's Cut", r"director[\u2019']?s cut"),
    ("Standard Edition", r"standard edition"),
    ("Remastered", r"remastered"),
]
ROMAN = {
    "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7",
    "viii": "8", "ix": "9", "x": "10", "xi": "11", "xii": "12", "xiii": "13",
    "xiv": "14", "xv": "15", "xvi": "16", "xvii": "17", "xviii": "18",
    "xix": "19", "xx": "20",
}
REGION_BASE = {
    "USA", "US", "EUR", "EU", "PAL", "NTSC-U", "NTSC-J", "NTSC",
    "ASIA", "HK", "UK", "AUS",
}
REGION_AMBIG = {"JPN", "KOR"}
LANG_BASE = [
    "multi\\d*", "eng", "rus", "full", "fullrus", "fra", "fre", "ger", "deu", "spa", "ita",
    "por", "pol", "tur", "chi", "kor", "jpn", "ukr", "cze", "ara", "dut", "swe",
    "nor", "dan", "fin", "hun", "rom", "gre", "heb", "tha",
]
FLAG_BASE = ["repack", "backport", "dlc", "update", "patch", "fix", "mod", "rip", "lite"]
VERSION_RE = re.compile(r"^v?\d+(?:\.(?:\d+|xx))+$", re.I)
LANG_NAMES_BASE = {
    "eng": "English", "rus": "Russian", "fra": "French", "fre": "French",
    "ger": "German", "deu": "German", "spa": "Spanish", "ita": "Italian",
    "por": "Portuguese", "pol": "Polish", "tur": "Turkish", "chi": "Chinese",
    "kor": "Korean", "jpn": "Japanese", "ukr": "Ukrainian", "cze": "Czech",
    "ara": "Arabic", "dut": "Dutch", "swe": "Swedish", "nor": "Norwegian",
    "dan": "Danish", "fin": "Finnish", "hun": "Hungarian", "rom": "Romanian",
    "gre": "Greek", "heb": "Hebrew", "tha": "Thai", "fullrus": "Full Russian",
    "full rus": "Full Russian",
}
PATTERNS_PATH = os.path.join(COVER_DIR, "_patterns.json")
REGION_ONLY = set(REGION_BASE)
LANG_NAMES = dict(LANG_NAMES_BASE)
LANG_RE = re.compile("^(" + "|".join(LANG_BASE) + ")$", re.I)
FLAG_RE = re.compile("^(" + "|".join(FLAG_BASE) + ")$", re.I)
TAG_SPLIT_RE = re.compile(r"[\s/,|+\-]+")
TAG_PHRASE_RE = re.compile(r"(?!)")
TAG_OVERRIDE_PHRASES = set()
EDITION_RES = []
IGNORE = set()


def read_patterns():
    try:
        with open(PATTERNS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def apply_patterns():
    global REGION_ONLY, LANG_NAMES, LANG_RE, FLAG_RE, TAG_PHRASE_RE
    global TAG_OVERRIDE_PHRASES, EDITION_RES, IGNORE
    data = read_patterns()
    region_overrides = [str(r) for r in data.get("regions") or []]
    language_overrides = [str(x) for x in data.get("languages") or []]
    flag_overrides = [str(x) for x in data.get("flags") or []]
    ignore_overrides = [str(x) for x in data.get("ignore") or []]
    editions = list(EDITION_BASE)
    for label, pat in (data.get("editions") or {}).items():
        editions.append((str(label), str(pat)))
    compiled = []
    for label, pat in editions:
        try:
            compiled.append(
                (label, re.compile(r"(?<!\w)(?:the\s+)?(?:" + pat + r")(?!\w)", re.I))
            )
        except re.error as exc:
            print(f"bad edition pattern {label!r}: {exc}", flush=True)
    regions = set(REGION_BASE) | {r.upper() for r in region_overrides}
    langs = [re.escape(x.lower()) for x in language_overrides]
    flags = [re.escape(x.lower()) for x in flag_overrides]
    names = dict(LANG_NAMES_BASE)
    for k, v in (data.get("language_names") or {}).items():
        names[str(k).lower()] = str(v)
    EDITION_RES = compiled
    REGION_ONLY = regions
    LANG_NAMES = names
    LANG_RE = re.compile("^(" + "|".join(LANG_BASE + langs) + ")$", re.I)
    FLAG_RE = re.compile("^(" + "|".join(FLAG_BASE + flags) + ")$", re.I)
    IGNORE = {x.upper() for x in ignore_overrides}
    TAG_OVERRIDE_PHRASES = {
        p.casefold()
        for p in region_overrides + language_overrides + flag_overrides + ignore_overrides
    }
    phrases = (
        set(REGION_BASE)
        | set(REGION_AMBIG)
        | set(FLAG_BASE)
        | {"FULL RUS"}
        | set(region_overrides)
        | set(language_overrides)
        | set(flag_overrides)
        | set(ignore_overrides)
    )
    phrases = sorted((p for p in phrases if p), key=lambda p: (-len(p), p.casefold()))
    TAG_PHRASE_RE = re.compile(
        r"(?<![^\s+|/,\-])(" + "|".join(re.escape(p) for p in phrases)
        + r")(?![^\s+|/,\-])",
        re.I,
    )


def save_patterns(data):
    os.makedirs(COVER_DIR, exist_ok=True)
    with open(PATTERNS_PATH + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(PATTERNS_PATH + ".tmp", PATTERNS_PATH)


def lang_label(tokens):
    low = [t.lower() for t in tokens]
    out = []
    for t in low:
        m = re.match(r"^multi(\d*)$", t)
        if m:
            out.append(
                f"Multi-{m.group(1)} languages" if m.group(1) else "Multi-language"
            )
        elif t == "full":
            continue
        else:
            out.append(LANG_NAMES.get(t, t.upper()))
    if "full" in low and out:
        out[0] = "Full " + out[0]
    return " + ".join(out)


def norm_key(text):
    t = unicodedata.normalize("NFKD", text)
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    t = t.replace("&", " and ").replace("\u2019", "").replace("'", "")
    t = re.sub(r"[^\w]+", " ", t, flags=re.U).strip()
    words = t.split()
    if words and words[0] == "the":
        words = words[1:]
    words = [ROMAN.get(w, w) if i > 0 else w for i, w in enumerate(words)]
    return " ".join(words)


_KEEP_SHOUTING = {
    "NBA", "NHL", "MLB", "NFL", "FIFA", "UFC", "PES", "VR", "TV", "HD",
    "RPG", "FPS", "DLC", "GOTY",
    "II", "III", "IV", "VI", "VII", "VIII", "IX", "XI", "XII", "XIII",
}


def deshout_words(name):
    """Title-case ALL-CAPS words of 3+ letters ("FREEDOM WARS Remastered"
    -> "Freedom Wars Remastered"), keeping acronyms, roman numerals and
    digit-led tokens ("NBA 2K14") intact. Sources such as orbispatches
    and the PlayStation Store publish some names in shouty caps."""
    out = []
    for tok in (name or "").split(" "):
        if tok.isalpha() and tok.isupper() and len(tok) >= 3 and tok not in _KEEP_SHOUTING:
            out.append(tok[:1].upper() + tok[1:].lower())
        else:
            out.append(tok)
    return " ".join(out)


def split_tag_tokens(content):
    parts = []
    start = 0
    for match in TAG_PHRASE_RE.finditer(content):
        parts.extend(part for part in TAG_SPLIT_RE.split(content[start:match.start()]) if part)
        phrase = match.group()
        if phrase.casefold() == "full rus" and phrase.casefold() not in TAG_OVERRIDE_PHRASES:
            parts.extend(phrase.split())
        else:
            parts.append(phrase)
        start = match.end()
    parts.extend(part for part in TAG_SPLIT_RE.split(content[start:]) if part)
    tokens = []
    i = 0
    while i < len(parts):
        for end in range(len(parts), i, -1):
            candidate = "-".join(parts[i:end])
            if candidate.upper() in REGION_ONLY:
                tokens.append(candidate)
                i = end
                break
        else:
            tokens.append(parts[i])
            i += 1
    return tokens


def parse_title(title, official_name=None):
    # official_name (resolved by title ID, already cleaned): when known it
    # corrects the parsed display name, adds a grouping alias under the
    # official wording, and can supply the edition when the release title
    # does not name one. Region/version/lang still come from the raw title.
    platform = ""
    rest = title.strip()
    m = re.match(r"^\[([^\]]+)\]\s*(.*)$", rest)
    if m:
        platform, rest = m.group(1).strip(), m.group(2)
    cut = rest.find("[")
    name_part = rest if cut < 0 else rest[:cut]
    tail = "" if cut < 0 else rest[cut:]
    edition = ""
    aliases, display = [], []
    for raw in re.split(r"\s+/\s+", name_part):
        a = raw.strip()
        if not a:
            continue
        for label, rx in EDITION_RES:
            if rx.search(a):
                if not edition:
                    edition = label
                a = rx.sub(" ", a)
        a = re.sub(r"\s+", " ", a)
        a = re.sub(r"^[\s\-\u2013\u2014:,.]+|[\s\-\u2013\u2014:,.]+$", "", a)
        if a:
            display.append(a)
            k = norm_key(a)
            if len(k) >= 3:
                aliases.append(k)
    info = {
        "platform": "" if platform.upper() == "PS4" else platform,
        "name": display[0] if display else (name_part.strip() or title),
        "aliases": aliases,
        "edition": edition,
        "region": [],
        "lang_tokens": [],
        "version": "",
        "flags": [],
        "notes": [],
        "extra": "",
    }
    if official_name and official_name.strip():
        official = deshout_words(official_name.strip())
        info["name"] = official
        key = norm_key(official)
        if len(key) >= 3 and key not in aliases:
            aliases.append(key)
        if not info["edition"]:
            for label, rx in EDITION_RES:
                if rx.search(official):
                    info["edition"] = label
                    break
    brackets = re.findall(r"\[([^\]]*)\]", tail)
    last = tail.rfind("]")
    if last >= 0:
        info["extra"] = tail[last + 1:].strip()
    for content in brackets:
        toks = split_tag_tokens(content)
        if not toks:
            continue
        ups = [t.upper() for t in toks]
        region_like = all(u in REGION_ONLY or u in REGION_AMBIG for u in ups)
        for t, u in zip(toks, ups):
            if u in IGNORE:
                continue
            if u in REGION_ONLY or (u in REGION_AMBIG and region_like):
                info["region"].append(u)
            elif VERSION_RE.match(t):
                if not info["version"]:
                    info["version"] = t.lstrip("vV")
            elif LANG_RE.match(t):
                info["lang_tokens"].append(t)
            elif FLAG_RE.match(t):
                info["flags"].append(t.title())
            else:
                info["notes"].append(t)
    if not info["version"] and re.fullmatch(
        r"\(?v?\d+(?:\.(?:\d+|xx))+\)?", info["extra"], re.I
    ):
        info["version"] = info["extra"].strip("()").lstrip("vV")
        info["extra"] = ""
    seen = set()
    info["region"] = [r for r in info["region"] if not (r in seen or seen.add(r))]
    seen = set()
    info["lang_tokens"] = [
        r for r in info["lang_tokens"] if not (r.lower() in seen or seen.add(r.lower()))
    ]
    return info


def version_key(v):
    nums = [int(x) for x in re.findall(r"\d+", v)][:4]
    nums += [0] * (4 - len(nums))
    return tuple(-n for n in nums)


def alias_groups():
    path = os.path.join(COVER_DIR, "_aliases.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return [g for g in data if isinstance(g, list)], os.path.getmtime(path)
    except (OSError, ValueError):
        return [], 0


def build_groups(entries, meta, manual):
    parent = {}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    parsed, owner, activity = {}, {}, {}

    def _activity(value):
        if isinstance(value, (list, tuple)) and len(value) > 2:
            try:
                return float(value[2])
            except (TypeError, ValueError):
                return 0.0
        return 0.0

    for iid, value in entries.items():
        # The official name (when resolved) corrects the parsed name and
        # adds an alias under the official wording, so releases whose raw
        # titles are worded differently still group together.
        parsed[iid] = parse_title(value[0], (meta.get(iid) or {}).get("official_name"))
        parent[iid] = iid
        activity[iid] = _activity(value)
    for iid, p in parsed.items():
        keys = list(p["aliases"]) + [
            "cusa:" + c for c in meta.get(iid, {}).get("cusa", [])
        ]
        for key in keys:
            if key in owner:
                union(owner[key], iid)
            else:
                owner[key] = iid
    for names in manual:
        ids = [owner[norm_key(str(n))] for n in names if norm_key(str(n)) in owner]
        for other in ids[1:]:
            union(ids[0], other)
    buckets = {}
    for iid in entries:
        buckets.setdefault(find(iid), []).append(iid)
    groups, gmap = [], {}
    for members in buckets.values():
        members.sort(key=lambda i: int(i) if i.isdigit() else 0, reverse=True)
        names = Counter(parsed[i]["name"] for i in members)
        top = max(names.items(), key=lambda kv: (kv[1], -len(kv[0])))[0]
        official = [meta.get(i, {}).get("official_name") for i in members]
        official = [deshout_words(o.strip()) for o in official if o and o.strip()]
        if official:
            top = Counter(official).most_common(1)[0][0]
        g = {
            "id": members[0],
            "name": top,
            "members": members,
            "activity": max((activity.get(i, 0.0) for i in members), default=0.0),
            "platforms": sorted(
                {parsed[i]["platform"] for i in members if parsed[i]["platform"]}
            ),
        }
        groups.append(g)
        for i in members:
            gmap[i] = g
    groups.sort(
        key=lambda g: (g["activity"], int(g["id"]) if g["id"].isdigit() else 0),
        reverse=True,
    )
    return groups, parsed, gmap


def unknown_tokens(parsed):
    counts, examples = Counter(), {}
    for iid, p in parsed.items():
        for n in p["notes"]:
            k = n.upper()
            counts[k] += 1
            examples.setdefault(k, iid)
    return counts, examples



apply_patterns()
