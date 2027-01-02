"""Generic upstream HTTP client for configured catalog sites.

Built-in sources are public and need no account login. The only credential a
site may optionally configure is an anti-bot clearance cookie (for example
Cloudflare's ``cf_clearance``) supplied through an environment variable, for
networks where anonymous requests are challenged with HTTP 403.
"""

import logging
import threading

from . import runtime_settings
from curl_cffi import requests as cr

LOG = logging.getLogger("null_store.upstream")


class UpstreamError(RuntimeError):
    pass


class UpstreamFetcher:
    def __init__(self, max_concurrent=2):
        self.semaphore = threading.Semaphore(max(1, int(max_concurrent)))

    @staticmethod
    def _headers(site, referer=None, extra=None):
        headers = {"Accept-Language": site.get("accept_language", "en-US,en;q=0.9")}
        ua_env = site.get("user_agent_env")
        ua = runtime_settings.get_str(ua_env, "") if ua_env else ""
        if ua:
            headers["User-Agent"] = ua
        if referer:
            headers["Referer"] = referer
        if extra:
            headers.update(extra)
        return headers

    @staticmethod
    def _cookie_header(site):
        values = []
        for cookie_name, env_name in (site.get("cookies") or {}).items():
            value = runtime_settings.get_str(env_name, "") if env_name else ""
            if value:
                values.append(f"{cookie_name}={value}")
        return "; ".join(values)

    def _request(self, call, *args, **kwargs):
        try:
            with self.semaphore:
                return call(*args, **kwargs)
        except Exception as exc:
            raise UpstreamError(f"upstream request failed: {type(exc).__name__}") from exc

    def fetch(self, site, url, referer=None, headers=None):
        request_headers = self._headers(site, referer, headers)
        cookie = self._cookie_header(site)
        if cookie:
            request_headers["Cookie"] = cookie
        impersonate = (
            runtime_settings.get_str(site.get("impersonate_env") or "", "")
            or site.get("impersonate", "chrome")
        )
        response = self._request(
            cr.get, url, headers=request_headers, impersonate=impersonate, timeout=15
        )
        if response.status_code != 200:
            raise UpstreamError(f"upstream returned {response.status_code}")
        return response
