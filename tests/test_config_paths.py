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


def test_legacy_volume_with_db_under_covers_is_kept(tmp_path):
    data = tmp_path / "data"
    (data / "covers").mkdir(parents=True)
    (data / "covers" / "bridge.sqlite3").write_bytes(b"old-db")
    covers = str(data / "covers")
    assert _config_paths(tmp_path, {"DATA_DIR": str(data)}) == (covers, covers)
