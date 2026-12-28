"""Generic upstream HTTP and form-login client for configured catalog sites."""

import logging
import json
import os
import threading
import time
from urllib.parse import urlencode, urlparse

from curl_cffi import requests as cr

LOG = logging.getLogger("null_store.upstream")


class UpstreamError(RuntimeError):
    pass


class _SessionState:
    def __init__(self, impersonate):
        self.session = cr.Session(impersonate=impersonate)
        self.lock = threading.Lock()
        self.valid_until = 0.0


class UpstreamFetcher:
    def __init__(self, max_concurrent=2):
        self.semaphore = threading.Semaphore(max(1, int(max_concurrent)))
        self.states = {}
        self.states_lock = threading.Lock()
        self._cookie_cache = (None, None, {})

    def _state(self, site):
        key = site.get("id") or site.get("base") or site.get("label", "site")
        with self.states_lock:
            if key not in self.states:
                self.states[key] = _SessionState(site.get("impersonate", "chrome"))
            return self.states[key]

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

    def _login(self, site, headers, state):
        login = site.get("login") or {}
        username = os.environ.get(login.get("username_env", ""))
        password = os.environ.get(login.get("password_env", ""))
        fields = login.get("fields") or {}
        if not username or not password or not fields:
            return False
        values = {key: str(value).format(username=username, password=password)
                  for key, value in fields.items()}
        encoding = login.get("encoding", "utf-8")
        payload = urlencode(values, encoding=encoding).encode("ascii")
        login_url = login.get("url", "{base}/login").format(base=site["base"])
        request_headers = dict(headers)
        request_headers["Content-Type"] = "application/x-www-form-urlencoded"
        request_headers["Referer"] = login_url
        cookie = self._cookie_header(site)
        if cookie:
            request_headers["Cookie"] = cookie
        if login.get("preflight", True):
            page = self._request(
                state.session.get, login_url, headers=request_headers, timeout=15
            )
            if page.status_code != 200:
                LOG.warning("login page returned HTTP %s for %s",
                            page.status_code, urlparse(site["base"]).netloc)
                state.valid_until = 0.0
                return False
        response = self._request(
            state.session.post, login_url, data=payload, headers=request_headers, timeout=15
        )
        success_cookie = login.get("success_cookie", "")
        has_session = not success_cookie or any(
            cookie.name == success_cookie for cookie in state.session.cookies.jar
        )
        if response.status_code == 200 and has_session:
            state.valid_until = time.time() + max(60, int(login.get("session_seconds", 1800)))
            LOG.info("account login succeeded for %s", urlparse(site["base"]).netloc)
            return True
        LOG.warning("account login did not establish a session for %s (HTTP %s)",
                    urlparse(site["base"]).netloc, response.status_code)
        state.valid_until = 0.0
        return False

    def _cookie_header(self, site):
        persisted = {}
        cookie_path = os.environ.get("COOKIE_SYNC_FILE", "/data/covers/_cookies.json")
        try:
            mtime = os.path.getmtime(cookie_path)
            cached_path, cached_mtime, cached_cookies = self._cookie_cache
            if cookie_path == cached_path and mtime == cached_mtime:
                persisted = cached_cookies
            else:
                with open(cookie_path, encoding="utf-8") as handle:
                    value = json.load(handle)
                if isinstance(value, dict) and isinstance(value.get("cookies"), dict):
                    persisted = value["cookies"]
                self._cookie_cache = (cookie_path, mtime, persisted)
        except (OSError, ValueError):
            self._cookie_cache = (None, None, {})
        values = []
        for cookie_name, env_name in (site.get("cookies") or {}).items():
            value = persisted.get(cookie_name) or os.environ.get(env_name)
            if value:
                values.append(f"{cookie_name}={value}")
        return "; ".join(values)

    def reset_sessions(self):
        with self.states_lock:
            states = list(self.states.values())
        for state in states:
            with state.lock:
                try:
                    state.session.cookies.clear()
                except Exception:
                    pass
                state.valid_until = 0.0

    def fetch(self, site, url, referer=None, headers=None):
        request_headers = self._headers(site, referer, headers)
        cookie = self._cookie_header(site)
        if cookie:
            request_headers["Cookie"] = cookie
        login = site.get("login") or {}
        username = os.environ.get(login.get("username_env", ""))
        password = os.environ.get(login.get("password_env", ""))
        if username and password and login.get("fields"):
            state = self._state(site)
            with state.lock:
                try:
                    for attempt in range(2):
                        if state.valid_until <= time.time() and not self._login(site, request_headers, state):
                            break
                        response = self._request(
                            state.session.get, url, headers=request_headers, timeout=15
                        )
                        if response.status_code == 200:
                            return response
                        state.valid_until = 0.0
                        if attempt:
                            LOG.warning("authenticated request returned HTTP %s from %s",
                                        response.status_code, urlparse(url).netloc)
                except UpstreamError as exc:
                    LOG.warning("account session failed for %s: %s; trying configured cookies",
                                urlparse(url).netloc, exc)

        if cookie:
            request_headers["Cookie"] = cookie
        response = self._request(
            cr.get, url, headers=request_headers, impersonate=site.get("impersonate", "chrome"), timeout=15
        )
        if response.status_code != 200:
            raise UpstreamError(f"upstream returned {response.status_code}")
        return response
