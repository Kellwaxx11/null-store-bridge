"""Browser settings page: every bridge environment variable, editable.

Values saved here are stored as overrides in runtime-settings.json in
the data volume (see runtime_settings.py for precedence). Only fields
the user actually changed are written, so untouched variables keep
following .env. The page also carries the covers/titles cache buttons.
"""

import os
from html import escape
from urllib.parse import urlencode

from flask import abort, redirect, request

from . import catalog
from . import config as config_mod
from . import core
from . import media
from . import official_names
from . import runtime_settings
from .core import PREFIX, SITES, load_index, load_meta, store
from .views import page_html

_CACHE_ACTIONS = {"clear-covers", "update-covers", "clear-titles", "update-titles"}


def _default_value(spec):
    key = spec["name"]
    if key in ("COVER_DIR", "DATA_DIR"):
        return getattr(config_mod, key)
    if key == "CUSTOM_SITES_FILE":
        return runtime_settings.get_str(
            key, os.path.join(config_mod.DATA_DIR, "_sites.json"))
    return spec.get("default", "")


def _effective(spec):
    key = spec["name"]
    default = _default_value(spec)
    value, source = runtime_settings.raw_value(key, default)
    return value, source


def _default_text(spec):
    if spec["name"] in ("COVER_DIR", "DATA_DIR"):
        return str(getattr(config_mod, spec["name"]))
    if spec["name"] == "CUSTOM_SITES_FILE":
        return spec.get("default_label") or "<DATA_DIR>/_sites.json"
    value = spec.get("default", "")
    return value if value != "" else "(empty)"


def _field_html(spec):
    key = spec["name"]
    kind = spec.get("kind", "text")
    editable = spec.get("editable", True)
    value, source = _effective(spec)
    field_id = f"set_{key}"
    badges = ""
    if spec.get("restart"):
        badges += ' <span class="set-badge">restart</span>'
    if not editable:
        badges += ' <span class="set-badge">read-only</span>'
    if kind == "bool":
        on = runtime_settings.get_bool(key, spec.get("default") == "1")
        control = (
            f'<select id="{field_id}" name="{key}">'
            f'<option value="1"{" selected" if on else ""}>1 - Enabled</option>'
            f'<option value="0"{" selected" if not on else ""}>0 - Disabled</option>'
            "</select>"
        )
    elif kind == "select":
        options = "".join(
            f'<option value="{escape(choice, quote=True)}"'
            f'{" selected" if choice == value or choice == str(value).upper() else ""}>'
            f"{escape(choice)}</option>"
            for choice in spec.get("choices") or []
        )
        control = f'<select id="{field_id}" name="{key}">{options}</select>'
    elif kind == "password":
        configured = bool(value)
        placeholder = ("Configured - leave blank to keep" if configured else "Not set")
        control = (
            f'<input id="{field_id}" name="{key}" type="password" value="" '
            f'placeholder="{escape(placeholder, quote=True)}" autocomplete="off">'
        )
        if configured:
            control += (
                f'<label class="set-clear"><input type="checkbox" '
                f'name="clear_{key}" value="1"> Clear saved secret</label>'
            )
    else:
        input_type = "number" if kind in ("int", "float") else "text"
        step = ' step="any"' if kind == "float" else ""
        input_mode = ' inputmode="decimal"' if kind == "float" else ""
        disabled = "" if editable else " disabled"
        control = (
            f'<input id="{field_id}" name="{key}" type="{input_type}"{step}{input_mode} '
            f'value="{escape(str(value), quote=True)}"{disabled}>'
        )
    return (
        f'<div class="set-field"><label for="{field_id}"><code>{escape(key)}</code>{badges}</label>'
        f"{control}"
        f'<p class="set-help">{escape(spec.get("description", ""))}</p>'
        f'<p class="set-meta">Default: <code>{escape(_default_text(spec))}</code> · '
        f'Current source: {escape(runtime_settings.source_label(source))}</p></div>'
    )


def _queue_all(kind):
    total = 0
    for name in list(SITES):
        if kind == "official":
            meta = load_meta(name)
            ids = [iid for iid, row in meta.items() if (row or {}).get("cusa")]
        else:
            ids = list(load_index(name))
        total += store.enqueue_many(name, ids, kind)
    return total


def _redirect(msg=None, err=None):
    params = {}
    if msg:
        params["msg"] = msg
    if err:
        params["err"] = err
    suffix = ("?" + urlencode(params)) if params else ""
    return redirect(f"{PREFIX}/settings/{suffix}", code=303)


