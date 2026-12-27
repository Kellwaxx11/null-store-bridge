import glob, hashlib, json, os, re, time, threading, unicodedata
from collections import Counter, OrderedDict, defaultdict, deque
from html import escape
from urllib.parse import quote, urlencode, urljoin, urlparse
from flask import Flask, Response, abort, jsonify, redirect, request
from werkzeug.exceptions import HTTPException
from bs4 import BeautifulSoup
from curl_cffi import requests as cr
from cookie_store import load_cookie_file, save_cookies
from storage import BridgeStore
from upstream import UpstreamError, UpstreamFetcher

# Bridge endpoints intentionally live at the origin root. A URL prefix is not
# an authentication boundary and made local network sources brittle to configure.
PREFIX = ""
TTL = 600
CONFIG_PATH = os.environ.get("SITES_FILE", "sites.json")
COVER_DIR = os.environ.get("COVER_DIR", "/data/covers")
MAX_IMG_BYTES = 5 * 1024 * 1024
COVER_MAX_AGE = float(os.environ.get("COVER_MAX_AGE_DAYS", "30")) * 86400
NONE_RETRY = float(os.environ.get("NONE_RETRY_DAYS", "7")) * 86400
SEARCH_PER_PAGE = int(os.environ.get("SEARCH_PER_PAGE", "60"))
LIVE_SEARCH = os.environ.get("LIVE_SEARCH", "0") != "0"
LIVE_MIN_INTERVAL = float(os.environ.get("LIVE_MIN_INTERVAL", "6"))
LIVE_TTL = 3600
TOPIC_REFRESH_SECONDS = float(os.environ.get("TOPIC_REFRESH_DAYS", "7")) * 86400

LIST_PER_IP_MIN = int(os.environ.get("LIST_PER_IP_MIN", "60"))
IMG_PER_IP_MIN = int(os.environ.get("IMG_PER_IP_MIN", "300"))
DL_PER_IP_HOUR = int(os.environ.get("DL_PER_IP_HOUR", "20"))
DL_GLOBAL_HOUR = int(os.environ.get("DL_GLOBAL_HOUR", "60"))
UPSTREAM = UpstreamFetcher(int(os.environ.get("UPSTREAM_CONCURRENCY", "2")))

EXT_BY_MIME = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}
MIME_BY_EXT = {
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "gif": "image/gif",
}
IMG_HEADERS = {
    "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
    "Sec-Fetch-Dest": "image",
    "Sec-Fetch-Mode": "no-cors",
    "Sec-Fetch-Site": "cross-site",
}

LABELS = {
    "год выпуска": "Release year",
    "вид раздачи": "Release type",
    "жанр": "Genre",
    "разработчик": "Developer",
    "издательство": "Publisher",
    "издатель": "Publisher",
    "код диска": "Disc code",
    "регион игры": "Game region",
    "мультиплеер": "Multiplayer",
    "версия игры": "Game version",
    "минимальная версия прошивки": "Minimum firmware",
    "работоспособность проверена релизером": "Tested working by releaser",
    "язык интерфейса": "Interface language",
    "язык озвучки": "Voice language",
    "релиз": "Released by",
    "перевод": "Translation",
    "возраст": "Age rating",
    "описание": "Description",
}

VALUE_MAP = {
    "Да": "Yes",
    "Нет": "No",
    "Текст и Звук": "Text and audio",
    "Текст и звук": "Text and audio",
    "Только текст": "Text only",
    "Только звук": "Audio only",
    "Текст": "Text",
    "Звук": "Audio",
    "Английский": "English",
    "Русский": "Russian",
    "Китайский": "Chinese",
    "Корейский": "Korean",
    "Японский": "Japanese",
    "Немецкий": "German",
    "Французский": "French",
    "Испанский": "Spanish",
    "Итальянский": "Italian",
    "Португальский": "Portuguese",
    "Польский": "Polish",
    "Турецкий": "Turkish",
    "Ужасы": "Horror",
    "Уникальные": "Unique",
    "Боевики": "Action",
    "Боевик": "Action",
    "Приключения": "Adventure",
    "Файтинг": "Fighting",
    "Стратегии": "Strategy",
    "Стратегия": "Strategy",
    "Симулятор": "Simulation",
    "Симуляторы": "Simulation",
    "Гонки": "Racing",
    "Головоломки": "Puzzle",
    "Платформер": "Platformer",
    "Платформеры": "Platformers",
    "Ролевые": "RPG",
    "Шутер": "Shooter",
    "Шутеры": "Shooters",
    "Спорт": "Sports",
    "Инди": "Indie",
    "Аркады": "Arcade",
    "Аркада": "Arcade",
    "Хоррор": "Horror",
    "Бекпорт для": "Backport for",
    "Бекпорт": "Backport",
    "Бэкпорт": "Backport",
    "Нет данных": "No data",
}
VALUE_RES = [
    (re.compile(r"(?<!\w)" + re.escape(ru) + r"(?!\w)", re.I | re.U), en)
    for ru, en in sorted(VALUE_MAP.items(), key=lambda kv: -len(kv[0]))
]
AGE_RE = re.compile(r"от\s*(\d+)\s*лет", re.I | re.U)
CYR = re.compile(r"[А-Яа-яЁё]")
HR = "\u2500\u2500\u2500"
SIZE_RE = re.compile(r"(\d[\d.,]*\s*[KMGT]?B)", re.I)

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
patterns_lock = threading.Lock()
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


apply_patterns()

with open(CONFIG_PATH, encoding="utf-8") as f:
    SITES = json.load(f)

os.makedirs(COVER_DIR, exist_ok=True)
store = BridgeStore(COVER_DIR)
store.migrate_json_once(SITES, COVER_DIR)
app = Flask(__name__)
cache = {}
hits = defaultdict(deque)
lock = threading.Lock()
group_lock = threading.Lock()
live_lock = threading.Lock()
LIVE_STATE = {"last": 0.0}
GROUP_CACHE = {}
LAST_UNKNOWN = {}
TOPIC_PAGES = OrderedDict()
TOPIC_LOCK = threading.Lock()
ID_OK = re.compile(r"[A-Za-z0-9_-]+")
TOKEN_OK = re.compile(r"[\w .,+|/\-]{1,24}", re.U)


def refresh_parser():
    with patterns_lock:
        with group_lock:
            apply_patterns()
            GROUP_CACHE.clear()
            LAST_UNKNOWN.clear()

CSS = """
body{font-family:sans-serif;background:#111;color:#eee;margin:16px}
a{color:#7cf;text-decoration:none}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:14px}
article.card{background:#1c1c1c;border-radius:8px;padding:8px;overflow:hidden}
article.card img{width:100%;aspect-ratio:3/4;object-fit:cover;border-radius:6px;background:#222}
.card-title{display:block;margin-top:6px;font-size:13px;line-height:1.3}
.card-size{font-size:12px;color:#999}
.chips{display:flex;flex-wrap:wrap;gap:4px;margin-top:6px}
.chip{font-size:11px;background:#262626;border-radius:6px;padding:2px 6px;color:#bbb;line-height:1.4}
.chip b{color:#8ab;font-weight:600;margin-right:4px}
nav.pager{margin:18px 0;display:flex;gap:16px;align-items:center}
.detail{max-width:720px;margin:0 auto;text-align:center}
.detail img.cover{max-width:320px;width:100%;border-radius:10px;background:#222}
.detail h1{font-size:20px;line-height:1.3;margin:14px 0}
a.download-button{display:block;margin:18px 0 12px;padding:22px 16px;background:#2ecc71;
  color:#062;font-size:26px;font-weight:700;border-radius:12px}
button.copy{display:block;width:100%;padding:16px;font-size:18px;border:0;border-radius:10px;
  background:#2d6cdf;color:#fff;cursor:pointer}
input#magnet{width:100%;box-sizing:border-box;margin:10px 0;padding:8px;background:#1c1c1c;
  color:#aaa;border:1px solid #333;border-radius:6px;font-size:12px}
a.origin{display:inline-block;margin-top:14px;font-size:16px}
table.meta{width:100%;text-align:left;border-collapse:collapse;margin-top:22px}
table.meta td{padding:7px 8px;border-bottom:1px solid #2a2a2a;font-size:14px;vertical-align:top}
table.meta td:first-child{color:#9ab;width:42%}
.detail h2{font-size:16px;text-align:left;margin:22px 0 6px;color:#9ab}
.desc{white-space:pre-wrap;text-align:left;line-height:1.5;font-size:14px;color:#ccc}
form.bar{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px}
form.bar input[type=search]{flex:1;min-width:200px;padding:10px;border-radius:8px;border:1px solid #333;
  background:#1c1c1c;color:#eee;font-size:15px}
form.bar button{padding:10px 18px;border:0;border-radius:8px;background:#2d6cdf;color:#fff;font-size:15px;cursor:pointer}
.toolbar{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:8px 0 14px;font-size:14px}
.toolbar a.tab{padding:6px 12px;border-radius:999px;background:#1c1c1c}
.toolbar a.tab.on{background:#2d6cdf;color:#fff}
.toolbar a.tab.warn{background:#6b4a10;color:#ffd58a}
.info{color:#999;font-size:13px;text-align:left}
form.pattern-form{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:10px 0 16px}
form.pattern-form input,form.pattern-form select{padding:8px;background:#1c1c1c;color:#eee;
  border:1px solid #333;border-radius:6px}
form.pattern-form input[name=token]{min-width:220px}
form.pattern-form button{padding:8px 14px;border:0;border-radius:6px;background:#2d6cdf;
  color:#fff;cursor:pointer}
.list{display:flex;flex-direction:column;gap:6px}
.list article.card{display:flex;align-items:center;gap:12px;padding:6px 10px}
.list article.card>a{display:flex;align-items:center;gap:12px;flex:1}
.list article.card img{width:44px;height:58px;aspect-ratio:auto;flex:none}
.list .card-title{margin:0;font-size:14px}
.list .chips{margin-top:3px}
.badge{background:#2d6cdf;color:#fff;border-radius:999px;padding:2px 9px;font-size:12px}
.ghead{display:flex;gap:18px;align-items:flex-start;margin-bottom:10px}
.ghead img{width:180px;border-radius:10px;background:#222}
.ghead h1{margin:0 0 8px;font-size:24px}
h2.ed{font-size:16px;color:#9ab;margin:22px 0 4px}
a.rel{display:block;background:#1c1c1c;border-radius:8px;padding:12px 14px;margin:8px 0;color:#eee}
a.rel .rtitle{font-size:17px;font-weight:600;line-height:1.35;color:#fff}
a.rel .chips{margin-top:8px}
table.chk{border-collapse:collapse;width:100%;font-size:14px}
table.chk td,table.chk th{border-bottom:1px solid #2a2a2a;padding:6px 8px;text-align:left;vertical-align:top}
table.chk form{display:flex;gap:6px;flex-wrap:wrap}
table.chk select,table.chk input,table.chk button{background:#1c1c1c;color:#eee;border:1px solid #333;
  border-radius:6px;padding:4px 8px;font-size:13px}
table.chk button{background:#2d6cdf;border:0;cursor:pointer}
"""

