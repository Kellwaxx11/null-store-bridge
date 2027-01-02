"""Topic pages, post parsing, metadata persistence and machine translation."""

import hashlib, os, re, time, threading
from html import escape
from bs4 import BeautifulSoup
from curl_cffi import requests as cr
from .config import DATA_DIR
from .titles import parse_title
from . import official_names
from . import runtime_settings
from .core import LOG, cache, get_meta, load_index, load_meta, store, topic_page

TOPIC_REFRESH_SECONDS = runtime_settings.get_float("TOPIC_REFRESH_DAYS", 7) * 86400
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
TR_WARM_LOCK = threading.Lock()


def warm_translation(info, name, iid, site):
    key = (name, iid)
    text = (info.get("desc", "") or "") + " ".join(str(v) for _, v in (info.get("fields") or []))
    if not CYR.search(text):
        return
    with TR_WARM_LOCK:
        if key in TR_WARM:
            return
        TR_WARM.add(key)

    def run():
        try:
            translated_topic(info, name, iid, site)
        except Exception:
            pass
        finally:
            with TR_WARM_LOCK:
                TR_WARM.discard(key)

    threading.Thread(target=run, daemon=True).start()


def save_meta(name, iid, fields, flush=True, desc=None, topic_title=None):
    en = {}
    for label, value in fields:
        key = LABELS.get(label.lower())
        if key and key != "Description":
            en[key] = tr_known(value)
    cusa = sorted(set(re.findall(r"CUSA\d{5}", " ".join(v for _l, v in fields))))
    # Keep a previously resolved official name in sync (cache-only here;
    # the worker resolves new names in the background).
    official = official_names.cached_for(cusa) if official_names.enabled() else ""
    store.save_meta(name, iid, en, cusa, desc or "", topic_title or "",
                    official_name=official or None)


def resolve_official_name(name, iid):
    """Resolve and store the official (orbispatches/Sony) name for the
    topic's title IDs. Returns the name, or "" when none is known.

    A stored name is trusted while its per-CUSA cache file exists. When
    the name cache was cleared for an "update titles" refresh (files
    gone, stored names kept for display), re-resolve and overwrite the
    stored name only when a source actually answers with one."""
    if not official_names.enabled():
        return ""
    meta = get_meta(name, iid) or {}
    cusas = meta.get("cusa") or []
    if not cusas:
        return ""
    stored = meta.get("official_name") or ""
    if stored and any(official_names.cached_name(c)[0] for c in cusas):
        return stored
    found = official_names.resolve_for(cusas)
    if found:
        store.save_meta(name, iid, {}, list(cusas), "", "", official_name=found)
        return found
    return stored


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
    magnet_node = soup.select_one(cfg.get("magnet", 'a[href^="magnet:"]'))
    if magnet_node and (magnet_node.get("href") or "").startswith("magnet:"):
        from . import media

        media.remember_magnet(name, iid, magnet_node["href"])
    return (get_meta(name, iid) or {})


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
    saved = get_meta(name, iid)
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
            from . import media

            media.remember_magnet(name, iid, m["href"])
        fields, desc = parse_post(soup, cfg.get("post_body", "div.post_body"), site.get("labels"))
        info["fields"] = fields
        info["desc"] = desc
        save_meta(name, iid, fields, desc=desc, topic_title=info["title"])
        cache[key] = (time.time(), info)
    except Exception as exc:
        LOG.warning("topic %s/%s fetch failed: %s", name, iid, exc)
        store.enqueue(name, iid, "topic", due=time.time() + 300)
        saved = (get_meta(name, iid) or {})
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
    base = runtime_settings.get_str("TRANSLATE_URL", "").rstrip("/")
    text = text.strip()
    if not base or not text:
        return None
    key = hashlib.sha1(f"{source}\0{target}\0{text}".encode("utf-8")).hexdigest()
    path = os.path.join(DATA_DIR, f"_tr_{key}.txt")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return f.read()
    if only_cached:
        return None
    payload = {"q": text, "source": source, "target": target, "format": "text"}
    translate_key = runtime_settings.get_str("TRANSLATE_KEY", "")
    if translate_key:
        payload["api_key"] = translate_key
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
    if not runtime_settings.get_str("TRANSLATE_URL", ""):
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
        LOG.warning("translate %s/%s failed: %s", name, iid, exc)
    return desc, translated_fields, translated


def translated_topic_waiting(info, name, iid, site=None):
    """Cached translation if present; otherwise translate now, waiting a few seconds at most."""
    wait = runtime_settings.get_float("TRANSLATE_WAIT_SECONDS", 6)
    cached = translated_topic(info, name, iid, site, only_cached=True)
    if wait <= 0 or not runtime_settings.get_str("TRANSLATE_URL", ""):
        warm_translation(info, name, iid, site)
        return cached
    key = (name, iid)
    with TR_WARM_LOCK:
        if key in TR_WARM:
            return cached
        TR_WARM.add(key)
    box = {}

    def run():
        try:
            box["value"] = translated_topic(info, name, iid, site)
        finally:
            with TR_WARM_LOCK:
                TR_WARM.discard(key)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(wait)
    return box.get("value") or cached