def register_settings_admin(app):
    @app.route(f"{PREFIX}/settings/")
    def settings_page():
        msg = (request.args.get("msg") or "").strip()
        err = (request.args.get("err") or "").strip()
        notice = ""
        if msg:
            notice += f'<p class="set-notice ok">{escape(msg)}</p>'
        if err:
            notice += f'<p class="set-notice error">{escape(err)}</p>'

        groups = []
        seen = set()
        for spec in runtime_settings.SPECS:
            group = spec.get("group", "General")
            if group not in seen:
                seen.add(group)
                groups.append(group)
        sections = []
        for group in groups:
            fields = "".join(
                _field_html(spec) for spec in runtime_settings.SPECS
                if spec.get("group", "General") == group
            )
            sections.append(f"<h2>{escape(group)}</h2><div class=\"set-grid\">{fields}</div>")

        def cache_form(action, label, confirm_text, danger=False):
            cls = "set-danger-btn" if danger else "set-btn"
            return (
                f'<form method="post" action="{PREFIX}/settings/cache/{action}/" '
                f'onsubmit="return confirm(\'{escape(confirm_text, quote=True)}\')">'
                f'<input type="hidden" name="confirm" value="1">'
                f'<button type="submit" class="{cls}">{escape(label)}</button></form>'
            )

        cache_body = (
            "<h2>Caches</h2>"
            '<p class="info">Covers are re-downloaded/re-checked by the background worker '
            "afterwards (a few jobs per poll); titles are re-resolved from orbispatches/Sony "
            "by title ID. Clearing removes the cached files first; updating keeps what is on "
            "screen and only forces the background re-check.</p>"
            '<div class="set-cache-grid">'
            + cache_form(
                "clear-covers", "Clear covers cache",
                "Delete all cached cover images and re-download them in the background?", True)
            + cache_form(
                "update-covers", "Update covers cache",
                "Keep current images but re-check every game for official/newer art in the background?")
            + cache_form(
                "clear-titles", "Clear titles cache",
                "Delete all cached official names and re-resolve them in the background?", True)
            + cache_form(
                "update-titles", "Update titles cache",
                "Keep current titles but re-resolve every game name in the background?")
            + "</div>"
        )

        body = (
            '<main style="max-width:1100px;margin:0 auto">'
            "<h1>Settings</h1>"
            f"{notice}"
            '<p class="info">Every environment variable of the bridge, with its built-in '
            "default. Saving writes an override to <code>runtime-settings.json</code> in the "
            "data volume (only for fields you changed), so it survives container rebuilds and "
            "also reaches the refresh worker. Clearing a numeric field removes its override. "
            "Precedence: this page &gt; <code>.env</code> &gt; "
            "built-in default. Most changes apply immediately; fields marked "
            "<b>restart</b> need a container restart. There is no login: keep this page on a "
            "trusted LAN.</p>"
            f"{cache_body}"
            f'<form method="post" action="{PREFIX}/settings/save/">' 
            + "".join(sections)
            + '<div class="toolbar"><button type="submit" class="set-btn">Save settings</button>'
            f'<a class="tab" href="{PREFIX}/settings/reset-info/">How saving works</a></div>'
            "</form>"
            '<h2>Remove browser overrides</h2>'
            '<p class="info">Delete every override saved from this page; all values fall back '
            "to <code>.env</code> / container env, then built-in defaults.</p>"
            f'<form method="post" action="{PREFIX}/settings/reset/" '
            'onsubmit="return confirm(\'Remove all browser-saved overrides?\')">'
            '<button type="submit" class="set-danger-btn">Remove all overrides</button></form>'
            "</main>"
        )
        return page_html(body, "Settings")

    @app.route(f"{PREFIX}/settings/save/", methods=["POST"])
    def settings_save():
        overrides = runtime_settings.load_overrides()
        new_overrides = dict(overrides)
        changed = []
        errors = []
        for spec in runtime_settings.SPECS:
            if not spec.get("editable", True):
                continue
            key = spec["name"]
            kind = spec.get("kind", "text")
            effective, _source = _effective(spec)
            if kind == "password":
                if request.form.get(f"clear_{key}") == "1":
                    desired = ""
                else:
                    desired = request.form.get(key) or ""
                    if desired == "":
                        continue  # blank keeps the current secret
                if desired != effective:
                    new_overrides[key] = desired
                    changed.append(key)
                continue
            raw = request.form.get(key, "")
            if kind in ("int", "float") and not str(raw).strip():
                # Clearing a numeric field removes its browser override.
                if key in new_overrides:
                    del new_overrides[key]
                    changed.append(key)
                continue
            try:
                canonical = runtime_settings.validate_value(spec, raw)
            except ValueError as exc:
                errors.append(f"{key}: {exc}")
                continue
            if key in ("SITES_FILE", "CUSTOM_SITES_FILE") and canonical == "":
                if key in new_overrides:
                    del new_overrides[key]
                    changed.append(key)
                continue
            try:
                current = runtime_settings.validate_value(spec, effective)
            except ValueError:
                current = None
                if kind == "select" and str(effective).upper() in (spec.get("choices") or []):
                    current = str(effective).upper()
                elif kind == "bool":
                    current = runtime_settings.format_value(
                        spec, runtime_settings.get_bool(key, spec.get("default") == "1"))
            if canonical != current:
                new_overrides[key] = canonical
                changed.append(key)
        if errors:
            return _redirect(err="Not saved - " + "; ".join(errors))
        if new_overrides != overrides:
            runtime_settings.save_overrides(new_overrides)
        site_keys = {"SITES_FILE", "CUSTOM_SITES_FILE"}
        if site_keys & set(changed):
            try:
                core.reload_sites()
            except Exception as exc:
                return _redirect(err=f"Saved, but reloading sites failed: {exc}")
        restart = [k for k in changed if runtime_settings.SPEC_BY_NAME.get(k, {}).get("restart")]
        msg = "Settings saved."
        if changed:
            msg += " Changed: " + ", ".join(changed) + "."
        else:
            msg += " No fields were changed."
        if restart:
            msg += " Restart required for: " + ", ".join(restart) + "."
        return _redirect(msg=msg)

    @app.route(f"{PREFIX}/settings/reset/", methods=["POST"])
    def settings_reset():
        runtime_settings.clear_overrides()
        try:
            core.reload_sites()
        except Exception:
            pass
        return _redirect(msg="Browser overrides removed; values now follow .env / defaults.")

    @app.route(f"{PREFIX}/settings/cache/<action>/", methods=["POST"])
    def settings_cache(action):
        if action not in _CACHE_ACTIONS:
            abort(404)
        if request.form.get("confirm") != "1":
            return _redirect(err="Cache action not confirmed.")
        try:
            if action == "clear-covers":
                topics_removed, official_removed = media.clear_cover_cache()
                queued = _queue_all("cover")
                msg = (f"Cleared covers cache ({topics_removed} topic files, "
                       f"{official_removed} official files). Queued cover jobs for {queued} games.")
            elif action == "update-covers":
                removed = media.clear_official_cover_cache()
                queued = _queue_all("cover")
                msg = (f"Update queued: removed {removed} cached official icons/marks "
                       f"(current images kept) and queued cover jobs for {queued} games.")
            elif action == "clear-titles":
                files = official_names.clear_name_cache()
                cleared = store.clear_official_names()
                catalog.invalidate_group_cache()
                queued = _queue_all("official")
                msg = (f"Cleared titles cache ({files} name files, {cleared} stored names). "
                       f"Queued name jobs for {queued} games.")
            else:  # update-titles
                files = official_names.clear_name_cache()
                catalog.invalidate_group_cache()
                queued = _queue_all("official")
                msg = (f"Update queued: removed {files} cached name files "
                       f"(current titles kept) and queued name jobs for {queued} games.")
        except Exception as exc:
            return _redirect(err=f"Cache action failed: {exc}")
        return _redirect(msg=msg)

    @app.route(f"{PREFIX}/settings/reset-info/")
    def settings_reset_info():
        body = (
            '<main style="max-width:760px;margin:0 auto"><h1>How saving works</h1>'
            '<p class="info">Saving writes only the fields you changed to '
            '<code>runtime-settings.json</code> in the data volume. Effective precedence is '
            'this page, then <code>.env</code>/container env, then the built-in default shown '
            'at each field. Clearing a numeric field removes its override. Secret fields are '
            'never shown back; leave one blank to keep the current value or tick '
            '<i>Clear saved secret</i> to unset it.</p>'
            '<p class="info">Restart-marked fields (<code>DATA_DIR</code>/<code>COVER_DIR</code>, '
            '<code>GUNICORN_CMD_ARGS</code>) are read when the container starts. '
            '<code>DATA_DIR</code>/<code>COVER_DIR</code> are read-only here because they select the volume itself; '
            'change it in <code>.env</code> together with the compose volume mapping.</p>'
            f'<p><a href="{PREFIX}/settings/">&larr; Back to settings</a></p></main>'
        )
        return page_html(body, "Settings info")