COPY_SCRIPT = """
document.querySelectorAll('button.copy').forEach(function(b){
  b.addEventListener('click', async function(){
    var t = b.dataset.magnet;
    try { await navigator.clipboard.writeText(t); }
    catch (e) { var i = document.getElementById('magnet'); i.select(); document.execCommand('copy'); }
    var old = b.textContent; b.textContent = 'Copied!';
    setTimeout(function(){ b.textContent = old; }, 1500);
  });
});
"""

TR_SCRIPT = """
fetch('tr/').then(function(r){ return r.json(); }).then(function(d){
  var e = document.getElementById('desc');
  if (e && d.desc) { e.textContent = d.desc; }
  Object.keys(d.fields || {}).forEach(function(k){
    var c = document.querySelector('[data-i="' + k + '"]');
    if (c) { c.textContent = d.fields[k]; }
  });
  var n = document.getElementById('trnote');
  if (n) { n.textContent = d.translated ? 'Machine-translated from Russian' : ''; }
}).catch(function(){});
"""

CHECK_SCRIPT = """
document.querySelectorAll('select.kind-select').forEach(function(s){
  function sync(){
    var i = s.form.querySelector('.lname');
    if (i) { i.style.display = (s.value === 'language') ? '' : 'none'; }
  }
  s.addEventListener('change', sync);
  sync();
});
"""


def allowed(key, limit, window):
    if limit <= 0:
        return True, 0
    now = time.time()
    with lock:
        dq = hits[key]
        while dq and dq[0] <= now - window:
            dq.popleft()
        if len(dq) >= limit:
            return False, int(dq[0] + window - now) + 1
        dq.append(now)
        return True, 0


def client_ip():
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.remote_addr or "unknown"


@app.before_request
def rate_limit():
    if not request.path.startswith(PREFIX + "/"):
        return None
    ip = client_ip()
    if "/dl/" in request.path:
        checks = [
            (("dl-ip", ip), DL_PER_IP_HOUR, 3600),
            (("dl-all",), DL_GLOBAL_HOUR, 3600),
        ]
    elif "/img/" in request.path:
        checks = [(("img-ip", ip), IMG_PER_IP_MIN, 60)]
    else:
        checks = [(("list-ip", ip), LIST_PER_IP_MIN, 60)]
    for key, limit, window in checks:
        ok, retry = allowed(key, limit, window)
        if not ok:
            app.logger.warning("rate limited %s on %s", ip, request.path)
            return Response(
                "Too many requests",
                status=429,
                headers={"Retry-After": str(retry)},
            )
    return None


TORRENT_DIR = os.path.join(COVER_DIR, "torrents")
TORRENT_CACHE_SECONDS = float(os.environ.get("TORRENT_CACHE_DAYS", "30")) * 86400
TORRENT_RE = re.compile("^" + re.escape(PREFIX) + r"/([^/]+)/dl/([A-Za-z0-9_-]+)\.torrent$")


MAGNET_MISS = {}
MAGNET_SCRIPT = """
fetch('magnet/').then(function(r){ return r.json(); }).then(function(d){
  if (!d.magnet) { return; }
  var slot = document.getElementById('magnet-slot');
  if (!slot) { return; }
  var b = document.createElement('button');
  b.type = 'button'; b.className = 'copy'; b.dataset.magnet = d.magnet; b.textContent = 'Copy magnet link';
  var i = document.createElement('input');
  i.id = 'magnet'; i.type = 'text'; i.readOnly = true; i.value = d.magnet;
  slot.appendChild(b); slot.appendChild(i);
  b.addEventListener('click', async function(){
    try { await navigator.clipboard.writeText(d.magnet); } catch (e) { i.select(); document.execCommand('copy'); }
    var old = b.textContent; b.textContent = 'Copied!';
    setTimeout(function(){ b.textContent = old; }, 1500);
  });
}).catch(function(){});
"""


def torrent_path(name, iid):
    if name not in SITES or not ID_OK.fullmatch(iid):
        return None
    return os.path.join(TORRENT_DIR, f"{name}_{iid}.torrent")


def torrent_cached(name, iid):
    path = torrent_path(name, iid)
    if path and os.path.exists(path) and time.time() - os.path.getmtime(path) < TORRENT_CACHE_SECONDS:
        with open(path, "rb") as handle:
            return handle.read()
    return None


def torrent_store(name, iid, data):
    path = torrent_path(name, iid)
    if not path or not data.startswith(b"d"):
        return
    os.makedirs(TORRENT_DIR, exist_ok=True)
    with open(path + ".part", "wb") as handle:
        handle.write(data)
    os.replace(path + ".part", path)


def _bskip(b, i):
    c = b[i:i + 1]
    if c == b"i":
        return b.index(b"e", i) + 1
    if c in (b"l", b"d"):
        i += 1
        while b[i:i + 1] != b"e":
            i = _bskip(b, i)
        return i + 1
    colon = b.index(b":", i)
    return colon + 1 + int(b[i:colon])


def torrent_info_bytes(data):
    i = 1
    while data[i:i + 1] != b"e":
        colon = data.index(b":", i)
        n = int(data[i:colon])
        key = data[colon + 1:colon + 1 + n]
        i = colon + 1 + n
        end = _bskip(data, i)
        if key == b"info":
            return data[i:end]
        i = end
    return None


def cached_magnet(name, site, iid, fetch_missing=True):
    try:
        data = torrent_cached(name, iid)
        if data is None:
            if not fetch_missing:
                return None
            if time.time() - MAGNET_MISS.get((name, iid), 0) < 600:
                return None
            MAGNET_MISS[(name, iid)] = time.time()
            url = site["download_url"].format(base=site["base"], id=iid)
            ref = (site.get("referer_url") or "").format(base=site["base"], id=iid) or None
            data = fetch(site, url, ref).content
            if not data.startswith(site.get("torrent_magic", "d").encode()):
                return None
            torrent_store(name, iid, data)
        info = torrent_info_bytes(data)
        if not info:
            return None
        indexed = load_index(name).get(iid)
        title = indexed[0] if isinstance(indexed, list) and indexed else iid
        return "magnet:?xt=urn:btih:" + hashlib.sha1(info).hexdigest() + "&dn=" + quote(title)
    except Exception:
        return None


@app.before_request
def torrent_cache_read():
    m = TORRENT_RE.match(request.path)
    if not m:
        return None
    data = torrent_cached(m.group(1), m.group(2))
    if data is None:
        return None
    return Response(data, mimetype="application/x-bittorrent",
                    headers={"Content-Disposition": f'attachment; filename="{m.group(2)}.torrent"'})


