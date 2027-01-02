import sys

PROJECT = ("src.app", "src.core", "src.catalog", "src.media", "src.topics",
           "src.titles", "src.views", "src.config", "src.settings_admin",
           "src.official_names")


def patch_everywhere(monkeypatch, name, value):
    for mod_name in PROJECT:
        mod = sys.modules.get(mod_name)
        if mod is not None and hasattr(mod, name):
            monkeypatch.setattr(mod, name, value)
    if name == "COVER_DIR":
        # Legacy explicit-COVER_DIR layout: DATA_DIR follows COVER_DIR.
        for mod_name in PROJECT:
            mod = sys.modules.get(mod_name)
            if mod is not None and hasattr(mod, "DATA_DIR"):
                monkeypatch.setattr(mod, "DATA_DIR", value)
