"""With a single source, /games/ forwards to that source's page."""

import re
from urllib.parse import urlencode

from flask import redirect, request

from . import core
from .core import PREFIX


def register_unify(app):
    prefix = re.escape(PREFIX)

    @app.before_request
    def single_source_redirect():
        sites = core.SITES
        if len(sites) != 1:
            return None
        only = next(iter(sites))
        pairs = [(k, v) for k, v in request.args.items(multi=True) if k != "source"]
        qs = ("?" + urlencode(pairs)) if pairs else ""
        path = request.path
        if re.fullmatch(prefix + r"/games/?", path):
            return redirect(f"{PREFIX}/{only}/games/{qs}", code=302)
        m = re.fullmatch(prefix + r"/games/page/(\d+)/?", path)
        if m:
            return redirect(f"{PREFIX}/{only}/games/page/{m.group(1)}/{qs}", code=302)
        return None