@app.after_request
def torrent_cache_write(resp):
    m = TORRENT_RE.match(request.path)
    if m and resp.status_code == 200 and not resp.direct_passthrough:
        if torrent_cached(m.group(1), m.group(2)) is None:
            torrent_store(m.group(1), m.group(2), resp.get_data())
    return resp


def meta_desc(text, limit=2900):
    text = " ".join((text or "").split())
    cut = False
    while len(escape(text, quote=True).encode("utf-8")) > limit:
        text = text[: int(len(text) * 0.9)]
        cut = True
    if cut:
        space = text.rfind(" ")
        if space > len(text) * 0.7:
            text = text[:space]
        text = text.rstrip() + "…"
    return text


TR_WARM = set()


def warm_translation(info, name, iid, site):
    key = (name, iid)
    text = (info.get("desc", "") or "") + " ".join(str(v) for _, v in (info.get("fields") or []))
    if key in TR_WARM or not CYR.search(text):
        return
    TR_WARM.add(key)

    def run():
        try:
            translated_topic(info, name, iid, site)
        except Exception:
            pass
        finally:
            TR_WARM.discard(key)

    threading.Thread(target=run, daemon=True).start()


def site_or_404(name):
    if name not in SITES:
        abort(404)
    return SITES[name]


def fetch(site, url, referer=None):
    try:
        r = UPSTREAM.fetch(site, url, referer)
        if site.get("cookies"):
            store.update_state(site.get("id") or "rt", auth_ok=True)
        return r
    except UpstreamError as exc:
        abort(502, str(exc))


def topic_page(site, url, refresh=False):
    if not refresh:
        with TOPIC_LOCK:
            hit = TOPIC_PAGES.get(url)
            if hit and time.time() - hit[0] < 120:
                return hit[1]
    text = fetch(site, url).text
    with TOPIC_LOCK:
        TOPIC_PAGES[url] = (time.time(), text)
        while len(TOPIC_PAGES) > 64:
            TOPIC_PAGES.popitem(last=False)
    return text


def parse_listing(site, upstream_page):
    per_page = site.get("per_page", 0)
    offset = (upstream_page - 1) * per_page
    url = site["listing_url"].format(
        base=site["base"], page=upstream_page, offset=offset
    )
    soup = BeautifulSoup(fetch(site, url).text, "html.parser")
    id_re = re.compile(site["id_regex"])
    items = []
    for row in soup.select(site["item"]):
        a = row.select_one(site["title"])
        if not a:
            continue
        m = id_re.search(a.get("href", ""))
        if not m:
            continue
        size = ""
        if site.get("size"):
            size_el = row.select_one(site["size"])
            if size_el:
                size = size_el.get_text(" ", strip=True).replace("↓", "").strip()
            elif site.get("require_size"):
                continue
        items.append((m.group(1), a.get_text(" ", strip=True), size))
    return items


def search_page(site, q, offset):
    cfg = site["search"]
    with live_lock:
        wait = LIVE_MIN_INTERVAL - (time.time() - LIVE_STATE["last"])
        if wait > 0:
            time.sleep(wait)
        url = cfg["url"].format(base=site["base"], q=quote(q), offset=offset)
        try:
            html = fetch(site, url).text
        finally:
            LIVE_STATE["last"] = time.time()
    soup = BeautifulSoup(html, "html.parser")
    id_re = re.compile(site["id_regex"])
    items = []
    for row in soup.select(cfg["item"]):
        a = row.select_one(cfg["title"])
        if not a:
            continue
        m = id_re.search(a.get("href", ""))
        if not m:
            continue
        size = ""
        el = row.select_one(cfg.get("size", "")) if cfg.get("size") else None
        text = el.get_text(" ", strip=True) if el else ""
        if not text:
            cell = row.select_one("td.tor-size")
            text = cell.get_text(" ", strip=True) if cell else ""
        sm = SIZE_RE.search(text.replace("↓", " "))
        if sm:
            size = sm.group(1).strip()
        items.append((m.group(1), a.get_text(" ", strip=True), size))
    if not items:
        page_text = soup.get_text(" ")
        if re.search(r"поиск", page_text, re.I) and re.search(
            r"секунд|подожд", page_text, re.I
        ):
            raise RuntimeError(f"{site.get('label', 'Source')} search cooldown, try again shortly")
    return items


def live_search(name, site, q):
    cfg = site.get("search")
    if not LIVE_SEARCH or not cfg or not q:
        return 0, ""
    key = ("live", name, q.lower())
    hit = cache.get(key)
    if hit and time.time() - hit[0] < LIVE_TTL:
        return hit[1]
    idx = load_index(name)
    before = set(idx)
    per_page = int(cfg.get("per_page", 50))
    items = []
    try:
        for p in range(int(cfg.get("pages", 2))):
            got = search_page(site, q, p * per_page)
            items.extend(got)
            if len(got) < per_page:
                break
        update_index(name, items)
        added = len({i[0] for i in items if i[0] not in before})
        result = (added, "")
        cache[key] = (time.time(), result)
        return result
    except Exception as exc:
        app.logger.warning("live search %r failed: %s", q, exc)
        return 0, f"{site.get('label', 'Source')} search failed: {exc}"


def index_path(name):
    return os.path.join(COVER_DIR, f"_index_{name}.json")


def load_index(name):
    return store.load_index(name)


def update_index(name, items):
    store.update_index(name, items)


def meta_path(name):
    return os.path.join(COVER_DIR, f"_meta_{name}.json")


def load_meta(name):
    return store.load_meta(name)


def flush_meta(name):
    return None


def save_meta(name, iid, fields, flush=True, desc=None, topic_title=None):
    en = {}
    for label, value in fields:
        key = LABELS.get(label.lower())
        if key and key != "Description":
            en[key] = tr_known(value)
    cusa = sorted(set(re.findall(r"CUSA\d{5}", " ".join(v for _l, v in fields))))
    store.save_meta(name, iid, en, cusa, desc or "", topic_title or "")


def ensure_meta(name, site, iid, flush=True, force=False):
    meta = load_meta(name)
    saved = meta.get(iid)
    updated = float(saved.get("_updated_at", 0)) if saved else 0
    refresh_after = float((site.get("auto_fetch") or {}).get("topic_refresh_days", TOPIC_REFRESH_SECONDS / 86400)) * 86400
    if saved and not force and updated and time.time() - updated < refresh_after:
        return meta[iid]
    cfg = site.get("topic")
    if not cfg:
        return saved or {}
    url = cfg["url"].format(base=site["base"], id=iid)
    soup = BeautifulSoup(topic_page(site, url), "html.parser")
    title_node = soup.select_one(cfg.get("title", "title"))
    topic_title = title_node.get_text(" ", strip=True) if title_node else ""
    fields, desc = parse_post(soup, cfg.get("post_body", "div.post_body"), site.get("labels"))
    save_meta(name, iid, fields, flush=flush, desc=desc, topic_title=topic_title)
    return load_meta(name).get(iid, {})

CATALOG_ONLY = os.environ.get("CATALOG_ONLY", "1") != "0"

def from_index(name, site, page):
    idx = load_index(name)
    rows = [(i, v[0], v[1]) for i, v in idx.items()
            if isinstance(v, list) and len(v) >= 2 and v[0]]
    rows.sort(key=lambda r: int(r[0]) if r[0].isdigit() else 0, reverse=True)
    size = max(1, int(site.get("per_page", 50))) * max(1, int(site.get("merge_pages", 1)))
    return rows[(page - 1) * size: page * size]

def listing(name, site, page, force=False, cache_fallback=True):
    if CATALOG_ONLY and not force and load_index(name):
        return from_index(name, site, page)
    key = (name, page)
    hit = cache.get(key)
    if not force and hit and time.time() - hit[0] < TTL:
        return hit[1]
    merge = max(1, int(site.get("merge_pages", 1)))
    first = (page - 1) * merge + 1
    items, seen = [], set()
    try:
        for up in range(first, first + merge):
            got = parse_listing(site, up)
            if not got:
                break
            for it in got:
                if it[0] not in seen:
                    seen.add(it[0])
                    items.append(it)
    except HTTPException as exc:
        index = load_index(name)
        if exc.code == 502 and "403" in str(exc.description):
            store.update_state(name, auth_ok=False, latest_error=str(exc.description)[:500])
        if not cache_fallback or exc.code != 502 or not index:
            raise
        cached = [
            (iid, value[0], value[1])
            for iid, value in index.items()
            if isinstance(value, list) and len(value) >= 2 and value[0]
        ]
        cached.sort(key=lambda item: int(item[0]) if item[0].isdigit() else 0, reverse=True)
        page_size = max(1, int(site.get("per_page", 50))) * merge
        start = (page - 1) * page_size
        items = cached[start:start + page_size]
        app.logger.warning("upstream listing failed (%s); serving saved index page %s for %s",
                           exc.description, page, name)
        cache[key] = (time.time(), items)
        return items
    cache[key] = (time.time(), items)
    update_index(name, items)
    store.update_state(name, auth_ok=True, latest_error="", auth_checked_at=time.time())
    return items


