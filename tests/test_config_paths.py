import os
import subprocess
import sys


def _config_paths(tmp_path, env_extra):
    env = dict(os.environ)
    env.pop("COVER_DIR", None)
    env.pop("DATA_DIR", None)
    env["PYTHONPATH"] = os.getcwd()
    env.update(env_extra)
    out = subprocess.run(
        [sys.executable, "-c",
         "import src.config as c; print(c.DATA_DIR); print(c.COVER_DIR)"],
        cwd=os.getcwd(), env=env, capture_output=True, text=True, timeout=30,
    )
    assert out.returncode == 0, out.stderr
    data_dir, cover_dir = out.stdout.strip().splitlines()
    return data_dir, cover_dir


def test_default_layout_is_data_dir_with_covers_subdir(tmp_path):
    data = str(tmp_path / "data")
    assert _config_paths(tmp_path, {"DATA_DIR": data}) == (data, os.path.join(data, "covers"))


def test_explicit_cover_dir_selects_legacy_single_root(tmp_path):
    legacy = str(tmp_path / "legacy")
    assert _config_paths(tmp_path, {"COVER_DIR": legacy}) == (legacy, legacy)


def _saved_custom_sites_path(tmp_path, env_extra):
    env = dict(os.environ)
    env.pop("COVER_DIR", None)
    env.pop("DATA_DIR", None)
    env["PYTHONPATH"] = os.getcwd()
    env.update(env_extra)
    out = subprocess.run(
        [sys.executable, "-c",
         "import src.core as c;"
         "print(c._custom_sites_file());"
         "c.save_custom_sites({'mysite': {'id': 'mysite'}})"],
        cwd=os.getcwd(), env=env, capture_output=True, text=True, timeout=30,
    )
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def test_custom_sites_saved_under_resolved_data_dir(tmp_path):
    data = tmp_path / "data"
    path = _saved_custom_sites_path(tmp_path, {"DATA_DIR": str(data)})
    assert path == str(data / "_sites.json")
    assert (data / "_sites.json").exists()


def test_custom_sites_saved_under_legacy_detected_data_dir(tmp_path):
    data = tmp_path / "data"
    (data / "covers").mkdir(parents=True)
    (data / "covers" / "bridge.sqlite3").write_bytes(b"")
    path = _saved_custom_sites_path(tmp_path, {"DATA_DIR": str(data)})
    assert path == str(data / "covers" / "_sites.json")
    assert (data / "covers" / "_sites.json").exists()


def test_legacy_cover_files_migrate_into_covers_dir(monkeypatch, tmp_path):
    from src import core

    data = tmp_path / "data"
    covers = data / "covers"
    covers.mkdir(parents=True)
    (data / "bridge.sqlite3").write_bytes(b"db")
    (data / "rt_111.jpg").write_bytes(b"stranded")
    (data / "rt_222.none").write_bytes(b"")
    (data / "rt_999.jpg.part").write_bytes(b"incomplete")
    official = data / "official-covers"
    official.mkdir()
    (official / "CUSA11111.webp").write_bytes(b"icon")
    (official / "CUSA22222.none").write_bytes(b"")
    # A fresh download already in covers/ wins over the stranded copy.
    (covers / "rt_111.jpg").write_bytes(b"fresh")
    (covers / "rt_333.jpg").write_bytes(b"newer")

    monkeypatch.setattr(core, "DATA_DIR", str(data))
    monkeypatch.setattr(core, "COVER_DIR", str(covers))
    monkeypatch.setattr(core, "SITES", {"rt": {}})

    assert core._migrate_legacy_covers() == 3
    assert (covers / "rt_111.jpg").read_bytes() == b"fresh"
    assert not (data / "rt_111.jpg").exists()
    assert (covers / "rt_222.none").exists()
    assert (covers / "rt_333.jpg").read_bytes() == b"newer"
    assert (data / "rt_999.jpg.part").exists()  # incomplete downloads stay put
    assert (covers / "official-covers" / "CUSA11111.webp").read_bytes() == b"icon"
    assert (covers / "official-covers" / "CUSA22222.none").exists()
    assert (data / "bridge.sqlite3").read_bytes() == b"db"
    assert core._migrate_legacy_covers() == 0  # idempotent


def test_legacy_volume_with_db_under_covers_is_kept(tmp_path):
    data = tmp_path / "data"
    (data / "covers").mkdir(parents=True)
    (data / "covers" / "bridge.sqlite3").write_bytes(b"old-db")
    covers = str(data / "covers")
    assert _config_paths(tmp_path, {"DATA_DIR": str(data)}) == (covers, covers)
