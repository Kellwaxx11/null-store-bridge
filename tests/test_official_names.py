import json
import os

os.environ.setdefault("COVER_DIR", "/tmp/null-store-official-tests")

from helpers import patch_everywhere
from src import official_names
from src import topics
from src import views
from src.storage import BridgeStore
from src.titles import build_groups, parse_title


def _orbis_page(title_id, name):
    return (f"<html><head><title>{title_id}: {name} | ORBISPatches.com</title>"
            "</head><body>x</body></html>")


def test_name_from_orbis_page_strips_site_suffix_and_trademarks():
    page = _orbis_page("CUSA24769", "Gran Turismo® 7")
    assert official_names.name_from_orbis_page(page, "CUSA24769") == "Gran Turismo 7"


def test_name_from_orbis_page_unescapes_and_requires_matching_title():
    page = _orbis_page("CUSA00001", "Tom &amp; Jerry")
    assert official_names.name_from_orbis_page(page, "CUSA00001") == "Tom & Jerry"
    assert official_names.name_from_orbis_page(page, "CUSA99999") == ""
    assert official_names.name_from_orbis_page("<html></html>", "CUSA00001") == ""


def test_clean_name_strips_platform_tails():
    assert official_names.clean_name("Romancing SaGa 2: Revenge of the Seven - PS4&PS5") == \
        "Romancing SaGa 2: Revenge of the Seven"
    assert official_names.clean_name("Some Game (PS4)") == "Some Game"
    assert official_names.clean_name("Some Game™") == "Some Game"
    # Short names keep their tail (the tail must not eat the name).
    assert official_names.clean_name("PS4") == "PS4"


def test_latin_name_rejects_other_scripts():
    assert official_names.latin_name("Pokémon™ Legends") is True
    assert official_names.latin_name("Игра") is False
    assert official_names.latin_name("") is False


def test_name_from_sony_container_uses_outer_name_only():
    doc = {"name": "Outer Game", "images": [],
           "media": {"name": "Inner Thing"}}
    assert official_names.name_from_sony_container(json.dumps(doc)) == "Outer Game"
    assert official_names.name_from_sony_container('{"name": "Игра"}') == ""
    assert official_names.name_from_sony_container("not json") == ""
    assert official_names.name_from_sony_container('{"images": []}') == ""


def _resolve_setup(monkeypatch, tmp_path):
    monkeypatch.setattr(official_names, "OFFICIAL_DIR", str(tmp_path / "official"))


def test_resolve_name_orbis_hit_caches_and_skips_sony(monkeypatch, tmp_path):
    _resolve_setup(monkeypatch, tmp_path)
    calls = []

    def fake(url):
        calls.append(url)
        return _orbis_page("CUSA53342", "Absolum")

    assert official_names.resolve_name("CUSA53342", fetch_text=fake) == "Absolum"
    assert calls == ["https://orbispatches.com/CUSA53342"]
    # Second resolve is served from the cache file.
    assert official_names.resolve_name("CUSA53342", fetch_text=fake) == "Absolum"
    assert len(calls) == 1


def test_resolve_name_falls_back_to_sony_store(monkeypatch, tmp_path):
    _resolve_setup(monkeypatch, tmp_path)
    calls = []

    def fake(url):
        calls.append(url)
        if "orbispatches" in url:
            return "<html><head><title>ORBISPatches.com</title></head></html>"
        return json.dumps({"name": "Sony Named Game", "images": []})

    assert official_names.resolve_name("CUSA00002", fetch_text=fake) == "Sony Named Game"
    assert calls[0] == "https://orbispatches.com/CUSA00002"
    assert calls[1].startswith(
        "https://store.playstation.com/store/api/chihiro/00_09_000/titlecontainer/GB/en/999/CUSA00002_00")


def test_resolve_name_caches_negative_only_when_a_source_answered(monkeypatch, tmp_path):
    _resolve_setup(monkeypatch, tmp_path)

    def answered(url):
        return "<html></html>" if "orbispatches" in url else "{}"

    assert official_names.resolve_name("CUSA00003", fetch_text=answered) == ""
    known, name = official_names.cached_name("CUSA00003")
    assert (known, name) == (True, "")

    def unreachable(_url):
        return None

    assert official_names.resolve_name("CUSA00004", fetch_text=unreachable) == ""
    known, _name = official_names.cached_name("CUSA00004")
    assert known is False


