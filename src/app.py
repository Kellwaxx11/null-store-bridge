import hmac, os, re, time, threading
from collections import (
    defaultdict,
    deque,
)
from html import escape
from urllib.parse import (
    quote,
    urlencode,
)
from flask import Flask, Response, abort, jsonify, redirect, request
from werkzeug.exceptions import HTTPException
from .config import COVER_DIR, DATA_DIR
from .titles import (
    apply_patterns,
    parse_title,
    read_patterns,
    save_patterns,
    unknown_tokens,
    version_key,
)
from .core import (
    LOG,
    store,
    fetch,
    load_index,
    load_meta,
)
from .topics import (
    LABELS,
    meta_desc,
    translated_topic_waiting,
    topic_info,
    tr_known,
    translated_topic,
)
from .core import (
    PREFIX,
    SITES,
    ID_OK,
)
from . import runtime_settings
from .media import (
    COVER_MAX_AGE,
    NONE_RETRY,
    torrent_cached,
    torrent_store,
    cached_magnet,
    resolve_torrent,
    cover_base,
    cover_file,
    age,
    official_cover_state,
    materialize_official,
    same_cover_file,
)
from .catalog import (
    patterns_lock,
    refresh_parser,
    live_search,
    listing,
    get_groups,
    pick_cover_member,
    activity_of,
)
from .views import (
    COPY_SCRIPT,
    TR_SCRIPT,
    CHECK_SCRIPT,
    MAGNET_SCRIPT,
    page_html,
    chips_for,
    chips_html,
    clean_card,
)

# Bridge endpoints intentionally live at the origin root. A URL prefix is not
# an authentication boundary and made local network sources brittle to configure.
SEARCH_PER_PAGE = max(1, runtime_settings.get_int("SEARCH_PER_PAGE", 60))

LIST_PER_IP_MIN = max(0, runtime_settings.get_int("LIST_PER_IP_MIN", 60))
IMG_PER_IP_MIN = max(0, runtime_settings.get_int("IMG_PER_IP_MIN", 300))
DL_PER_IP_HOUR = max(0, runtime_settings.get_int("DL_PER_IP_HOUR", 20))
DL_GLOBAL_HOUR = max(0, runtime_settings.get_int("DL_GLOBAL_HOUR", 60))
REFRESH_NOW_COOLDOWN_SECONDS = max(
    0, runtime_settings.get_int("REFRESH_NOW_COOLDOWN_SECONDS", 3600)
)
TRUST_PROXY = runtime_settings.get_bool("TRUST_PROXY", False)

MIME_BY_EXT = {
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "gif": "image/gif",
}


apply_patterns()


os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(COVER_DIR, exist_ok=True)
store.migrate_json_once(SITES, DATA_DIR)
app = Flask(__name__)
hits = defaultdict(deque)
lock = threading.Lock()
TOKEN_OK = re.compile(r"[\w .,+|/\-]{1,24}", re.U)


def allowed(key, limit, window):
    if limit <= 0:
        return True, 0
    now = time.time()
    with lock:
        if len(hits) > 1024:
            stale = [k for k, v in hits.items() if not v or v[-1] <= now - 3600]
            for k in stale:
                hits.pop(k, None)
        dq = hits[key]
        while dq and dq[0] <= now - window:
            dq.popleft()
        if len(dq) >= limit:
            return False, int(dq[0] + window - now) + 1
        dq.append(now)
        return True, 0


def client_ip():
    if TRUST_PROXY:
        fwd = request.headers.get("X-Forwarded-For", "")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.remote_addr or "unknown"


def _is_admin_path(path):
    return (
        path == f"{PREFIX}/settings" or path.startswith(f"{PREFIX}/settings/")
        or path == f"{PREFIX}/sites" or path.startswith(f"{PREFIX}/sites/")
    )


def _admin_token():
    return runtime_settings.get_str("ADMIN_TOKEN", "")


def _token_matches(candidate):
    token = _admin_token()
    return bool(token and candidate and hmac.compare_digest(str(candidate), token))


def _admin_authorized():
    """True when ADMIN_TOKEN is unset (admin pages open) or the request
    carries the token as HTTP Basic password (any user name), a Bearer /
    X-Admin-Token header, or an admin_token form/query field."""
    if not _admin_token():
        return True
    auth = request.authorization
    if auth is not None and auth.type == "basic":
        if _token_matches(auth.password) or _token_matches(auth.username):
            return True
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer ") and _token_matches(header[7:].strip()):
        return True
    if _token_matches(request.headers.get("X-Admin-Token", "")):
        return True
    if _token_matches(request.form.get("admin_token", "")):
        return True
    if _token_matches(request.form.get("token", "")):
        return True
    if _token_matches(request.args.get("admin_token", "")):
        return True
    if _token_matches(request.args.get("token", "")):
        return True
    return False