def parse_post(soup, selector, labels=None):
    body = soup.select_one(selector)
    if not body:
        return [], ""
    for el in body.select("div.sp-wrap, var.postImg, var.postImgAligned"):
        el.decompose()
    for el in body.select("span.post-hr, hr"):
        el.replace_with("\n" + HR + "\n")
    for br in body.find_all("br"):
        br.replace_with("\n")
    fields, desc_lines, in_desc = [], [], False
    label_map = LABELS if labels is None else {**LABELS, **{k.lower(): v for k, v in labels.items()}}
    for raw in body.get_text().splitlines():
        line = raw.strip()
        if in_desc:
            if line == HR:
                break
            desc_lines.append(line)
            continue
        m = re.match(r"^([^:]{2,60}?)\s*:\s*(.*)$", line)
        if not m:
            continue
        label = m.group(1).strip()
        en = label_map.get(label.lower())
        if not en:
            continue
        if en == "Description":
            in_desc = True
            desc_lines.append(m.group(2).strip())
        else:
            fields.append((label, m.group(2).strip()))
    desc = re.sub(r"\n{3,}", "\n\n", "\n".join(desc_lines)).strip()
    return fields, desc[:3000]


def topic_info(name, site, iid, refresh=False):
    cfg = site.get("topic")
    if not cfg:
        return {}
    key = ("topic", name, iid)
    saved = load_meta(name).get(iid)
    saved_at = float(saved.get("_updated_at", 0)) if saved else 0
    refresh_after = float((site.get("auto_fetch") or {}).get("topic_refresh_days", TOPIC_REFRESH_SECONDS / 86400)) * 86400
    if not refresh and saved and (saved.get("fields") or saved.get("description") or saved.get("topic_title")):
        if not saved_at or time.time() - saved_at >= refresh_after:
            store.enqueue(name, iid, "topic")
        indexed = load_index(name).get(iid, [""])
        raw_title = indexed[0] if isinstance(indexed, list) and indexed else ""
        release = parse_title(raw_title) if raw_title else {}
        return {
            "url": cfg["url"].format(base=site["base"], id=iid),
            "title": saved.get("topic_title") or release.get("name") or f"Topic {iid}",
            "fields": list(saved.get("fields", {}).items()),
            "desc": saved.get("description", ""),
        }
    if not refresh and store.job_exists(name, iid, "topic"):
        indexed = load_index(name).get(iid, [""])
        raw_title = indexed[0] if isinstance(indexed, list) and indexed else ""
        release = parse_title(raw_title) if raw_title else {}
        return {"url": cfg["url"].format(base=site["base"], id=iid),
                "title": release.get("name") or f"Topic {iid}", "fields": [], "desc": ""}
    url = cfg["url"].format(base=site["base"], id=iid)
    info = {"url": url}
    try:
        soup = BeautifulSoup(topic_page(site, url, refresh=refresh), "html.parser")
        t = soup.select_one(cfg.get("title", "title"))
        info["title"] = t.get_text(" ", strip=True) if t else ""
        m = soup.select_one(cfg.get("magnet", 'a[href^="magnet:"]'))
        if m and m.get("href", "").startswith("magnet:"):
            info["magnet"] = m["href"]
        fields, desc = parse_post(soup, cfg.get("post_body", "div.post_body"), site.get("labels"))
        info["fields"] = fields
        info["desc"] = desc
        save_meta(name, iid, fields, desc=desc, topic_title=info["title"])
        cache[key] = (time.time(), info)
    except Exception as exc:
        app.logger.warning("topic %s/%s fetch failed: %s", name, iid, exc)
        store.enqueue(name, iid, "topic", due=time.time() + 300)
        saved = load_meta(name).get(iid, {})
        saved_fields = saved.get("fields", {})
        saved_title = saved.get("topic_title", "")
        indexed = load_index(name).get(iid, [""])
        raw_title = indexed[0] if isinstance(indexed, list) and indexed else ""
        release = parse_title(raw_title) if raw_title else {}
        info["title"] = saved_title or release.get("name") or f"Topic {iid}"
        info["fields"] = list(saved_fields.items()) if isinstance(saved_fields, dict) else []
        info["desc"] = saved.get("description", "")
        cache[key] = (time.time(), info)
    return info


def tr_known(value):
    out = AGE_RE.sub(r"\1+", value)
    for pat, en in VALUE_RES:
        out = pat.sub(en, out)
    return out


def mt(text, source="ru", target="en", only_cached=False):
    base = os.environ.get("TRANSLATE_URL", "").rstrip("/")
    text = text.strip()
    if not base or not text:
        return None
    key = hashlib.sha1(f"{source}\0{target}\0{text}".encode("utf-8")).hexdigest()
    path = os.path.join(COVER_DIR, f"_tr_{key}.txt")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return f.read()
    if only_cached:
        return None
    payload = {"q": text, "source": source, "target": target, "format": "text"}
    if os.environ.get("TRANSLATE_KEY"):
        payload["api_key"] = os.environ["TRANSLATE_KEY"]
    r = cr.post(base + "/translate", json=payload, timeout=90)
    if r.status_code != 200:
        raise RuntimeError(f"translate returned {r.status_code}")
    out = r.json().get("translatedText")
    if not isinstance(out, str) or not out.strip():
        return None
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(out)
    except OSError:
        pass
    return out


def translated_topic(info, name, iid, site=None, only_cached=False):
    desc = info.get("desc", "")
    translated_fields = {}
    translated = False
    if not os.environ.get("TRANSLATE_URL"):
        return desc, translated_fields, translated
    translation = (site or {}).get("translation") or {}
    source_language = translation.get("source", "ru")
    target_language = translation.get("target", "en")
    try:
        if CYR.search(desc):
            out = mt(desc, source_language, target_language, only_cached)
            if out:
                desc = out
                translated = True
        for i, (_label, value) in enumerate(info.get("fields") or []):
            known = tr_known(value)
            if CYR.search(known):
                out = mt(known, source_language, target_language, only_cached)
                if out:
                    translated_fields[str(i)] = out
                    translated = True
    except Exception as exc:
        app.logger.warning("translate %s/%s failed: %s", name, iid, exc)
    return desc, translated_fields, translated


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


def parse_title(title):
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

    parsed, owner = {}, {}
    for iid, (title, _size) in entries.items():
        parsed[iid] = parse_title(title)
        parent[iid] = iid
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
        g = {
            "id": members[0],
            "name": top,
            "members": members,
            "platforms": sorted(
                {parsed[i]["platform"] for i in members if parsed[i]["platform"]}
            ),
        }
        groups.append(g)
        for i in members:
            gmap[i] = g
    groups.sort(key=lambda g: int(g["id"]) if g["id"].isdigit() else 0, reverse=True)
    return groups, parsed, gmap


def unknown_tokens(parsed):
    counts, examples = Counter(), {}
    for iid, p in parsed.items():
        for n in p["notes"]:
            k = n.upper()
            counts[k] += 1
            examples.setdefault(k, iid)
    return counts, examples


def get_groups(name):
    idx = load_index(name)
    meta = load_meta(name)
    manual, mtime = alias_groups()
    sig = (len(idx), len(meta), mtime, store.revision(name))
    with group_lock:
        hit = GROUP_CACHE.get(name)
        if hit and hit[0] == sig:
            return hit[1]
        entries = {i: (v[0], v[1]) for i, v in idx.items()}
        result = build_groups(entries, meta, manual)
        GROUP_CACHE[name] = (sig, result)
        counts, _ex = unknown_tokens(result[1])
        current = set(counts)
        new = current - LAST_UNKNOWN.get(name, set())
        if new:
            top = ", ".join(f"{t}({counts[t]})" for t in sorted(new)[:12])
            app.logger.warning("parser: new unrecognised tokens: %s", top)
        LAST_UNKNOWN[name] = current
        return result


def cover_base(name, iid):
    return os.path.join(COVER_DIR, f"{name}_{iid}")


def cover_file(base):
    for path in glob.glob(glob.escape(base) + ".*"):
        if path.endswith((".none", ".part", ".log")):
            continue
        return path
    return None


def mime_of(r):
    return (r.headers.get("content-type") or "").split(";")[0].strip().lower()


def download_image(url, referer, site):
    last = None
    for ref in (referer, None):
        try:
            r = UPSTREAM.fetch(site, url, ref, IMG_HEADERS)
        except UpstreamError as exc:
            last = exc
            continue
        last = r
        if r.status_code == 200 and mime_of(r) in EXT_BY_MIME:
            return r
    if isinstance(last, Exception):
        raise RuntimeError(f"cover host unreachable: {urlparse(url).netloc}") from last
    return last