def test_resolve_for_tries_later_title_ids(monkeypatch, tmp_path):
    _resolve_setup(monkeypatch, tmp_path)
    official_names._store_name("CUSA00005", "")

    def fake(url):
        if "orbispatches" in url:
            return _orbis_page("CUSA00006", "Second Game")
        return "{}"

    assert official_names.resolve_for(["CUSA00005", "CUSA00006"], fetch_text=fake) == "Second Game"


def test_topics_resolve_official_name_stores_into_meta(monkeypatch, tmp_path):
    store = BridgeStore(str(tmp_path))
    patch_everywhere(monkeypatch, "store", store)
    _resolve_setup(monkeypatch, tmp_path)
    store.save_meta("rt", "333", {"Genre": "Action"}, ["CUSA53342"], "Desc", "Topic")

    def fake(url):
        return _orbis_page("CUSA53342", "Absolum") if "orbispatches" in url else "{}"

    monkeypatch.setattr(official_names, "_fetch_text", fake)

    assert topics.resolve_official_name("rt", "333") == "Absolum"
    meta = store.load_meta("rt")["333"]
    assert meta["official_name"] == "Absolum"
    assert meta["fields"] == {"Genre": "Action"}
    assert meta["description"] == "Desc"
    # Already stored: no second fetch needed.
    assert topics.resolve_official_name("rt", "333") == "Absolum"


def test_group_name_prefers_official_name():
    entries = {
        "1": ["[PS4] Gran Turismo Seven [USA] [1.71]", "108 GB", 0.0],
        "2": ["[PS4] Gran Turismo Seven [EUR] [1.01]", "100 GB", 0.0],
    }
    meta = {"1": {"cusa": ["CUSA24769"], "official_name": "Gran Turismo 7"}}
    groups, _parsed, _gmap = build_groups(entries, meta, [])
    assert len(groups) == 1
    assert groups[0]["name"] == "Gran Turismo 7"


def test_clean_card_uses_official_name_when_known():
    p = parse_title("[PS4] Gran Turismo Seven [USA] [Multi+Rus] [1.71]")
    card = views.clean_card("rt", "1", p, "108 GB", False,
                            source_meta={"cusa": ["CUSA24769"],
                                         "official_name": "Gran Turismo 7"})
    assert '<span class="card-title">Gran Turismo 7</span>' in card
    assert "Gran Turismo Seven" not in card

    plain = views.clean_card("rt", "1", p, "108 GB", False,
                             source_meta={"cusa": ["CUSA24769"]})
    assert '<span class="card-title">Gran Turismo Seven</span>' in plain


def test_parse_title_uses_official_name_for_name_and_alias():
    parsed = parse_title("[PS4] Pro Evolution Soccer 2020 [EUR] [Multi+RUS] [1.01]",
                         "eFootball PES 2020")
    assert parsed["name"] == "eFootball PES 2020"
    assert "efootball pes 2020" in parsed["aliases"]
    # Bracket facts still come from the raw release title.
    assert parsed["region"] == ["EUR"]
    assert parsed["version"] == "1.01"


def test_parse_title_official_name_supplies_missing_edition():
    parsed = parse_title("[PS4] Some Game [USA]", "Some Game Definitive Edition")
    assert parsed["name"] == "Some Game Definitive Edition"
    assert parsed["edition"] == "Definitive Edition"


def test_official_name_shouting_words_are_title_cased():
    page = _orbis_page("CUSA48975", "FREEDOM WARS Remastered")
    assert official_names.name_from_orbis_page(page, "CUSA48975") == "Freedom Wars Remastered"
    parsed = parse_title("[PS4] FREEDOM WARS Remastered [JPN] [1.09]",
                         "FREEDOM WARS Remastered")
    assert parsed["name"] == "Freedom Wars Remastered"
    # Acronyms and digit-led tokens keep their casing.
    assert parse_title("[PS4] NBA 2K14 [USA]", "NBA 2K14")["name"] == "NBA 2K14"


