"""Web UI for managing sites and generating NULL_store source JSON."""

import json
import re
from html import escape

from flask import Response, abort, redirect, request

from .core import (
    PREFIX,
    SITES,
    load_base_sites,
    load_custom_sites,
    reload_sites,
    save_custom_sites,
)
from .views import page_html

KEY_OK = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")

SITES_SCRIPT = """
document.querySelectorAll('button.copy-json').forEach(function(b){
  b.addEventListener('click', async function(){
    var ta = document.getElementById('nullstore-json');
    if (!ta) { return; }
    try { await navigator.clipboard.writeText(ta.value); }
    catch (e) { ta.select(); document.execCommand('copy'); }
    var old = b.textContent; b.textContent = 'Copied!';
    setTimeout(function(){ b.textContent = old; }, 1500);
  });
});
"""


def _build_nullstore_json(base_url, source_filter="all"):
    base = base_url.rstrip("/")
    sources = []
    for key, site in SITES.items():
        if source_filter != "all" and key != source_filter:
            continue
        label = site.get("label", key)
        sources.append({
            "id": f"{key}-null-bridge",
            "label": f"{label} Bridge",
            "base": base,
            "listing": f"{PREFIX}/{key}/games/",
            "pageListing": f"{PREFIX}/{key}/games/page/{{page}}/",
            "maxPages": 50,
            "enabled": True,
            "shape": {
                "item": "article.card",
                "title": ".card-title",
                "size": ".card-size",
                "imageAttributes": ["src"],
                "linkClasses": ["download-button"],
                "linkMarkers": [".torrent"],
                "blocked": [],
            },
        })
    return {"version": 1, "sources": sources}


