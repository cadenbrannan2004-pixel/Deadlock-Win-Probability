from dlwin import config


def test_data_folders_live_inside_data_dir():
    assert config.RAW_DIR.parent == config.DATA_DIR
    assert config.PROCESSED_DIR.parent == config.DATA_DIR


def test_manifest_url_is_well_formed():
    assert config.MANIFEST_URL.startswith("https://")
    assert "//v1" not in config.MANIFEST_URL