def test_build_groups_unions_by_official_name_alias():
    entries = {
        "1": ["[PS4] Pro Evolution Soccer 2020 [EUR] [1.01]", "30 GB", 0.0],
        "2": ["[PS4] eFootball PES 2020 [USA] [2.00]", "31 GB", 0.0],
    }
    meta = {
        "1": {"cusa": ["CUSA11111"], "official_name": "eFootball PES 2020"},
        "2": {"cusa": ["CUSA22222"], "official_name": "eFootball PES 2020"},
    }
    groups, parsed, _gmap = build_groups(entries, meta, [])
    assert len(groups) == 1
    assert groups[0]["name"] == "eFootball PES 2020"
    assert parsed["1"]["name"] == "eFootball PES 2020"
    assert set(groups[0]["members"]) == {"1", "2"}


GITHUB_TSV = (
    "titleId\tconceptId\tname\tcontentId\tregion\n"
    "CUSA00001_00\t1\tTHE PLAYROOM\tX\tIP\n"
    "CUSA00007_00\t2\tNBA 2K14\tX\tUP\n"
    "CUSA02010_00\t3\tDying Light\tX\tEP\n"
    "CUSA00003_00\t4\tDRIVECLUB™\tX\tEP\n"
    "CUSA00009_00\t5\tРусская Игра\tX\tEP\n"
)


def test_parse_github_tsv_maps_cusa_and_fixes_shouting():
    names = official_names.parse_github_tsv(GITHUB_TSV)
    assert names["CUSA00001"] == "The Playroom"
    assert names["CUSA00007"] == "NBA 2K14"
    assert names["CUSA02010"] == "Dying Light"
    assert names["CUSA00003"] == "Driveclub"
    assert "CUSA00009" not in names  # non-Latin names are skipped


def _write_github_cache(tmp_path, text=GITHUB_TSV, age_days=0):
    import os
    import time

    directory = tmp_path / "official"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / official_names.GITHUB_CACHE_NAME
    path.write_text(text, encoding="utf-8")
    if age_days:
        when = time.time() - age_days * 86400
        os.utime(path, (when, when))
    return path


def test_resolve_name_falls_back_to_github_list(monkeypatch, tmp_path):
    _resolve_setup(monkeypatch, tmp_path)
    calls = {"github": 0}

    def fake(url):
        if "orbispatches" in url:
            return "<html></html>"
        if "playstation" in url:
            return "{}"
        calls["github"] += 1
        return GITHUB_TSV

    assert official_names.resolve_name("CUSA00007", fetch_text=fake) == "NBA 2K14"
    assert calls["github"] == 1
    # The TSV is cached on disk: another title needs no second fetch.
    assert official_names.resolve_name("CUSA02010", fetch_text=fake) == "Dying Light"
    assert calls["github"] == 1


def test_resolve_name_github_unavailable_still_caches_negative(monkeypatch, tmp_path):
    _resolve_setup(monkeypatch, tmp_path)

    def fake(url):
        if "raw.githubusercontent" in url:
            return None
        return "<html></html>" if "orbispatches" in url else "{}"

    assert official_names.resolve_name("CUSA00001", fetch_text=fake) == ""
    assert official_names.cached_name("CUSA00001") == (True, "")


def test_resolve_name_stale_github_cache_is_refetched(monkeypatch, tmp_path):
    _resolve_setup(monkeypatch, tmp_path)
    _write_github_cache(tmp_path, age_days=8)
    calls = {"github": 0}

    def fake(url):
        if "orbispatches" in url:
            return "<html></html>"
        if "playstation" in url:
            return "{}"
        calls["github"] += 1
        return GITHUB_TSV

    assert official_names.resolve_name("CUSA00001", fetch_text=fake) == "The Playroom"
    assert calls["github"] == 1


def test_resolve_name_negative_cache_superseded_by_github_list(monkeypatch, tmp_path):
    _resolve_setup(monkeypatch, tmp_path)
    official_names._store_name("CUSA02010", "")
    _write_github_cache(tmp_path)

    def forbidden(_url):
        raise AssertionError("network must not be used")

    assert official_names.resolve_name("CUSA02010", fetch_text=forbidden) == "Dying Light"
    assert official_names.cached_name("CUSA02010") == (True, "Dying Light")
