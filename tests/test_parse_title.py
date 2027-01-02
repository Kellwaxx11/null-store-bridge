from helpers import patch_everywhere
import os
from bs4 import BeautifulSoup

os.environ.setdefault("SECRET_PREFIX", "pytest")
os.environ.setdefault("COVER_DIR", "/tmp/null-store-parser-tests")

from src import app
from src.views import chips_for
from src.titles import lang_label
from src.titles import parse_title
from src.titles import unknown_tokens
from src import catalog
from src import core
from src import titles
from src import topics
from src import views


def test_dark_souls_parenthesized_version_and_pipe_separator():
    parsed = parse_title("[PS4] Dark Souls: Remastered [EUR|RUS] (1.03)")

    assert parsed["region"] == ["EUR"]
    assert parsed["lang_tokens"] == ["RUS"]
    assert parsed["version"] == "1.03"
    assert parsed["extra"] == ""
    assert [chip for chip in chips_for(parsed) if not chip[0]] == []


def test_nonpositive_rate_limit_is_unlimited():
    for limit in (0, -1):
        key = ("unlimited-test", limit)

        assert app.allowed(key, limit, 60) == (True, 0)
        assert key not in app.hits


def test_subnautica_title_still_parses_as_before():
    parsed = parse_title("[PS4] Subnautica [USA] [RUS+ENG] [1.22] [Repack]")

    assert parsed["name"] == "Subnautica"
    assert parsed["aliases"] == ["subnautica"]
    assert parsed["region"] == ["USA"]
    assert parsed["lang_tokens"] == ["RUS", "ENG"]
    assert parsed["version"] == "1.22"
    assert parsed["flags"] == ["Repack"]
    assert parsed["extra"] == ""


def test_square_bracket_version_takes_precedence():
    parsed = parse_title("[PS4] Game [1.22] (1.03)")

    assert parsed["version"] == "1.22"
    assert parsed["extra"] == "(1.03)"


def test_fullrus_language_label():
    parsed = parse_title("[PS4] Red Dead Redemption 2 [EUR] [FULLRUS] [1.32]")

    assert lang_label(parsed["lang_tokens"]) == "Full Russian"


def test_spaced_full_rus_language_label():
    assert lang_label(["FULL", "RUS"]) == "Full Russian"
    parsed = parse_title("[PS4] Game [FULL RUS]")
    assert parsed["lang_tokens"] == ["FULL", "RUS"]
    assert lang_label(parsed["lang_tokens"]) == "Full Russian"


def test_hyphenated_languages_and_xx_version():
    parsed = parse_title("[PS4] Game [RUS-ENG] [9.xx]")

    assert parsed["lang_tokens"] == ["RUS", "ENG"]
    assert parsed["version"] == "9.xx"
    assert parsed["notes"] == []


def test_ntsc_u_region_code_keeps_its_hyphen():
    assert parse_title("[PS4] Game [NTSC-U]")["region"] == ["NTSC-U"]


def test_configured_hyphenated_region_token(monkeypatch):
    patch_everywhere(monkeypatch, "REGION_ONLY", titles.REGION_ONLY | {"CUSTOM-REGION"})

    assert parse_title("[PS4] Game [CUSTOM-REGION]")["region"] == ["CUSTOM-REGION"]


def test_cards_hide_only_the_leading_playstation_tag():
    card = views.card_html(
        "games", "1", "[PS4 homebrew] PS4TORRENT Client", "1 MB", False
    )
    assert '<span class="card-title">PS4TORRENT Client</span>' in card

    card = views.card_html("games", "2", "[PS4] [PS5] Game", "1 MB", False)
    assert '<span class="card-title">[PS5] Game</span>' in card


def test_clean_card_exposes_release_metadata_and_size():
    parsed = parse_title("[PS4] Subnautica [USA] [RUS+ENG] [1.22]")

    card = views.clean_card("rt", "1", parsed, "2.67 GB", False)

    assert "Subnautica" in card
    assert "USA" in card
    assert "Russian + English" in card
    assert '<span class="card-version">1.22</span>' in card
    assert '<span class="card-size">2.67 GB</span>' in card
    # Big title first; region/language/version/size are pill facts/chips.
    assert card.index('class="card-title"') < card.index('class="card-fact"')
    assert 'class="card-fact">USA</span>' in card
    # Covers fit inside the card: square box (official PS4 icons are square)
    # with contain, so no source aspect ratio is cropped or overflows.
    assert ("article.card img{display:block;width:100%;max-width:100%;"
            "aspect-ratio:1/1;object-fit:contain") in views.CSS
    assert ".card-title{display:block;margin-top:8px;font-size:18px" in views.CSS
    assert ".chip{font-size:11px;background:#2b2b2b" in views.CSS
    assert "border-radius:999px" in views.CSS


