import json

import pytest

from glanceai.config import MemorySecretStore, PanelSettings, Settings
from glanceai.geometry import Rect
from glanceai.llm.sse import iter_sse
from glanceai.platform.hotkeys import MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, HotkeyError, parse_hotkey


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
    from glanceai.platform.uia import _rects_contain

    rects = [275.0, 296.0, 74.0, 16.0, 275.0, 334.0, 418.0, 16.0]  # two lines: [left, top, width, height] * n
    assert _rects_contain(rects, 300, 340) and _rects_contain(rects, 275, 296)
    assert not _rects_contain(rects, 300, 320) and not _rects_contain(rects, 349, 300)
    assert not _rects_contain([], 0, 0) and not _rects_contain([1.0, 2.0], 1, 2)
