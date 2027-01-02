import sys

PROJECT = ("app", "core", "catalog", "media", "topics", "titles", "views",
           "config", "settings_admin", "official_names")


def patch_everywhere(monkeypatch, name, value):
    for mod_name in PROJECT:
        mod = sys.modules.get(mod_name)
        if mod is not None and hasattr(mod, name):
            monkeypatch.setattr(mod, name, value)
