"""HTML shell, CSS, scripts and card builders."""

import re
from html import escape
from flask import Response
from titles import lang_label
from core import store
from core import PREFIX
from core import SITES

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

