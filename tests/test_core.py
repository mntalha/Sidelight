import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from sidelight.config import (
    _REPLACED_DEFAULT_PROMPTS,
    DEFAULT_SYSTEM_PROMPT,
    MemorySecretStore,
    PanelSettings,
    SecretStore,
    Settings,
    app_home,
    migrate_legacy_home,
)
from sidelight.geometry import Rect
from sidelight.llm.sse import iter_sse
from sidelight.platform.hotkeys import MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, HotkeyError, parse_hotkey


def test_rect_basics():
    r = Rect(10, 20, 100, 50)
    assert (r.right, r.bottom, r.center, r.area) == (110, 70, (60, 45), 5000)
    assert r.contains(10, 20) and not r.contains(110, 20)
    assert Rect.from_ltrb(1, 2, 4, 6) == Rect(1, 2, 3, 4)


def test_rect_intersection_and_boxes():
    a = Rect(0, 0, 100, 100)
    assert a.intersected(Rect(50, 50, 100, 100)) == Rect(50, 50, 50, 50)
    assert a.intersected(Rect(200, 200, 5, 5)) is None
    screen = Rect(0, 0, 1000, 800)
    assert screen.centered_box(10, 10, 200, 100) == Rect(0, 0, 200, 100)
    assert screen.centered_box(990, 790, 200, 100) == Rect(800, 700, 200, 100)
    assert screen.centered_box(500, 400, 5000, 5000) == screen


def test_settings_roundtrip(tmp_path):
    settings = Settings()
    settings.provider, settings.model = "openai", "gpt-4.1"
    settings.panel.width = 500
    settings.providers["openai"].models = ["a", "b"]
    path = tmp_path / "settings.json"
    settings.save(path)
    loaded = Settings.load(path)
    assert (loaded.provider, loaded.model, loaded.panel.width) == ("openai", "gpt-4.1", 500)
    assert loaded.providers["openai"].models == ["a", "b"]
    assert '"api_key":' not in path.read_text(encoding="utf-8")  # only the env-var *name* is stored


def test_settings_merge_ignores_bad_values():
    data = {
        "panel": {"width": "wide", "auto_hide": "yes", "idle_opacity": 1, "peek": 30.7},
        "hotkeys": {"toggle": 5, "point": "Ctrl+Alt+K"},
        "providers": {"mine": {"kind": "openai", "base_url": "http://x/v1", "models": ["m1", 2]}, "openai": "bad"},
        "unknown": 1,
    }
    settings = Settings.from_dict(data)
    assert settings.panel.width == PanelSettings().width
    assert settings.panel.auto_hide is True
    assert settings.panel.idle_opacity == 1.0 and settings.panel.peek == 30
    assert settings.hotkeys.toggle == "Ctrl+Alt+Space" and settings.hotkeys.point == "Ctrl+Alt+K"
    assert settings.providers["mine"].models == ["m1", "2"]
    assert settings.providers["openai"].base_url == "https://api.openai.com/v1"


def test_settings_load_missing_or_corrupt(tmp_path):
    assert Settings.load(tmp_path / "missing.json").provider == "demo"
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not json", encoding="utf-8")
    assert Settings.load(corrupt).provider == "demo"
    assert json.loads(json.dumps(Settings().to_dict()))["panel"]["peek"] == PanelSettings().peek


def test_active_provider_falls_back_to_demo():
    assert Settings(provider="removed").active_provider()[0] == "demo"


def test_memory_secret_store():
    store = MemorySecretStore({"a": "1"})
    store.set("b", "2")
    store.set("a", None)
    assert (store.get("a"), store.get("b")) == (None, "2")


# ---- carried over from the earlier name (GlanceAI) -----------------------------------------------------------------


def _data_folders_in(tmp_path, monkeypatch) -> Path:
    """Sidelight's data folder goes under ``tmp_path`` on every OS (%APPDATA% on Windows, the home folder elsewhere);
    returns the folder it's in."""
    monkeypatch.delenv("SIDELIGHT_HOME", raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))  # Path.home() on a Mac and Linux (Windows reads USERPROFILE)
    parent = app_home().parent
    assert tmp_path in parent.parents or parent == tmp_path
    parent.mkdir(parents=True, exist_ok=True)
    return parent


def test_the_old_settings_folder_is_taken_over_once(tmp_path, monkeypatch):
    folders = _data_folders_in(tmp_path, monkeypatch)
    old = folders / "GlanceAI"
    (old / "logs").mkdir(parents=True)
    (old / "settings.json").write_text('{"provider": "copilot", "model": "claude-opus-5.5"}', encoding="utf-8")
    assert migrate_legacy_home() == old
    assert not old.exists() and (folders / "Sidelight" / "logs").is_dir()
    assert (Settings.load().provider, Settings.load().model) == ("copilot", "claude-opus-5.5")
    old.mkdir()
    assert migrate_legacy_home() is None and old.exists()  # once Sidelight has its own settings, it keeps them


