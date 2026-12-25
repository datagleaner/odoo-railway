import configparser

import pytest
from conftest import ENV

import common
import start


@pytest.mark.parametrize(
    "change",
    [
        {"ODOO_ADMIN_PASSWORD": "short"},
        {"PGHOST": ""},
        {"BUCKET": ""},
        {"ODOO_COUNTRY": "Belgium"},
        {"ODOO_WORKERS": "two"},
        {"BACKUP_HOUR_UTC": "24"},
        {"BACKUP_KEEP_DAYS": "0"},
        {"ALLOW_MISSING_FILES": "true"},
        {"ODOO_MASTER_PASSWORD": "a\nlist_db = True"},
    ],
)
def test_wrong_values_are_refused(change):
    with pytest.raises(common.Failure, match=next(iter(change))):
        common.read_settings({**ENV, **change})


def test_empty_optional_values_use_defaults():
    settings = common.read_settings({**ENV, "ODOO_COUNTRY": "", "ODOO_WORKERS": ""})
    assert settings["ODOO_WORKERS"] == 0 and settings["BACKUP_KEEP_DAYS"] == 14


def test_config_is_private_and_complete(world):
    start.write_odoo_conf()
    path = common.RUN_DIR / "odoo.conf"
    assert path.stat().st_mode & 0o777 == 0o600
    parser = configparser.RawConfigParser()
    parser.read(path)
    options = dict(parser.items("options"))
    assert options["admin_passwd"] == ENV["ODOO_MASTER_PASSWORD"]
    assert options["list_db"] == "False" and options["dbfilter"] == "^odoo$"
    assert "addons_path" not in options
    addon = start.ADDONS / "shop"
    addon.mkdir(parents=True)
    (addon / "__manifest__.py").write_text("{}")
    start.write_odoo_conf()
    assert "addons_path" in path.read_text()


def test_odoo_never_receives_bucket_or_admin_secrets(world, monkeypatch):
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    values = common.child_env().values()
    hidden = set(common.SECRETS) - {"PGPASSWORD"}
    assert not any(ENV[name] in values for name in hidden)


def test_log_hides_secrets(world, capsys):
    common.log(f"error with {ENV['PGPASSWORD']}\nand {ENV['SECRET_ACCESS_KEY']}")
    assert capsys.readouterr().out == "[odoo-railway] error with *** and ***\n"