@app.before_request
def admin_auth():
    # Only the admin UIs are gated; catalogue/media/health stay open so
    # the PS4 client (which sends no credentials) keeps working.
    if _is_admin_path(request.path) and not _admin_authorized():
        return Response(
            "Unauthorized",
            status=401,
            headers={"WWW-Authenticate": 'Basic realm="NULL_store Bridge admin", charset="UTF-8"'},
        )
    return None


@app.before_request
def rate_limit():
    if not request.path.startswith(PREFIX + "/"):
        return None
    if request.path.rstrip("/") == f"{PREFIX}/health":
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


TORRENT_RE = re.compile("^" + re.escape(PREFIX) + r"/([^/]+)/dl/([A-Za-z0-9_-]+)\.torrent$")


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


def site_or_404(name):
    if name not in SITES:
        abort(404)
    return SITES[name]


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
        index = load_index(name)
        if not index:
            # Refresh the first page when the local index is empty.
            try:
                listing(name, site, 1)
                index = load_index(name)
            except HTTPException:
                pass
        meta = load_meta(name)
        for iid, value in index.items():
            if not isinstance(value, list) or not value or not value[0]:
                continue
            key = (name, str(iid))
            if key in seen:
                continue
            seen.add(key)
            numeric_id = int(iid) if str(iid).isdigit() else 0
            entries.append((numeric_id, name, str(iid), value[0], value[1] if len(value) > 1 else "", meta.get(str(iid), {}), activity_of(value)))
    entries.sort(key=lambda row: (row[6], row[0], row[1]), reverse=True)
    start = (page - 1) * SEARCH_PER_PAGE
    chunk = entries[start:start + SEARCH_PER_PAGE]
    cards = []
    for _, name, iid, title, size, source_meta, _act in chunk:
        site = SITES[name]
        parsed = parse_title(title, (source_meta or {}).get("official_name"))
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