def test_the_old_settings_come_over_even_if_something_made_the_folder_first(tmp_path, monkeypatch):
    folders = _data_folders_in(tmp_path, monkeypatch)
    old = folders / "GlanceAI"
    old.mkdir()
    (old / "settings.json").write_text('{"provider": "copilot"}', encoding="utf-8")
    (folders / "Sidelight" / "cache").mkdir(parents=True)  # e.g. an icon cache, before the first start
    assert migrate_legacy_home() == old
    assert not old.exists() and Settings.load().provider == "copilot" and (folders / "Sidelight" / "cache").is_dir()


@pytest.mark.skipif(sys.platform != "darwin", reason="the Mac's folder for app data")
def test_a_mac_keeps_its_data_in_application_support_and_brings_over_the_config_folder(tmp_path, monkeypatch):
    folders = _data_folders_in(tmp_path, monkeypatch)
    assert folders == tmp_path / "Library" / "Application Support"
    old = tmp_path / ".config" / "Sidelight"
    (old / "history").mkdir(parents=True)
    (old / "settings.json").write_text('{"provider": "copilot"}', encoding="utf-8")
    assert migrate_legacy_home() == old
    assert not old.exists() and (folders / "Sidelight" / "history").is_dir() and Settings.load().provider == "copilot"


def test_the_old_default_prompt_becomes_the_new_one_but_an_edited_one_stays():
    glance, before_asks = _REPLACED_DEFAULT_PROMPTS
    assert glance.startswith("You are Glance,") and "Sidelight" in DEFAULT_SYSTEM_PROMPT
    assert "You can't act on the computer yourself" in before_asks and before_asks != DEFAULT_SYSTEM_PROMPT
    for old_default in _REPLACED_DEFAULT_PROMPTS:
        assert Settings.from_dict({"system_prompt": old_default}).system_prompt == DEFAULT_SYSTEM_PROMPT
    mine = glance.replace("Be concise", "Be very concise")
    assert Settings.from_dict({"system_prompt": mine}).system_prompt == mine


def test_a_key_saved_under_the_old_name_moves_to_the_new_one(monkeypatch):
    vault = {("GlanceAI", "azure"): "secret"}
    fake = SimpleNamespace(
        get_password=lambda service, key: vault.get((service, key)),
        set_password=lambda service, key, value: vault.__setitem__((service, key), value),
        delete_password=lambda service, key: vault.pop((service, key)),
    )
    monkeypatch.setitem(sys.modules, "keyring", fake)
    store = SecretStore()
    assert store.get("azure") == "secret" and vault == {("Sidelight", "azure"): "secret"}
    assert store.get("openai") is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Ctrl+Alt+Space", (MOD_CONTROL | MOD_ALT, 0x20)),
        ("ctrl+shift+p", (MOD_CONTROL | MOD_SHIFT, ord("P"))),
        ("Meta+F12", (MOD_WIN, 0x7B)),
        ("Alt+F1", (MOD_ALT, 0x70)),
        ("Ctrl+Alt+PgDown", (MOD_CONTROL | MOD_ALT, 0x22)),
        ("Ctrl+/", (MOD_CONTROL, 0xBF)),
        ("Ctrl+Alt+7", (MOD_CONTROL | MOD_ALT, ord("7"))),
    ],
)
def test_parse_hotkey(text, expected):
    assert parse_hotkey(text) == expected


@pytest.mark.parametrize("text", ["", "Space", "Ctrl+Alt", "Ctrl+A+B", "Ctrl+Banana", "Ctrl++"])
def test_parse_hotkey_rejects(text):
    with pytest.raises(HotkeyError):
        parse_hotkey(text)


def test_iter_sse():
    lines = [
        ": keep-alive",
        "event: content_block_delta",
        'data: {"a": 1}',
        "",
        "data: line1",
        "data: line2",
        "",
        "data: [DONE]",
    ]
    assert list(iter_sse(lines)) == [
        ("content_block_delta", '{"a": 1}'),
        (None, "line1\nline2"),
        (None, "[DONE]"),
    ]


def test_uia_line_rect_hit_test():
    from sidelight.platform.uia import _rects_contain

    rects = [275.0, 296.0, 74.0, 16.0, 275.0, 334.0, 418.0, 16.0]  # two lines: [left, top, width, height] * n
    assert _rects_contain(rects, 300, 340) and _rects_contain(rects, 275, 296)
    assert not _rects_contain(rects, 300, 320) and not _rects_contain(rects, 349, 300)
    assert not _rects_contain([], 0, 0) and not _rects_contain([1.0, 2.0], 1, 2)
