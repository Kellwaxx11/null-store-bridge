"""Top navigation bar shown on every HTML page."""

from html import escape

from flask import has_request_context, request

from core import PREFIX, SITES

STYLE = (
    "<style>"
    "nav.topbar{display:flex;flex-wrap:wrap;gap:6px 18px;align-items:center;"
    "max-width:1180px;margin:0 auto 14px;padding:10px 12px;background:#1c1c1c;"
    "border-radius:10px;font-size:14px}"
    "nav.topbar a{color:#7cf;padding:3px 8px;border-radius:999px;text-decoration:none}"
    "nav.topbar a.on{background:#2d6cdf;color:#fff}"
    "nav.topbar .brand{font-weight:700;color:#fff}"
    "nav.topbar .tb-group{display:flex;flex-wrap:wrap;gap:2px 4px;align-items:center;"
    "padding-left:14px;border-left:1px solid #333}"
    "nav.topbar .tb-site{color:#9ab;font-weight:600;margin-right:4px}"
    "nav.topbar .tb-right{margin-left:auto;display:flex;gap:4px}"
    "</style>"
)


def _link(href, label, active=False):
    cls = ' class="on"' if active else ""
    return f'<a href="{escape(href, quote=True)}"{cls}>{escape(label)}</a>'


def site_nav_html():
    path = request.path if has_request_context() else ""
    home = f"{PREFIX}/"
    parts = [
        '<span class="brand">NULL_store</span>',
        _link(home, "Home", path == home),
    ]
    if len(SITES) > 1:
        parts.append(_link(f"{PREFIX}/games/", "All games", path.startswith(f"{PREFIX}/games")))
    for name, site in SITES.items():
        base = f"{PREFIX}/{name}"
        parts.append(_link(f"{base}/games/?group=1", site.get("label", name), path.startswith(f"{base}/")))
    right = [
        _link(f"{PREFIX}/sites/", "Sites", path.startswith(f"{PREFIX}/sites")),
        _link(f"{PREFIX}/status/", "Status", path.startswith(f"{PREFIX}/status")),
    ]
    if any(site.get("cookies") for site in SITES.values()):
        right.append(_link(f"{PREFIX}/auth/", "Cookies", path.startswith(f"{PREFIX}/auth")))
    parts.append('<span class="tb-right">' + "".join(right) + "</span>")
    return STYLE + '<nav class="topbar">' + "".join(parts) + "</nav>"