def test_plain_games_page_exposes_release_metadata_and_size(monkeypatch):
    patch_everywhere(monkeypatch, "site_or_404", lambda _name: {"cover": False})
    patch_everywhere(monkeypatch, "listing",
        lambda *_args: [("12345", "[PS4] Hitman: Blood Money HD [USA] [RUS] [1.02]", "8.84 GB")],
    )
    patch_everywhere(monkeypatch, "load_meta", lambda _name: {"12345": {"cusa": ["CUSA13612"]}})

    response = app.app.test_client().get(f"{core.PREFIX}/rt/games/")

    assert response.status_code == 200
    assert b'data-nullstore-version="1.02"' in response.data
    assert b'data-nullstore-size="8.84 GB"' in response.data
    assert b'<span class="card-size">8.84 GB</span>' in response.data


def test_root_games_aggregates_sources_and_filters_by_source(monkeypatch):
    patch_everywhere(monkeypatch, "SITES", {
        "alpha": {"label": "Alpha", "cover": False},
        "beta": {"label": "Beta", "cover": False},
    })
    patch_everywhere(monkeypatch, "listing", lambda *_args, **_kwargs: [])
    patch_everywhere(monkeypatch, "load_index", lambda name: {
        "1": [f"[PS4] {name.title()} Game [USA] [1.01]", "2 GB"]
    })
    patch_everywhere(monkeypatch, "load_meta", lambda _name: {})

    client = app.app.test_client()
    all_response = client.get("/games/")
    alpha_response = client.get("/games/?source=alpha")

    assert all_response.status_code == 200
    assert b"Alpha Game" in all_response.data
    assert b"Beta Game" in all_response.data
    assert b"All sources" in all_response.data
    assert alpha_response.status_code == 200
    assert b"Alpha Game" in alpha_response.data
    assert b"Beta Game" not in alpha_response.data
    assert b'data-nullstore-version="1.01"' in alpha_response.data


def test_ensure_meta_backfills_descriptions_for_old_records(monkeypatch):
    saved = {"123": {"fields": {"Release year": "2014"}}}
    site = {
        "base": "https://example.invalid/forum",
        "topic": {"url": "{base}/viewtopic.php?t={id}", "title": "h1", "post_body": ".post_body"},
    }
    patch_everywhere(monkeypatch, "load_meta", lambda _name: saved)
    patch_everywhere(monkeypatch, "get_meta", lambda _name, iid: saved.get(iid))
    patch_everywhere(monkeypatch, "topic_page",
        lambda *_args: '<h1>Game</h1><div class="post_body">Год выпуска: 2014<br>Описание: Старая история.<hr></div>',
    )
    patch_everywhere(monkeypatch, "save_meta",
        lambda _name, _iid, fields, flush=True, desc=None, topic_title=None: saved.__setitem__(
            "123",
            {
                "fields": {label: value for label, value in fields},
                "description": desc,
                "topic_title": topic_title,
            },
        ),
    )

    result = topics.ensure_meta("rt", site, "123", flush=False)

    assert result["description"] == "Старая история."
    assert result["topic_title"] == "Game"


def test_post_parser_uses_site_specific_labels():
    soup = BeautifulSoup(
        '<div class="entry">Year published: 2031<br>Summary: A generic source description.<hr></div>',
        "html.parser",
    )

    fields, description = topics.parse_post(
        soup, ".entry", {"year published": "Release year", "summary": "Description"}
    )

    assert fields == [("Year published", "2031")]
    assert description == "A generic source description."


def test_topic_page_contains_translated_values_in_initial_html(monkeypatch):
    monkeypatch.setenv("TRANSLATE_URL", "https://translation.invalid")
    patch_everywhere(monkeypatch, "site_or_404", lambda _name: {})
    patch_everywhere(monkeypatch, "topic_info",
        lambda _name, _site, _iid, **_kwargs: {
            "title": "Game",
            "fields": [
                ("Регион игры", "Россия"),
                ("Язык интерфейса", "Текст и Звук"),
            ],
            "desc": "Русское описание",
        },
    )
    patch_everywhere(monkeypatch, "mt",
        lambda text, *_args: {
            "Русское описание": "Translated description",
            "Россия": "Russia",
        }.get(text),
    )

    response = app.app.test_client().get(f"{core.PREFIX}/rt/t/123/")

    assert response.status_code == 200
    assert b"<td>Game region</td><td data-i=\"0\">Russia</td>" in response.data
    assert b"<td>Interface language</td><td data-i=\"1\">Text and audio</td>" in response.data
    assert b'<div id="desc" class="desc">Translated description</div>' in response.data


