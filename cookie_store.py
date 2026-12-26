"""Persist manually supplied upstream cookies without exposing them in logs."""

import json
import os
import re
import threading
import time

_LOCK = threading.Lock()
_KEYS = {"cf_clearance": "RT_CF_CLEARANCE", "bb_session": "RT_BB_SESSION"}


def load_cookie_file(path):
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cookies(values, cookie_path, env_path=""):
    clean = {}
    for name in _KEYS:
        value = values.get(name, "")
        if not isinstance(value, str) or "\r" in value or "\n" in value or len(value) > 4096:
            raise ValueError(f"Invalid {name} cookie value")
        if not value:
            raise ValueError(f"The {name} cookie is required")
        clean[name] = value.strip()
        if not clean[name]:
            raise ValueError(f"The {name} cookie is required")

    os.makedirs(os.path.dirname(cookie_path) or ".", exist_ok=True)
    saved_at = time.time()
    with _LOCK:
        temporary = cookie_path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump({"cookies": clean, "saved_at": saved_at}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, cookie_path)
        if env_path:
            update_env_file(env_path, {_KEYS[name]: value for name, value in clean.items()})
    return saved_at


def update_env_file(path, replacements):
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.readlines()
    except FileNotFoundError:
        lines = []

    found = set()
    output = []
    for line in lines:
        match = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        key = match.group(1) if match else ""
        if key in replacements:
            if key not in found:
                output.append(f"{key}={replacements[key]}\n")
                found.add(key)
        else:
            output.append(line)
    for key, value in replacements.items():
        if key not in found:
            output.append(f"{key}={value}\n")

    # This file is a bind mount in Compose, so replace its contents in place.
    with open(path, "w", encoding="utf-8") as handle:
        handle.writelines(output)
        handle.flush()
        os.fsync(handle.fileno())