def register_sites_admin(app):
    @app.route(f"{PREFIX}/sites/")
    def sites_page():
        base_sites = load_base_sites()
        custom_sites = load_custom_sites()
        default_base = request.host_url.rstrip("/")
        chosen_base = (request.args.get("base") or default_base).strip().rstrip("/")
        source_filter = (request.args.get("source") or "all").strip()
        if source_filter != "all" and source_filter not in SITES:
            source_filter = "all"

        payload = _build_nullstore_json(chosen_base, source_filter)
        json_text = json.dumps(payload, ensure_ascii=False, indent=2)
        msg = (request.args.get("msg") or "").strip()
        err = (request.args.get("err") or "").strip()

        rows = []
        for key, site in SITES.items():
            is_custom = key in custom_sites
            origin = "Custom" if is_custom else "Built-in"
            if is_custom and key in base_sites:
                origin = "Custom (override)"
            del_btn = (
                f'<form method="post" action="{PREFIX}/sites/delete/" style="display:inline">'
                f'<input type="hidden" name="key" value="{escape(key, quote=True)}">'
                '<button type="submit">Delete</button></form>'
                if is_custom else ""
            )
            rows.append(
                f"<tr><td><code>{escape(key)}</code></td>"
                f"<td>{escape(site.get('label', key))}</td>"
                f"<td>{escape(site.get('base', ''))}</td>"
                f"<td>{origin}</td>"
                f'<td><a href="{PREFIX}/{escape(key, quote=True)}/games/">Open</a> {del_btn}</td></tr>'
            )

        options = ['<option value="all">All sources</option>'] + [
            f'<option value="{escape(k, quote=True)}"{" selected" if k == source_filter else ""}>'
            f'{escape(s.get("label", k))}</option>'
            for k, s in SITES.items()
        ]
        dl_url = f"{PREFIX}/sites/nullstore.json?base={escape(chosen_base, quote=True)}&source={escape(source_filter, quote=True)}"

        notice = ""
        if msg:
            notice = f'<p class="auth-status ok">{escape(msg)}</p>'
        elif err:
            notice = f'<p class="auth-status error">{escape(err)}</p>'

        body = (
            '<main style="max-width:960px;margin:0 auto">'
            "<h1>Sites &amp; NULL_store JSON</h1>"
            f"{notice}"
            "<h2>NULL_store JSON generator</h2>"
            '<p class="info">Set your mini-PC LAN IP (avoid <code>.local</code> on PS4), then copy or download the JSON.</p>'
            f'<form class="pattern-form" method="get" action="{PREFIX}/sites/">'
            '<label for="ns-base">Base URL</label>'
            f'<input id="ns-base" name="base" value="{escape(chosen_base, quote=True)}" style="min-width:260px">'
            f'<select name="source">{"".join(options)}</select>'
            '<button type="submit">Update JSON</button></form>'
            f'<textarea id="nullstore-json" readonly rows="10" style="width:100%;box-sizing:border-box;'
            'background:#1c1c1c;color:#eee;border:1px solid #333;border-radius:8px;padding:10px;'
            f'font-family:monospace;font-size:13px">{escape(json_text)}</textarea>'
            '<div class="toolbar">'
            '<button type="button" class="copy-json" style="padding:8px 14px;border:0;border-radius:6px;'
            'background:#2d6cdf;color:#fff;cursor:pointer">Copy JSON</button>'
            f'<a class="tab" href="{dl_url}" download="nullstore-sources.json">Download JSON</a>'
            "</div>"
            "<h2>Configured sites</h2>"
            '<table class="chk"><tr><th>Key</th><th>Label</th><th>Base</th><th>Origin</th><th>Actions</th></tr>'
            f'{"".join(rows)}</table>'
            "<h2>Add or override a site</h2>"
            '<p class="info">Saved to <code>_sites.json</code> in the data volume so it persists across container rebuilds. '
            "Fill in the quick fields or paste a full JSON object below.</p>"
            f'<form method="post" action="{PREFIX}/sites/save/" style="display:flex;flex-direction:column;gap:10px;'
            'background:#1c1c1c;padding:16px;border-radius:10px">'
            '<div style="display:flex;gap:10px;flex-wrap:wrap">'
            '<input name="key" placeholder="key (e.g. mysite)" required style="padding:8px;background:#111;color:#eee;border:1px solid #333;border-radius:6px">'
            '<input name="label" placeholder="Label (e.g. My Site)" style="padding:8px;background:#111;color:#eee;border:1px solid #333;border-radius:6px;flex:1">'
            '<input name="base" placeholder="Base URL (https://example.com)" style="padding:8px;background:#111;color:#eee;border:1px solid #333;border-radius:6px;flex:2">'
            "</div>"
            '<div style="display:flex;gap:10px;flex-wrap:wrap">'
            '<input name="listing_url" placeholder="listing_url ({base}/list?page={page})" style="padding:8px;background:#111;color:#eee;border:1px solid #333;border-radius:6px;flex:2">'
            '<input name="item" placeholder="item selector (tr.row)" style="padding:8px;background:#111;color:#eee;border:1px solid #333;border-radius:6px;flex:1">'
            '<input name="title" placeholder="title selector (a.title)" style="padding:8px;background:#111;color:#eee;border:1px solid #333;border-radius:6px;flex:1">'
            "</div>"
            '<div style="display:flex;gap:10px;flex-wrap:wrap">'
            '<input name="id_regex" placeholder="id_regex (t=(\\d+))" style="padding:8px;background:#111;color:#eee;border:1px solid #333;border-radius:6px;flex:1">'
            '<input name="download_url" placeholder="download_url ({base}/dl?t={id})" style="padding:8px;background:#111;color:#eee;border:1px solid #333;border-radius:6px;flex:2">'
            '<input name="per_page" type="number" min="1" placeholder="per_page (50)" style="padding:8px;background:#111;color:#eee;border:1px solid #333;border-radius:6px;width:120px">'
            "</div>"
            '<textarea name="raw_json" rows="6" placeholder="Optional: full site config JSON object (overrides quick fields above)" '
            'style="padding:8px;background:#111;color:#eee;border:1px solid #333;border-radius:6px;font-family:monospace;font-size:13px"></textarea>'
            '<button type="submit" style="align-self:flex-start;padding:10px 18px;border:0;border-radius:8px;'
            'background:#2ecc71;color:#062;font-weight:700;cursor:pointer">Save site</button>'
            "</form></main>"
        )
        return page_html(body, "Sites & NULL_store JSON", SITES_SCRIPT)

    @app.route(f"{PREFIX}/sites/nullstore.json")
    def nullstore_json():
        chosen_base = (request.args.get("base") or request.host_url.rstrip("/")).strip().rstrip("/")
        source_filter = (request.args.get("source") or "all").strip()
        if source_filter != "all" and source_filter not in SITES:
            abort(404)
        payload = _build_nullstore_json(chosen_base, source_filter)
        return Response(
            json.dumps(payload, ensure_ascii=False, indent=2),
            mimetype="application/json",
            headers={"Content-Disposition": 'attachment; filename="nullstore-sources.json"'},
        )

    @app.route(f"{PREFIX}/sites/save/", methods=["POST"])
    def sites_save():
        key = (request.form.get("key") or "").strip().lower()
        if not KEY_OK.fullmatch(key):
            return redirect(f"{PREFIX}/sites/?err=Invalid+site+key", code=303)
        raw_json = (request.form.get("raw_json") or "").strip()
        if raw_json:
            try:
                site = json.loads(raw_json)
            except ValueError as exc:
                return redirect(f"{PREFIX}/sites/?err=Invalid+JSON:+{escape(str(exc), quote=True)}", code=303)
            if not isinstance(site, dict):
                return redirect(f"{PREFIX}/sites/?err=JSON+must+be+an+object", code=303)
            site.setdefault("id", key)
        else:
            label = (request.form.get("label") or key).strip()
            base = (request.form.get("base") or "").strip().rstrip("/")
            listing_url = (request.form.get("listing_url") or "").strip()
            item = (request.form.get("item") or "").strip()
            title = (request.form.get("title") or "").strip()
            id_regex = (request.form.get("id_regex") or "").strip()
            download_url = (request.form.get("download_url") or "").strip()
            try:
                per_page = max(1, int(request.form.get("per_page") or "50"))
            except ValueError:
                per_page = 50
            if not (base and listing_url and item and title and id_regex and download_url):
                return redirect(f"{PREFIX}/sites/?err=Fill+required+fields+or+provide+raw+JSON", code=303)
            site = {
                "id": key,
                "label": label,
                "base": base,
                "listing_url": listing_url,
                "per_page": per_page,
                "merge_pages": 1,
                "item": item,
                "title": title,
                "id_regex": id_regex,
                "download_url": download_url,
                "torrent_magic": "d",
            }
        custom = load_custom_sites()
        custom[key] = site
        save_custom_sites(custom)
        reload_sites()
        return redirect(f"{PREFIX}/sites/?msg=Saved+site+{key}", code=303)

    @app.route(f"{PREFIX}/sites/delete/", methods=["POST"])
    def sites_delete():
        key = (request.form.get("key") or "").strip().lower()
        custom = load_custom_sites()
        if key not in custom:
            return redirect(f"{PREFIX}/sites/?err=Site+is+not+a+custom+entry", code=303)
        custom.pop(key)
        save_custom_sites(custom)
        reload_sites()
        return redirect(f"{PREFIX}/sites/?msg=Deleted+site+{key}", code=303)
