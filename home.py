"""Landing page: every source and every page that can be opened in a browser."""

import time
from html import escape

from core import PREFIX, SITES, load_index, store
from views import page_html


def _ago(ts):
    if not ts:
        return "never"
    secs = max(0, int(time.time() - float(ts)))
    if secs < 90:
        return "just now"
    if secs < 5400:
        return f"{secs // 60} min ago"
    if secs < 172800:
        return f"{secs // 3600} h ago"
    return f"{secs // 86400} days ago"


def _auth_text(site, state):
    if not site.get("cookies"):
        return "no login needed"
    ok = state.get("auth_ok")
    return "OK" if ok is True else ("needs attention" if ok is False else "not checked yet")


def _list(items):
    rows = "".join(
        f'<li style="margin:4px 0"><a href="{escape(href, quote=True)}"><code>{escape(href)}</code></a>'
        f' <span class="info">- {escape(text)}</span></li>'
        for href, text in items
    )
    return f'<ul style="list-style:none;padding:0;text-align:left">{rows}</ul>'


def register_home(app):
    @app.route(f"{PREFIX}/")
    def home():
        body = ['<main style="max-width:900px;margin:0 auto;text-align:left">',
                "<h1>NULL_store Bridge</h1>",
                '<p class="info">Everything below reads the same saved catalogue. '
                "<code>/games/</code> shows all sources together; <code>/&lt;source&gt;/games/</code> "
                "shows one source and is the address NULL_store uses.</p>"]
        for name, site in SITES.items():
            state = store.get_state(name)
            base = f"{PREFIX}/{name}"
            label = escape(site.get("label", name))
            body.append(f"<h2>{label} <span class=\"info\">({escape(name)})</span></h2>")
            body.append(
                f'<p class="info">{len(load_index(name))} games saved. '
                f'Newest page refreshed {_ago(state.get("latest_at"))}. '
                f'Archive scan is at page {int(state.get("deep_page", 2))}. '
                f'Login: {_auth_text(site, state)}. '
                f'<form method="post" action="{base}/refresh-now/" style="display:inline">'
                f'<button type="submit">Refresh now</button></form></p>'
            )
            body.append(_list([
                (f"{base}/games/", "the game list: newest first, with search, grid or list (NULL_store reads this too)"),
                (f"{base}/games/?group=1", "same page with releases of one game grouped"),
                (f"{base}/check/", "parser check: title tokens the parser does not recognise"),
            ]))
        body.append("<h2>All sources and system</h2>")
        body.append(_list([
            (f"{PREFIX}/games/", "all sources combined, with a source filter"),
            (f"{PREFIX}/games/?source=rt", "combined page limited to one source (smaller pages)"),
            (f"{PREFIX}/status/", "refresh status as JSON"),
            (f"{PREFIX}/health/", "health check"),
            (f"{PREFIX}/auth/", "RuTracker cookie settings"),
        ]))
        body.append("</main>")
        return page_html("".join(body), "NULL_store Bridge")
