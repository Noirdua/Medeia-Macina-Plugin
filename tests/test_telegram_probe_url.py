"""Telegram links should probe through the telegram plugin instead of the screenshot fallback."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

PLUGIN_REPO = Path(__file__).resolve().parents[1]


def _api_root() -> Path:
    env_api = os.environ.get("MEDEIA_API_ROOT", "").strip()
    if env_api:
        return Path(env_api)
    return PLUGIN_REPO.parent / "medeia-macina-api"


API_ROOT = _api_root()
for path in (str(API_ROOT), str(PLUGIN_REPO)):
    if path not in sys.path:
        sys.path.insert(0, path)

pytestmark = pytest.mark.skipif(not (API_ROOT / "SYS").is_dir(), reason="API checkout not available")

from telegram import Telegram, _parse_telegram_message_url  # noqa: E402


def _plugin(tmp_path: Path, *, configured: bool = True) -> Telegram:
    config = {"plugin": {"telegram": {"app_id": "12345", "api_hash": "abc"}}} if configured else {}
    plugin = Telegram(config)
    # Keep session lookups away from any real session on this machine.
    plugin._session_base_path = lambda: tmp_path / "telegram"  # type: ignore[method-assign]
    plugin._migrate_legacy_session_if_needed = lambda: None  # type: ignore[method-assign]
    return plugin


def test_plugin_version_bumped():
    assert Telegram.PLUGIN_VERSION == "1.0.1"


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://t.me/telegram/456", ("telegram", 456)),
        ("https://t.me/s/telegram/456", ("telegram", 456)),
        ("https://t.me/c/1234567890/789", ("c:1234567890", 789)),
        ("https://t.me/telegram/12/456", ("telegram", 456)),
        ("https://t.me/c/1234567890/12/789", ("c:1234567890", 789)),
        ("https://telegram.me/telegram/456?single", ("telegram", 456)),
    ],
)
def test_parse_message_urls(url, expected):
    assert _parse_telegram_message_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://t.me/telegram/456",
        "https://t.me/s/telegram/456",
        "https://t.me/c/1234567890/789",
        "https://telegram.me/telegram/456",
    ],
)
def test_probe_message_url_offers_telegram_download(tmp_path, url):
    result = _plugin(tmp_path).probe_url(url)
    assert isinstance(result, dict)
    assert result["plugin"] == "telegram"
    assert result["download_plugin"] == "telegram"
    assert result["extractor"] == "Telegram"
    assert len(result["formats"]) == 1
    row = result["formats"][0]
    # The GUI downloads selectedFormat.url, so it must be the Telegram message URL.
    assert row["url"] == url
    assert row["kind"] != "screenshot"
    assert row["id"] != "__screenshot__"


def test_probe_warns_when_not_configured(tmp_path):
    result = _plugin(tmp_path, configured=False).probe_url("https://t.me/telegram/456")
    assert result["formats"], "download option should still be offered"
    assert "not configured" in result["warning"]


def test_probe_warns_when_not_logged_in(tmp_path):
    result = _plugin(tmp_path).probe_url("https://t.me/telegram/456")
    assert "login required" in result["warning"].lower()


def test_probe_no_login_warning_with_session(tmp_path):
    (tmp_path / "telegram.session").write_bytes(b"")
    result = _plugin(tmp_path).probe_url("https://t.me/telegram/456")
    assert result["warning"] == ""


@pytest.mark.parametrize("url", ["https://t.me/", "https://t.me/telegram", "https://t.me/+abcdef"])
def test_probe_non_post_links_explain_instead_of_screenshot(tmp_path, url):
    result = _plugin(tmp_path).probe_url(url)
    assert isinstance(result, dict)
    assert result["plugin"] == "telegram"
    assert result["formats"] == []
    assert "single post" in result["warning"]


def test_probe_ignores_non_telegram_urls(tmp_path):
    assert _plugin(tmp_path).probe_url("https://example.com/telegram/1") is None


def test_api_probe_routes_telegram_links_to_plugin(tmp_path, monkeypatch):
    from medeia_api import probe as probe_mod
    import PluginCore.registry as registry

    plugin = _plugin(tmp_path)
    monkeypatch.setattr(registry, "get_plugin", lambda name, config=None: plugin if name == "telegram" else None)
    monkeypatch.setattr(probe_mod, "_probe_duplicate_check", lambda urls: {"checked": False})

    def _no_ytdlp(*args, **kwargs):
        raise AssertionError("yt-dlp should not be used for Telegram links")

    import plugins.ytdlp.tooling as tooling

    monkeypatch.setattr(tooling, "probe_url", _no_ytdlp)

    result = probe_mod.probe("https://t.me/telegram/456")
    assert result["plugin"] == "telegram"
    assert result["download_plugin"] == "telegram"
    assert [row["url"] for row in result["formats"]] == ["https://t.me/telegram/456"]