def test_browse_is_gone_and_games_page_is_the_browser_page(monkeypatch):
    pages = []
    patch_everywhere(monkeypatch, "site_or_404", lambda _name: {"cover": False})
    patch_everywhere(monkeypatch, "load_index", lambda _name: {})
    patch_everywhere(monkeypatch, "load_meta", lambda _name: {})
    patch_everywhere(monkeypatch, "get_groups", lambda _name: ([], {}, {}))
    patch_everywhere(
        monkeypatch,
        "listing",
        lambda *args, **kwargs: pages.append(args[-1] if args else kwargs.get("page")) or [],
    )

    client = app.app.test_client()
    redirect = client.get(f"{core.PREFIX}/rt/browse/?q=gran")
    plain = client.get(f"{core.PREFIX}/rt/games/")
    second = client.get(f"{core.PREFIX}/rt/games/page/2/")

    assert redirect.status_code == 404
    assert plain.status_code == 200
    assert b'name="q"' in plain.data
    assert second.status_code == 200
    assert pages[-1] == 2


def test_multiword_flag_override_and_cached_parse_refresh(monkeypatch, tmp_path):
    for name in (
        "REGION_ONLY",
        "LANG_NAMES",
        "LANG_RE",
        "FLAG_RE",
        "TAG_PHRASE_RE",
        "TAG_OVERRIDE_PHRASES",
        "EDITION_RES",
        "IGNORE",
    ):
        monkeypatch.setattr(titles, name, getattr(titles, name))
    patch_everywhere(monkeypatch, "COVER_DIR", str(tmp_path))
    patch_everywhere(monkeypatch, "PATTERNS_PATH", str(tmp_path / "_patterns.json"))
    patch_everywhere(monkeypatch, "site_or_404", lambda _name: {})
    patch_everywhere(monkeypatch, "load_index", lambda _name: {})
    patch_everywhere(monkeypatch, "get_groups", lambda _name: ([], {}, {}))
    patch_everywhere(monkeypatch, "GROUP_CACHE", {"stale": (None, None)})
    patch_everywhere(monkeypatch, "LAST_UNKNOWN", {"game": {"DEBUG MENU"}})
    titles.save_patterns({"flags": []})

    client = app.app.test_client()
    page = client.get(f"{core.PREFIX}/games/check/")
    assert page.status_code == 200
    assert b'id="manual-token"' in page.data
    assert b'value="region"' in page.data
    assert b'value="language"' in page.data
    assert b'value="flag"' in page.data
    assert b'value="ignore"' in page.data
    assert b"Refresh parser" in page.data

    response = client.post(
        f"{core.PREFIX}/games/check/apply/",
        data={"kind": "flag", "token": "Debug Menu"},
    )

    assert response.status_code == 303
    assert catalog.GROUP_CACHE == {}
    assert catalog.LAST_UNKNOWN == {}
    parsed = parse_title(
        "[PS4] Gran Turismo Sport [USA] [Multi+RUS] [1.69] [Debug Menu]"
    )
    assert parsed["flags"] == ["Debug Menu"]
    assert not unknown_tokens({"game": parsed})[0]
    assert parse_title(
        "[PS4] Gran Turismo Sport [USA] [DEBUG MENU]"
    )["flags"] == ["Debug Menu"]

    titles.save_patterns({"flags": []})
    patch_everywhere(monkeypatch, "GROUP_CACHE", {"stale": (None, None)})
    patch_everywhere(monkeypatch, "LAST_UNKNOWN", {"game": {"DEBUG MENU"}})
    response = client.post(f"{core.PREFIX}/games/check/refresh/")

    assert response.status_code == 303
    assert catalog.GROUP_CACHE == {}
    assert catalog.LAST_UNKNOWN == {}
    parsed = parse_title(
        "[PS4] Gran Turismo Sport [USA] [Multi+RUS] [1.69] [Debug Menu]"
    )
    assert parsed["flags"] == []
    assert set(unknown_tokens({"game": parsed})[0]) == {"DEBUG", "MENU"}