def download_cover(name, site, iid, base):
    cfg = site["cover"]
    topic_url = cfg["topic_url"].format(base=site["base"], id=iid)
    soup = BeautifulSoup(topic_page(site, topic_url), "html.parser")
    el = soup.select_one(cfg["selector"])
    img_url = None
    if el:
        for attr in cfg.get("attrs", ["title", "src"]):
            v = (el.get(attr) or "").strip()
            if v.startswith("//"):
                v = "https:" + v
            if v.startswith("http"):
                img_url = v
                break
    if not img_url:
        return None

    r = download_image(img_url, topic_url, site)
    ctype = mime_of(r)

    if r.status_code == 200 and ctype in ("text/html", "application/xhtml+xml"):
        page = BeautifulSoup(r.text, "html.parser")
        meta = page.select_one(
            'meta[property="og:image"], meta[name="twitter:image"], '
            'link[rel="image_src"]'
        )
        cand = ""
        if meta:
            cand = (meta.get("content") or meta.get("href") or "").strip()
        if cand:
            r = download_image(urljoin(img_url, cand), img_url, site)
            ctype = mime_of(r)

    ext = EXT_BY_MIME.get(ctype)
    host = urlparse(img_url).netloc
    if r.status_code != 200 or not ext:
        raise RuntimeError(
            f"cover fetch failed ({r.status_code}, {ctype}) from {host}"
        )
    if len(r.content) > MAX_IMG_BYTES:
        raise RuntimeError(f"cover too large from {host}")
    final = f"{base}.{ext}"
    with open(base + ".part", "wb") as f:
        f.write(r.content)
    os.replace(base + ".part", final)
    return final


def age(path):
    return time.time() - os.path.getmtime(path)


def postpone(path):
    t = time.time() - max(0.0, COVER_MAX_AGE - 86400)
    try:
        os.utime(path, (t, t))
    except OSError:
        pass


def get_cover(name, site, iid):
    base = cover_base(name, iid)
    none = base + ".none"
    if os.path.exists(none):
        if age(none) < NONE_RETRY:
            return None
        try:
            os.remove(none)
        except OSError:
            return None
    existing = cover_file(base)
    if existing and age(existing) < COVER_MAX_AGE:
        return existing
    try:
        path = download_cover(name, site, iid, base)
    except Exception:
        if existing:
            postpone(existing)
            return existing
        raise
    if path is None:
        if existing:
            postpone(existing)
            return existing
        open(none, "w").close()
        return None
    if existing and existing != path:
        try:
            os.remove(existing)
        except OSError:
            pass
    return path


def page_html(body, title="Catalogue", script=""):
    tail = f"<script>{script}</script>" if script else ""
    refresh_btn = (f'<form method="post" action="{PREFIX}/rt/refresh-now" style="display:inline">'
               '<button>Refresh catalog now</button></form>') if "rt" in SITES else ""
    auth_link = f'<nav class="auth-nav">{refresh_btn} <a href="{PREFIX}/auth/">RuTracker cookie settings</a></nav>' if "rt" in SITES else ""
    warning = auth_warning_html()
    return Response(
        "<!doctype html><html><head><meta charset=utf-8>"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{escape(title)}</title><style>{CSS}"
        "nav.auth-nav{max-width:1180px;margin:12px auto;text-align:right;font-size:14px}"
        "nav.auth-nav a,.auth-warning a{color:#8ed8ac}"
        ".auth-warning{max-width:1180px;margin:12px auto;padding:12px 16px;border:1px solid #9a6b26;"
        "border-radius:8px;background:#382b17;color:#ffe1a0}"
        ".auth-card{max-width:720px;margin:6vh auto;padding:clamp(20px,5vw,42px);background:#171a18;"
        "border:1px solid #383e3a;border-radius:16px;color:#e9ecea}"
        ".auth-card h1{margin-top:0}.auth-card label{display:block;margin:18px 0;color:#c7cfca}"
        ".auth-card input{box-sizing:border-box;width:100%;margin-top:8px;padding:14px;border:1px solid #59615b;"
        "border-radius:8px;background:#0d100e;color:#fff;font-size:16px}"
        ".auth-card button{padding:14px 20px;border:0;border-radius:8px;background:#2c7;color:#072414;"
        "font-size:16px;font-weight:700;cursor:pointer}.auth-status{padding:12px;border-radius:8px}"
        ".auth-status.ok{background:#193627;color:#a8e8bd}.auth-status.error{background:#482322;color:#ffc1b8}"
        ".auth-status.info{background:#252b28;color:#c7cfca}.auth-help{font-size:13px;color:#aab3ad;line-height:1.55}"
        "@media(max-width:760px){.auth-warning,nav.auth-nav{margin:10px 14px}.auth-card{margin:14px;border-radius:12px}}"
        "</style></head>"
        f"<body>{auth_link}{warning}{body}{tail}</body></html>",
        mimetype="text/html",
    )


def auth_warning_html():
    attention = [
        site.get("label", name)
        for name, site in SITES.items()
        if site.get("cookies") and store.get_state(name).get("auth_ok") is False
    ]
    if not attention:
        return ""
    return ('<aside class="auth-warning"><b>Source authentication needs attention:</b> '
            f'{escape(", ".join(attention))}. <a href="{PREFIX}/auth/">Update cookies</a></aside>')


def games_url(name, page):
    if page <= 1:
        return f"{PREFIX}/{name}/games/"
    return f"{PREFIX}/{name}/games/page/{page}/"


def card_html(name, iid, title, size, has_cover):
    title = re.sub(r"^\s*\[PS[^\]]*\]\s*", "", title, count=1, flags=re.I)
    img = (
        f'<img src="{PREFIX}/{name}/img/{iid}.jpg" alt="" loading="lazy">'
        if has_cover
        else ""
    )
    return (
        f'<article class="card"><a href="{PREFIX}/{name}/t/{iid}/">{img}'
        f'<span class="card-title">{escape(title)}</span></a> '
        f'<span class="card-size">{escape(size)}</span></article>'
    )


def chips_for(p, size=""):
    chips = []
    if p["platform"]:
        chips.append(("Platform", p["platform"]))
    if p["edition"]:
        chips.append(("Edition", p["edition"]))
    if p["region"]:
        chips.append(("Region", "/".join(p["region"])))
    if p["lang_tokens"]:
        chips.append(("Languages", lang_label(p["lang_tokens"])))
    if p["version"]:
        chips.append(("Version", p["version"]))
    if size:
        chips.append(("Size", size))
    if p["flags"]:
        chips.append(("", " · ".join(p["flags"])))
    if p["extra"]:
        chips.append(("", p["extra"]))
    if p["notes"]:
        chips.append(("Note", " ".join(p["notes"])))
    return chips


def chips_html(chips):
    out = []
    for label, value in chips:
        lab = f"<b>{escape(label)}</b>" if label else ""
        out.append(f'<span class="chip">{lab}{escape(value)}</span>')
    return f'<div class="chips">{"".join(out)}</div>'


def clean_card(name, iid, p, size, has_cover, href=None, cover_id=None, extra=None, source_meta=None):
    size = " ".join((size or "").replace("\u00a0", " ").split())
    cid = cover_id or iid
    img = (
        f'<img src="{PREFIX}/{name}/img/{cid}.jpg" alt="" loading="lazy">'
        if has_cover
        else ""
    )
    if extra is not None:
        chips = extra
    else:
        chips = [
            chip for chip in chips_for(p, size)
            if chip[0] not in ("Region", "Languages", "Version", "Size")
        ]
    target = href or f"{PREFIX}/{name}/t/{iid}/"
    details = []
    if p.get("region"):
        details.append(escape("/".join(p["region"])))
    if p.get("lang_tokens"):
        details.append(escape(lang_label(p["lang_tokens"])))
    if p.get("version"):
        details.append(
            f'Version <span class="card-version">{escape(p["version"])}</span>'
        )
    title_details = (
        f'<span class="card-details"> · {" · ".join(details)}</span>'
        if details else ""
    )
    size_html = f'<span class="card-size">{escape(size)}</span>' if size else ""
    source_meta = source_meta or {}
    release = {
        "platform": p.get("platform", ""),
        "edition": p.get("edition", ""),
        "region": "/".join(p.get("region", [])),
        "languages": lang_label(p.get("lang_tokens", [])),
        "version": p.get("version", ""),
        "flags": " · ".join(p.get("flags", [])),
        "notes": " ".join(p.get("notes", [])),
        "extra": p.get("extra", ""),
        "size": size,
        "title-id": (source_meta.get("cusa") or [""])[0],
    }
    attrs = " ".join(
        f'data-nullstore-{key}="{escape(str(value), quote=True)}"'
        for key, value in release.items() if value
    )
    return (
        f'<article class="card" {attrs}><a href="{target}">{img}'
        f'<span class="card-title">{escape(p["name"])}</span>{title_details}'
        f"{chips_html(chips)}</a>{size_html}</article>"
    )