@app.route(f"{PREFIX}/<name>/games/")
@app.route(f"{PREFIX}/<name>/games/page/<int:page>/")
def games(name, page=1):
    site = site_or_404(name)
    has_cover = bool(site.get("cover"))
    q = request.args.get("q", "").strip()
    view = "list" if request.args.get("view") == "list" else "grid"
    group = request.args.get("group", "1" if q else "0") == "1"
    try:
        page = max(1, int(request.view_args.get("page") or request.args.get("page", "1")))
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
        return f"{PREFIX}/{name}/games/?" + urlencode(params)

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
                (i, v[0], v[1], activity_of(v))
                for i, v in idx.items()
                if isinstance(v, (list, tuple)) and v and all(
                    t in (v[0] + " " + ((source_meta.get(i) or {}).get("official_name") or "")).lower()
                    for t in toks
                )
            ]
            found.sort(
                key=lambda x: (x[3], int(x[0]) if x[0].isdigit() else 0), reverse=True
            )
            start = (page - 1) * SEARCH_PER_PAGE
            items = [(i, t, s) for i, t, s, _act in found[start:start + SEARCH_PER_PAGE]]
            has_next = start + SEARCH_PER_PAGE < len(found)
            info = f"{len(found)} results for “{q}” · {len(idx)} posts indexed"
        else:
            items = listing(name, site, page)
            has_next = bool(items)
            info = f"Page {page} · {len(items)} posts"
        for iid, title, size in items:
            parts.append(clean_card(name, iid, parse_title(
                title, (source_meta.get(iid) or {}).get("official_name")), size, has_cover,
                source_meta=source_meta.get(iid, {})))
    info += live_note

    bar = (
        f'<form class="bar" method="get" action="{PREFIX}/{name}/games/">'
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
        + 
        tab("Grid", url(view="grid"), view == "grid")
        + tab("List", url(view="list"), view == "list")
        + tab("Grouped", url(group="0" if group else "1", page=1), group)
        + (tab("Clear search", url(q="", page=1)) if q else "")
        + 
        tab(check_label, f"{PREFIX}/{name}/check/", warn=bool(unknown_count))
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
    return page_html(body, f"{name} games")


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
        f'<p><a href="{PREFIX}/{name}/games/">&larr; Back</a></p>'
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
        f'<p><a href="{PREFIX}/{name}/games/">&larr; Back to games</a></p>',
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


def meta_desc_with_original(desc, name, iid, info):
    """Description for NULL_store with the full original torrent name appended."""
    indexed = load_index(name).get(iid)
    raw = indexed[0] if isinstance(indexed, list) and indexed else ""
    raw = raw or (info.get("title") or "")
    sep = runtime_settings.get_str("DESC_FOOTER_SEPARATOR", "  |  ").replace("\\n", "\n")
    footer = f"{sep}Original torrent name: {raw}" if raw else ""
    cap = min(2900, runtime_settings.get_int("DESC_MAX_CHARS", 2900))
    return meta_desc(desc, limit=cap - len(footer.encode("utf-8"))) + footer


@app.route(f"{PREFIX}/<name>/t/<iid>/")
def item(name, iid):
    site = site_or_404(name)
    if not ID_OK.fullmatch(iid):
        abort(404)
    info = topic_info(name, site, iid)
    translated_desc, translated_fields, translated = translated_topic_waiting(
        info, name, iid, site
    )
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
            f'<meta name="nullstore-description" content="{escape(meta_desc_with_original(translated_desc, name, iid, info), quote=True)}">'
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
    script = ""
    magnet = info.get("magnet") or cached_magnet(name, site, iid, fetch_missing=False)
    if magnet and site.get("magnet_only"):
        # Magnet-capable NULL_store builds parse this anchor directly and fetch
        # the torrent details from peers themselves; older builds fall back to
        # the /dl/ link below whenever the magnet is not known at render time.
        parts.append(
            f'<a class="download-button" href="{escape(magnet, quote=True)}">'
            "Download magnet</a>"
        )
    else:
        parts.append(
            f'<a class="download-button" href="{PREFIX}/{name}/dl/{iid}.torrent">'
            "Download .torrent</a>"
        )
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
    if site.get("magnet_only"):
        try:
            data = resolve_torrent(name, site, iid)
        except Exception as exc:
            LOG.warning("magnet resolve failed for %s/%s: %s", name, iid, exc)
            abort(502, "could not build .torrent from magnet link")
        return Response(
            data,
            mimetype="application/x-bittorrent",
            headers={"Content-Disposition": f'attachment; filename="{iid}.torrent"'},
        )
    url = site["download_url"].format(base=site["base"], id=iid)
    referer = site.get("referer_url", "").format(base=site["base"], id=iid) or None
    r = fetch(site, url, referer)
    magic = site.get("torrent_magic", "d").encode()
    if not r.content.startswith(magic):
        abort(502, "upstream did not return a torrent file")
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
    off_state, off_path = official_cover_state(name, iid)
    slot_is_official = bool(path and same_cover_file(path, off_path))
    if path and off_state == "ready" and not slot_is_official:
        upgraded = materialize_official(name, iid)
        if upgraded:
            path = upgraded
            slot_is_official = True
    if ((not path and not missing_is_recent)
            or (path and age(path) >= COVER_MAX_AGE)
            or off_state == "unknown"
            or (off_state == "ready" and path and not slot_is_official)):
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
            "enabled": runtime_settings.get_bool("AUTO_FETCH_ENABLED", True) and config.get("enabled", True),
            "last_success": state.get("latest_success"),
            "last_error": error,
            "latest_count": state.get("latest_count", 0),
            "deep_page": state.get("deep_page", 2),
            "pending_jobs": store.job_count(name),
            "next_latest_refresh": max(0, int(last + interval - now)),
        })
    return jsonify({"status": "ok", "sources": rows})

@app.route(f"{PREFIX}/<name>/refresh-now/", methods=["POST"])
def refresh_now(name):
    site_or_404(name)
    state = store.get_state(name)
    if REFRESH_NOW_COOLDOWN_SECONDS > 0:
        elapsed = time.time() - float(state.get("manual_refresh", 0))
        if elapsed < REFRESH_NOW_COOLDOWN_SECONDS:
            retry = int(REFRESH_NOW_COOLDOWN_SECONDS - elapsed) + 1
            return Response(
                "Too many requests", status=429, headers={"Retry-After": str(retry)}
            )
    store.update_state(name, latest_at=0, manual_refresh=time.time())
    return redirect(request.referrer or f"{PREFIX}/{name}/games/", code=303)

from .home import register_home  # noqa: E402

register_home(app)

from .unify import register_unify  # noqa: E402

register_unify(app)

from .sites_admin import register_sites_admin  # noqa: E402

register_sites_admin(app)

from .settings_admin import register_settings_admin  # noqa: E402

register_settings_admin(app)
runtime_settings.apply_constants()
