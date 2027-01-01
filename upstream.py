"""Generic upstream HTTP client for configured catalog sites.

All built-in sources are public and need no login or cookies; this client only
applies polite concurrency limits and an optional per-site User-Agent override.
"""

import logging
import os
import threading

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
        if ua_env and os.environ.get(ua_env):
            headers["User-Agent"] = os.environ[ua_env]
        if referer:
            headers["Referer"] = referer
        if extra:
            headers.update(extra)
        return headers

    def _request(self, call, *args, **kwargs):
        try:
            with self.semaphore:
                return call(*args, **kwargs)
        except Exception as exc:
            raise UpstreamError(f"upstream request failed: {type(exc).__name__}") from exc

    def fetch(self, site, url, referer=None, headers=None):
        request_headers = self._headers(site, referer, headers)
        response = self._request(
            cr.get, url, headers=request_headers, impersonate=site.get("impersonate", "chrome"), timeout=15
        )
        if response.status_code != 200:
            raise UpstreamError(f"upstream returned {response.status_code}")
        return response