@app.route(f"{PREFIX}/<name>/games/")
@app.route(f"{PREFIX}/<name>/games/page/<int:page>/")
def games(name, page=1):
    site = site_or_404(name)
    has_cover = bool(site.get("cover"))
    items = listing(name, site, page)
    meta = load_meta(name)
    cards = [
        clean_card(name, iid, parse_title(title), size, has_cover,
                   source_meta=meta.get(iid, {}))
        for iid, title, size in items
    ]
    pager = ['<nav class="pager">']
    if page > 1:
        pager.append(f'<a href="{games_url(name, page - 1)}">&larr; Prev</a>')
    pager.append(f"<span>Page {page}</span>")
    if items:
        pager.append(f'<a href="{games_url(name, page + 1)}">Next &rarr;</a>')
    pager.append(f'<a href="{PREFIX}/{name}/browse/">Browse &amp; search</a>')
    pager.append("</nav>")
    pager_html = "".join(pager)
    body = f"{pager_html}<div class=\"grid\">{''.join(cards)}</div>{pager_html}"
    return page_html(body, f"{name} page {page}")


@app.route("/games/")
@app.route("/games/page/<int:page>/")
def all_games(page=1):
    """Combined cached catalogue for every configured scraper."""
    selected = request.args.get("source", "all").strip()
    if selected != "all" and selected not in SITES:
        abort(404)
    sources = [(selected, SITES[selected])] if selected != "all" else list(SITES.items())
    entries = []
    seen = set()
    for name, site in sources:
        # Refresh the first page through the normal cache-aware path, then add
        # older indexed results collected by the background scraper.
        try:
            listing(name, site, 1)
        except HTTPException:
            pass
        index = load_index(name)
        meta = load_meta(name)
        for iid, value in index.items():
            if not isinstance(value, list) or not value or not value[0]:
                continue
            key = (name, str(iid))
            if key in seen:
                continue
            seen.add(key)
            numeric_id = int(iid) if str(iid).isdigit() else 0
            entries.append((numeric_id, name, str(iid), value[0], value[1] if len(value) > 1 else "", meta.get(str(iid), {})))
    entries.sort(key=lambda row: (row[0], row[1]), reverse=True)
    start = (page - 1) * SEARCH_PER_PAGE
    chunk = entries[start:start + SEARCH_PER_PAGE]
    cards = []
    for _, name, iid, title, size, source_meta in chunk:
        site = SITES[name]
        parsed = parse_title(title)
        card = clean_card(name, iid, parsed, size, bool(site.get("cover")), source_meta=source_meta)
        label = escape(site.get("label", name))
        card = card.replace("</article>", f'<span class="chip source-chip">{label}</span></article>')
        cards.append(card)
    options = ['<option value="all">All sources</option>']
    options.extend(
        f'<option value="{escape(name, quote=True)}"{" selected" if name == selected else ""}>{escape(site.get("label", name))}</option>'
        for name, site in SITES.items()
    )
    params = "" if selected == "all" else "?source=" + quote(selected)
    pager = ['<nav class="pager">']
    if page > 1:
        pager.append(f'<a href="/games/page/{page - 1}/{params}">&larr; Prev</a>')
    pager.append(f"<span>{len(entries)} cached games · Page {page}</span>")
    if start + SEARCH_PER_PAGE < len(entries):
        pager.append(f'<a href="/games/page/{page + 1}/{params}">Next &rarr;</a>')
    pager.append("</nav>")
    pager_html = "".join(pager)
    body = (
        '<form class="bar" method="get" action="/games/">'
        f'<label for="source-filter">Source</label><select id="source-filter" name="source">{"".join(options)}</select>'
        '<button>Filter</button></form>'
        f'{pager_html}<div class="grid">{"".join(cards)}</div>{pager_html}'
    )
    return page_html(body, "All scraped games")


def pick_cover_member(name, g):
    for i in g["members"]:
        if cover_file(cover_base(name, i)):
            return i
    return g["members"][0]


@app.route(f"{PREFIX}/<name>/browse/")
def browse(name):
    site = site_or_404(name)
    has_cover = bool(site.get("cover"))
    q = request.args.get("q", "").strip()
    view = "list" if request.args.get("view") == "list" else "grid"
    group = request.args.get("group", "1") == "1"
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1

    def url(**kw):
        params = {
            "q": q,
            "view": view,
            "group": "1" if group else "0",
            "page": page,
        }
        params.update(kw)
        params = {k: v for k, v in params.items() if v not in ("", None)}
        return f"{PREFIX}/{name}/browse/?" + urlencode(params)

    toks = q.lower().split()
    live_note = ""
    if toks:
        added, err = live_search(name, site, q)
        if added:
            live_note = f" · +{added} new from {site.get('label', 'source')}"
        if err:
            live_note = f" · {err}"
    idx = load_index(name)
    source_meta = load_meta(name)
    groups, parsed, _gmap = get_groups(name)
    unknown_count = len(unknown_tokens(parsed)[0])
    parts = []

    if group:
        if toks:
            sel = []
            for g in groups:
                hay = " ".join(
                    [g["name"]] + [idx[i][0] for i in g["members"] if i in idx]
                ).lower()
                if all(t in hay for t in toks):
                    sel.append(g)
        else:
            sel = groups
        start = (page - 1) * SEARCH_PER_PAGE
        chunk = sel[start:start + SEARCH_PER_PAGE]
        has_next = start + SEARCH_PER_PAGE < len(sel)
        info = f"{len(sel)} games · {len(idx)} posts indexed"
        if q:
            info = f"{len(sel)} games for “{q}” · {len(idx)} posts indexed"
        for g in chunk:
            members = g["members"]
            cid = pick_cover_member(name, g)
            if len(members) == 1:
                i = members[0]
                parts.append(
                    clean_card(name, i, parsed[i], idx[i][1], has_cover, cover_id=cid,
                               source_meta=source_meta.get(i, {}))
                )
                continue
            regions, editions = [], []
            for i in members:
                for r in parsed[i]["region"]:
                    if r not in regions:
                        regions.append(r)
                e = parsed[i]["edition"]
                if e and e not in editions:
                    editions.append(e)
            chips = [("Releases", str(len(members)))]
            if regions:
                chips.append(("Regions", "/".join(regions)))
            if editions:
                chips.append(("Editions", ", ".join(editions[:3])))
            if g["platforms"]:
                chips.append(("Platform", ", ".join(g["platforms"])))
            fake = {"name": g["name"]}
            parts.append(
                clean_card(
                    name,
                    g["id"],
                    fake,
                    "",
                    has_cover,
                    href=f"{PREFIX}/{name}/g/{g['id']}/",
                    cover_id=cid,
                    extra=chips,
                )
            )
    else:
        if toks:
            found = [
                (i, v[0], v[1])
                for i, v in idx.items()
                if all(t in v[0].lower() for t in toks)
            ]
            found.sort(
                key=lambda x: int(x[0]) if x[0].isdigit() else 0, reverse=True
            )
            start = (page - 1) * SEARCH_PER_PAGE
            items = found[start:start + SEARCH_PER_PAGE]
            has_next = start + SEARCH_PER_PAGE < len(found)
            info = f"{len(found)} results for “{q}” · {len(idx)} posts indexed"
        else:
            items = listing(name, site, page)
            has_next = bool(items)
            info = f"Page {page} · {len(items)} posts"
        for iid, title, size in items:
            parts.append(clean_card(name, iid, parse_title(title), size, has_cover,
                                    source_meta=source_meta.get(iid, {})))
    info += live_note

    bar = (
        f'<form class="bar" method="get" action="{PREFIX}/{name}/browse/">'
        f'<input type="search" name="q" placeholder="Search titles" '
        f'value="{escape(q, quote=True)}">'
        f'<input type="hidden" name="view" value="{view}">'
        f'<input type="hidden" name="group" value="{"1" if group else "0"}">'
        "<button>Search</button></form>"
    )

    def tab(label, href, on=False, warn=False):
        cls = "tab" + (" on" if on else "") + (" warn" if warn else "")
        return f'<a class="{cls}" href="{href}">{label}</a>'

    check_label = f"Parser check ({unknown_count})" if unknown_count else "Parser check"
    toolbar = (
        '<div class="toolbar">'
        + tab("&larr; Back", games_url(name, 1))
        + tab("Grid", url(view="grid"), view == "grid")
        + tab("List", url(view="list"), view == "list")
        + tab("Grouped", url(group="0" if group else "1", page=1), group)
        + (tab("Clear search", url(q="", page=1)) if q else "")
        + tab("Plain pages", games_url(name, 1))
        + tab(check_label, f"{PREFIX}/{name}/check/", warn=bool(unknown_count))
        + f'<span class="info">{escape(info)}</span></div>'
    )

    pager = ['<nav class="pager">']
    if page > 1:
        pager.append(f'<a href="{url(page=page - 1)}">&larr; Prev</a>')
    pager.append(f"<span>Page {page}</span>")
    if has_next:
        pager.append(f'<a href="{url(page=page + 1)}">Next &rarr;</a>')
    pager.append("</nav>")
    pager_html = "".join(pager)

    body = (
        f'{bar}{toolbar}<div class="{"list" if view == "list" else "grid"}">'
        f'{"".join(parts)}</div>{pager_html}'
    )
    return page_html(body, f"{name} browse")


