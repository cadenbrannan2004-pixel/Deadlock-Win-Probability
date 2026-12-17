from soulledger import config


def test_data_folders_live_inside_data_dir():
    assert config.RAW_DIR.parent == config.DATA_DIR
    assert config.PROCESSED_DIR.parent == config.DATA_DIR


def test_manifest_url_is_well_formed():
    assert config.MANIFEST_URL.startswith("https://")
    assert "//v1" not in config.MANIFEST_URL


def test_env_prefers_soulledger_then_legacy_dlwin(monkeypatch):
    monkeypatch.delenv("SOULLEDGER_X", raising=False)
    monkeypatch.delenv("DLWIN_X", raising=False)
    assert config.env("X", "default") == "default"
    monkeypatch.setenv("DLWIN_X", "legacy")
    assert config.env("X", "default") == "legacy"
    monkeypatch.setenv("SOULLEDGER_X", "")
    assert config.env("X", "default") == "legacy"
    monkeypatch.setenv("DLWIN_X", "")
    assert config.env("X", "default") == "default"
    monkeypatch.setenv("SOULLEDGER_X", "primary")
    assert config.env("X", "default") == "primary"


def test_api_settings(monkeypatch):
    import importlib

    monkeypatch.setenv("SOULLEDGER_API_URL", "https://example.test/")
    monkeypatch.setenv("SOULLEDGER_API_KEY", "k")
    try:
        reloaded = importlib.reload(config)
        assert reloaded.API_BASE_URL == "https://example.test"
        assert reloaded.API_KEY == "k"
        monkeypatch.setenv("SOULLEDGER_API_KEY", "   ")
        monkeypatch.setenv("DLWIN_API_KEY", "")
        assert importlib.reload(config).API_KEY is None
        # Empty, not unset, so a local .env cannot fill them back in on reload.
        monkeypatch.setenv("SOULLEDGER_API_KEY", "")
        monkeypatch.setenv("DLWIN_API_KEY", "")
        assert importlib.reload(config).API_KEY is None
    finally:
        monkeypatch.undo()
        importlib.reload(config)
    assert config.CACHE_DIR.parent == config.DATA_DIR
    assert not config.API_BASE_URL.endswith("/")