def suggest_kind(token):
    if re.fullmatch(r"[A-Za-z]{3}", token):
        return "language"
    if re.fullmatch(r"[A-Z][A-Z\-]{1,5}", token):
        return "region"
    return "ignore"


@app.route(f"{PREFIX}/<name>/check/")
def check(name):
    site_or_404(name)
    idx = load_index(name)
    _groups, parsed, _gmap = get_groups(name)
    counts, examples = unknown_tokens(parsed)
    no_region = sum(1 for p in parsed.values() if not p["region"])
    no_version = sum(1 for p in parsed.values() if not p["version"])
    no_lang = sum(1 for p in parsed.values() if not p["lang_tokens"])
    kinds = (
        ("region", "Region"),
        ("language", "Language"),
        ("flag", "Flag"),
        ("ignore", "Ignore"),
    )

    def kind_options(selected=None):
        return "".join(
            f'<option value="{k}"{" selected" if k == selected else ""}>{label}</option>'
            for k, label in kinds
        )

    rows = []
    for tok, c in counts.most_common(80):
        sug = suggest_kind(tok)
        row_opts = kind_options(sug)
        ex = idx.get(examples[tok], [""])[0]
        tok_attr = escape(tok, quote=True)
        hide = "" if sug == "language" else ' style="display:none"'
        rows.append(
            f"<tr><td>{escape(tok)}</td><td>{c}</td><td>{escape(ex)}</td><td>"
            f'<form method="post" action="{PREFIX}/{name}/check/apply/">'
            f'<input type="hidden" name="token" value="{tok_attr}">'
            f'<select name="kind" class="kind-select">{row_opts}</select>'
            f'<input class="lname" name="lname" placeholder="language name" '
            f'size="14"{hide}>'
            "<button>Apply</button></form></td></tr>"
        )
    table = (
        '<table class="chk"><tr><th>Token</th><th>Count</th><th>Example</th>'
        f'<th>Treat as</th></tr>{"".join(rows)}</table>'
        if rows
        else '<p class="info">No unrecognised tokens.</p>'
    )
    manual = (
        "<h2>Manual override</h2>"
        f'<form class="pattern-form" method="post" action="{PREFIX}/{name}/check/apply/">'
        '<label for="manual-token">Value</label>'
        '<input id="manual-token" name="token" maxlength="24" required '
        'placeholder="e.g. Debug Menu">'
        '<label for="manual-kind">Treat as</label>'
        f'<select id="manual-kind" name="kind" class="kind-select">{kind_options()}</select>'
        '<input class="lname" name="lname" placeholder="language name" '
        'size="18" style="display:none">'
        '<button type="submit">Add override</button></form>'
        f'<form class="pattern-form" method="post" action="{PREFIX}/{name}/check/refresh/">'
        '<button type="submit">Refresh parser</button></form>'
    )
    body = (
        f'<p><a href="{PREFIX}/{name}/browse/">&larr; Back</a></p>'
        "<h1>Parser check</h1>"
        f'<p class="info">{len(idx)} posts · {no_region} without region · '
        f"{no_version} without version · {no_lang} without language</p>"
        f"{manual}"
        f"<h2>Unrecognised bracket tokens</h2>{table}"
        '<p class="info">Overrides save to covers/_patterns.json and take effect '
        "immediately. Refresh parser reloads changes made directly to that file.</p>"
    )
    return page_html(body, "Parser check", CHECK_SCRIPT)


@app.route(f"{PREFIX}/<name>/check/apply/", methods=["POST"])
def check_apply(name):
    site_or_404(name)
    token = (request.form.get("token") or "").strip()
    kind = request.form.get("kind") or ""
    lname = (request.form.get("lname") or "").strip()[:40]
    if not TOKEN_OK.fullmatch(token) or kind not in (
        "region", "language", "flag", "ignore"
    ):
        abort(400)
    with patterns_lock:
        data = read_patterns()
        if kind == "region":
            lst = data.setdefault("regions", [])
            if token.upper() not in [str(x).upper() for x in lst]:
                lst.append(token.upper())
        elif kind == "language":
            lst = data.setdefault("languages", [])
            if token.lower() not in [str(x).lower() for x in lst]:
                lst.append(token.lower())
            if lname:
                data.setdefault("language_names", {})[token.lower()] = lname
        elif kind == "flag":
            lst = data.setdefault("flags", [])
            if token.lower() not in [str(x).lower() for x in lst]:
                lst.append(token.lower())
        else:
            lst = data.setdefault("ignore", [])
            if token.upper() not in [str(x).upper() for x in lst]:
                lst.append(token.upper())
        try:
            save_patterns(data)
        except OSError as exc:
            abort(500, f"could not write patterns: {exc}")
    refresh_parser()
    return redirect(f"{PREFIX}/{name}/check/", code=303)


@app.route(f"{PREFIX}/<name>/check/refresh/", methods=["POST"])
def check_refresh(name):
    site_or_404(name)
    refresh_parser()
    return redirect(f"{PREFIX}/{name}/check/", code=303)


@app.route(f"{PREFIX}/<name>/g/<gid>/")
def group_page(name, gid):
    site = site_or_404(name)
    if not ID_OK.fullmatch(gid):
        abort(404)
    has_cover = bool(site.get("cover"))
    _groups, parsed, gmap = get_groups(name)
    g = gmap.get(gid)
    if not g:
        abort(404)
    idx = load_index(name)
    meta = load_meta(name)
    cid = pick_cover_member(name, g)

    def sort_key(i):
        p = parsed[i]
        return (
            p["edition"] != "",
            p["edition"],
            0 if p["version"] else 1,
            version_key(p["version"]),
            "/".join(p["region"]),
            -(int(i) if i.isdigit() else 0),
        )

    members = sorted(g["members"], key=sort_key)
    head_img = (
        f'<img src="{PREFIX}/{name}/img/{cid}.jpg" alt="">' if has_cover else ""
    )
    plat = (
        f'<div class="chips"><span class="chip"><b>Platform</b>'
        f'{escape(", ".join(g["platforms"]))}</span></div>'
        if g["platforms"]
        else ""
    )
    body = [
        f'<p><a href="{PREFIX}/{name}/browse/">&larr; Back to games</a></p>',
        f'<div class="ghead">{head_img}<div><h1>{escape(g["name"])}</h1>'
        f'<span class="badge">{len(members)} releases</span>{plat}</div></div>',
    ]
    current = None
    for i in members:
        p = parsed[i]
        ed = p["edition"] or "Standard"
        if ed != current:
            body.append(f'<h2 class="ed">{escape(ed)}</h2>')
            current = ed
        chips = [c for c in chips_for(p, idx.get(i, ["", ""])[1]) if c[0] != "Edition"]
        mf = meta.get(i, {}).get("fields", {})
        extra_map = [
            ("Firmware", "Minimum firmware"),
            ("Text", "Interface language"),
            ("Voice", "Voice language"),
            ("Disc code", "Disc code"),
            ("Tested", "Tested working by releaser"),
        ]
        for label, key in extra_map:
            if mf.get(key):
                chips.append((label, mf[key]))
        orig = idx.get(i, [""])[0]
        body.append(
            f'<a class="rel" href="{PREFIX}/{name}/t/{i}/">'
            f'<div class="rtitle">{escape(orig)}</div>{chips_html(chips)}</a>'
        )
    return page_html("".join(body), g["name"])


@app.route(f"{PREFIX}/<name>/t/<iid>/")
def item(name, iid):
    site = site_or_404(name)
    if not ID_OK.fullmatch(iid):
        abort(404)
    info = topic_info(name, site, iid)
    translated_desc, translated_fields, translated = translated_topic(info, name, iid, site, only_cached=True)
    warm_translation(info, name, iid, site)
    title = info.get("title") or f"Topic {iid}"
    parts = ['<div class="detail">']
    fields = info.get("fields") or []
    for i, (label, value) in enumerate(fields):
        en_label = LABELS.get(label.lower(), label)
        shown_value = translated_fields.get(str(i), tr_known(value))
        parts.append(
            f'<meta name="nullstore-field" data-label="{escape(en_label, quote=True)}" '
            f'content="{escape(shown_value, quote=True)}">'
        )
    if translated_desc:
        parts.append(
            f'<meta name="nullstore-description" content="{escape(meta_desc(translated_desc), quote=True)}">'
        )
    if site.get("cover"):
        parts.append(
            f'<img class="cover" src="{PREFIX}/{name}/img/{iid}.jpg" alt="">'
        )
    parts.append(f"<h1>{escape(title)}</h1>")
    indexed = load_index(name).get(iid, [""])
    raw_title = indexed[0] if isinstance(indexed, list) and indexed else ""
    release = parse_title(raw_title) if raw_title else {}
    if release:
        release_chips = chips_for(release, indexed[1] if len(indexed) > 1 else "")
        parts.append(chips_html(release_chips))
    parts.append(
        f'<a class="download-button" href="{PREFIX}/{name}/dl/{iid}.torrent">'
        "Download .torrent</a>"
    )
    script = ""
    magnet = info.get("magnet") or cached_magnet(name, site, iid, fetch_missing=False)
    if magnet:
        safe = escape(magnet, quote=True)
        parts.append(
            f'<button type="button" class="copy" data-magnet="{safe}">'
            "Copy magnet link</button>"
            f'<input id="magnet" type="text" readonly value="{safe}">'
        )
        script += COPY_SCRIPT
    else:
        parts.append('<div id="magnet-slot"></div>')
        script += MAGNET_SCRIPT

    desc = info.get("desc") or ""
    if fields:
        rows = []
        for i, (label, value) in enumerate(fields):
            en_label = LABELS.get(label.lower(), label)
            shown_value = translated_fields.get(str(i), tr_known(value))
            rows.append(
                f"<tr><td>{escape(en_label)}</td>"
                f'<td data-i="{i}">{escape(shown_value)}</td></tr>'
            )
        parts.append(f'<table class="meta">{"".join(rows)}</table>')
    if desc:
        parts.append(
            f'<h2>Description</h2><div id="desc" class="desc">'
            f'{escape(translated_desc)}</div>'
            f'<div id="trnote" class="info">'
            f'{"Machine-translated from Russian" if translated else ""}</div>'
        )
    if fields or desc:
        script += TR_SCRIPT

    if info.get("url"):
        label = escape(site.get("label", name))
        parts.append(
            f'<a class="origin" href="{escape(info["url"], quote=True)}" '
            f'target="_blank" rel="noopener noreferrer">Open on {label} &rarr;</a>'
        )
    parts.append("</div>")
    return page_html("".join(parts), title, script)


@app.route(f"{PREFIX}/<name>/t/<iid>/magnet/")
def magnet_json(name, iid):
    site = site_or_404(name)
    if not ID_OK.fullmatch(iid):
        abort(404)
    return jsonify({"magnet": cached_magnet(name, site, iid) or ""})


@app.route(f"{PREFIX}/<name>/t/<iid>/tr/")
def translate_topic(name, iid):
    site = site_or_404(name)
    if not ID_OK.fullmatch(iid):
        abort(404)
    info = topic_info(name, site, iid)
    desc, fields, translated = translated_topic(info, name, iid, site)
    return jsonify({"translated": translated, "desc": desc, "fields": fields})


@app.route(f"{PREFIX}/<name>/dl/<iid>.torrent")
def download(name, iid):
    site = site_or_404(name)
    if not ID_OK.fullmatch(iid):
        abort(404)
    url = site["download_url"].format(base=site["base"], id=iid)
    referer = site.get("referer_url", "").format(base=site["base"], id=iid) or None
    r = fetch(site, url, referer)
    magic = site.get("torrent_magic", "d").encode()
    if not r.content.startswith(magic):
        abort(502, "not a torrent: session cookie expired?")
    return Response(
        r.content,
        mimetype="application/x-bittorrent",
        headers={"Content-Disposition": f'attachment; filename="{iid}.torrent"'},
    )


@app.route(f"{PREFIX}/<name>/img/<iid>.jpg")
def cover(name, iid):
    site = site_or_404(name)
    if not site.get("cover") or not ID_OK.fullmatch(iid):
        abort(404)
    base = cover_base(name, iid)
    path = cover_file(base)
    none = base + ".none"
    missing_is_recent = os.path.exists(none) and age(none) < NONE_RETRY
    if (not path and not missing_is_recent) or (path and age(path) >= COVER_MAX_AGE):
        store.enqueue(name, iid, "cover")
    if not path:
        abort(404)
    ext = path.rsplit(".", 1)[-1]
    with open(path, "rb") as f:
        data = f.read()
    return Response(
        data,
        mimetype=MIME_BY_EXT.get(ext, "image/jpeg"),
        headers={"Cache-Control": "public, max-age=604800"},
    )


@app.route(f"{PREFIX}/health/")
def health():
    return jsonify({"status": "ok"})


@app.route(f"{PREFIX}/auth/", methods=["GET", "POST"])
def auth_settings():
    site = SITES.get("rt")
    if not site or not site.get("cookies"):
        abort(404)
    message = ""
    message_kind = ""
    if request.method == "POST":
        try:
            cookie_values = {
                "cf_clearance": request.form.get("cf_clearance", "").strip(),
                "bb_session": request.form.get("bb_session", "").strip(),
            }
            cookie_file = os.environ.get("COOKIE_SYNC_FILE", os.path.join(COVER_DIR, "_cookies.json"))
            saved_at = save_cookies(cookie_values, cookie_file, os.environ.get("COOKIE_ENV_PATH", ""))
            UPSTREAM.reset_sessions()
            listing_url = site["listing_url"].format(base=site["base"], page=1, offset=0)
            UPSTREAM.fetch(site, listing_url)
            store.update_state(
                "rt", auth_ok=True, auth_checked_at=saved_at,
                latest_error="", last_job_error="",
            )
            message = "Cookies saved. RuTracker connection verified."
            message_kind = "ok"
        except (ValueError, UpstreamError, OSError) as exc:
            store.update_state("rt", auth_ok=False, last_job_error=str(exc)[:500])
            message = str(exc) if isinstance(exc, ValueError) else "Cookies were saved, but RuTracker still returned an error. Check that both values are current."
            message_kind = "error"

    state = store.get_state("rt")
    persisted = load_cookie_file(os.environ.get("COOKIE_SYNC_FILE", os.path.join(COVER_DIR, "_cookies.json")))
    configured = bool(persisted.get("cookies") or all(
        os.environ.get(env_name) for env_name in site.get("cookies", {}).values()
    ))
    if not message:
        if state.get("auth_ok") is True:
            message, message_kind = "RuTracker connection verified.", "ok"
        elif state.get("auth_ok") is False:
            message, message_kind = "The last RuTracker check failed. Update both cookies below.", "error"
        elif configured:
            message = "Cookies are configured. Connection has not been checked recently."
            message_kind = "info"
        else:
            message = "Cookies have not been added yet."
            message_kind = "info"
    status_class = "ok" if message_kind == "ok" else "error" if message_kind == "error" else "info"
    body = (
        '<main class="auth-card"><h1>RuTracker cookies</h1>'
        '<p>Copy <code>cf_clearance</code> and <code>bb_session</code> from your browser’s site-cookie storage, then paste them here. '
        'The bridge checks the source after saving and updates its local .env file.</p>'
        f'<p class="auth-status {status_class}">{escape(message)}</p>'
        f'<form method="post" action="{PREFIX}/auth/">'
        '<label>cf_clearance<input type="password" name="cf_clearance" autocomplete="off" autocapitalize="off" spellcheck="false" required></label>'
        '<label>bb_session<input type="password" name="bb_session" autocomplete="off" autocapitalize="off" spellcheck="false" required></label>'
        '<button type="submit">Save cookies and test connection</button></form>'
        '<p class="auth-help">Cookie values are not shown again or written to application logs. On Android, open this page over your trusted home network. '
        'Do not share the values or submit them to a public website.</p></main>'
    )
    return page_html(body, "RuTracker cookies")


@app.route(f"{PREFIX}/status/")
def refresh_status():
    now = time.time()
    rows = []
    for name, site in SITES.items():
        config = site.get("auto_fetch") or {}
        state = store.get_state(name)
        interval = int(config.get("latest_interval_seconds", 1800))
        last = float(state.get("latest_at", 0))
        error = str(state.get("latest_error", "") or state.get("last_job_error", ""))
        rows.append({
            "id": name,
            "label": site.get("label", name),
            "enabled": os.environ.get("AUTO_FETCH_ENABLED", "1") != "0" and config.get("enabled", True),
            "last_success": state.get("latest_success"),
            "last_error": error,
            "auth_required": bool(state.get("auth_ok") is False),
            "auth_checked_at": state.get("auth_checked_at"),
            "latest_count": state.get("latest_count", 0),
            "deep_page": state.get("deep_page", 2),
            "pending_jobs": store.job_count(name),
            "next_latest_refresh": max(0, int(last + interval - now)),
        })
    return jsonify({"status": "ok", "sources": rows})

@app.route(f"{PREFIX}/<name>/refresh-now", methods=["POST"])
def refresh_now(name):
    site_or_404(name)
    state = store.get_state(name)
    if time.time() - float(state.get("manual_refresh", 0)) < 3600:
        abort(429)
    store.update_state(name, latest_at=0, manual_refresh=time.time())
    return redirect(request.referrer or f"{PREFIX}/{name}/games", code=303)