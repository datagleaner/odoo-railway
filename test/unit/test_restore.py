import shutil

import pytest
from conftest import ENV, REAL_STORAGE, PowerCut, World, write_zip

import backup
import common
import start
import storage

OLD = "odoo-20.0-20261220-030000.zip"


def boot(world, request=""):
    common.SETTINGS["RESTORE_BACKUP"] = request
    start.prepare_database()


def ready(world):
    world.add("odoo", "live", {"photo": "live"})
    write_zip(world.store.folder / OLD, "older", files={"photo": "older"})


def is_live(world):
    return world.databases == {"odoo": "live"} and world.files("odoo") == {"photo": "live"}


def is_restored(world):
    return world.databases == {"odoo": "older"} and world.files("odoo") == {"photo": "older"}


def test_restore_replaces_data_and_files_and_saves_the_old_state(world):
    ready(world)
    boot(world, "latest")
    assert is_restored(world)
    assert [n for n in world.store.names() if n.endswith("-before-restore.zip")]


def test_same_value_restores_once_and_a_cleared_value_allows_a_repeat(world):
    ready(world)
    boot(world, "latest")
    world.add("odoo", "newer", {"photo": "newer"})
    boot(world, "latest")
    assert world.databases == {"odoo": "newer"}
    boot(world)
    boot(world, "latest")
    assert is_restored(world)


@pytest.mark.parametrize(
    "options",
    [{"series": "19.0"}, {"complete": False}, {"damage": True}],
)
def test_bad_backup_leaves_the_live_database_alone(world, options):
    ready(world)
    write_zip(world.store.folder / "bad.zip", "broken", **options)
    boot(world, "bad.zip")
    assert is_live(world)
    assert not any("load" in call for call in world.calls)


@pytest.mark.parametrize("request_value", ["missing.zip", "../odoo.zip", "yesterday"])
def test_unknown_file_leaves_the_live_database_alone(world, request_value):
    ready(world)
    boot(world, request_value)
    assert is_live(world)


def test_text_file_is_refused(world):
    ready(world)
    (world.store.folder / "bad.zip").write_text("not a zip")
    boot(world, "bad.zip")
    assert is_live(world)


def test_failed_safety_backup_stops_the_restore(world):
    ready(world)
    world.fail_at = "dump"
    boot(world, "latest")
    assert is_live(world)
    assert not any("load" in call for call in world.calls)


@pytest.mark.parametrize(
    "name, value", [("tables", 0), ("rows", 1), ("rows", 0), ("built", (0, 1)), ("built", (1, 0))]
)
def test_incomplete_load_keeps_live_and_is_not_repeated(world, capsys, name, value):
    ready(world)
    setattr(world, name, value)
    boot(world, "latest")
    assert is_live(world)
    output = capsys.readouterr().out
    assert "the live database was not changed" in output and "Restore OK" not in output
    setattr(world, name, getattr(World(world.folder), name))
    calls = len(world.calls)
    boot(world, "latest")
    assert not any("load" in call for call in world.calls[calls:])


@pytest.mark.parametrize("moment", ["rename-start", "rename-dropped", "rename-database"])
def test_power_cut_while_swapping_is_finished_on_the_next_start(world, moment):
    ready(world)
    world.cut_at = moment
    with pytest.raises(PowerCut):
        boot(world, "latest")
    boot(world, "latest")
    assert is_restored(world)


def test_power_cut_while_loading_returns_to_the_live_database(world):
    ready(world)
    world.cut_at = "load"
    with pytest.raises(PowerCut):
        boot(world, "latest")
    boot(world, "latest")
    assert is_live(world)


@pytest.mark.parametrize("moment", ["setup", "setup-done", "rename-start", "rename-database"])
def test_power_cut_on_first_start_is_repaired(world, moment):
    world.cut_at = moment
    with pytest.raises(PowerCut):
        boot(world)
    boot(world)
    assert world.databases == {"odoo": "fresh"}
    assert world.files("odoo") == {"logo": "fresh"}


def test_lost_database_is_never_replaced_by_an_empty_one(world):
    ready(world)
    boot(world)
    world.databases.clear()
    world.notes.clear()
    with pytest.raises(common.Failure, match="RESTORE_BACKUP=latest"):
        boot(world)
    boot(world, "latest")
    assert is_restored(world)


def test_unreachable_bucket_keeps_odoo_running_and_the_value_is_used_up(world):
    ready(world)
    world.store.down = True
    boot(world, "latest")
    assert is_live(world)
    world.store.down = False
    boot(world, "latest")
    assert is_live(world)
    boot(world)
    boot(world, "latest")
    assert is_restored(world)


@pytest.mark.parametrize("moment", ["rename-start", "rename-dropped", "rename-database"])
def test_error_while_swapping_stops_the_start_and_is_finished_by_the_next_one(
    world, capsys, moment
):
    ready(world)
    world.fail_at = moment
    with pytest.raises(common.Failure, match="next start finishes it"):
        boot(world, "latest")
    assert "was not changed" not in capsys.readouterr().out
    if moment == "rename-start":
        with pytest.raises(common.Failure):
            boot(world, "latest")
    world.fail_at = None
    boot(world, "latest")
    assert is_restored(world)


def test_error_while_swapping_never_reaches_odoo(world, monkeypatch):
    ready(world)
    world.fail_at = "rename-dropped"
    monkeypatch.setenv("RESTORE_BACKUP", "latest")
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(start, "wait_for_postgres", lambda: None)
    monkeypatch.setattr(start.Supervisor, "start_all", lambda self: pytest.fail("Odoo started"))
    assert start.main() == 1


def test_odoo_is_not_started_on_a_database_that_was_never_set_up(world):
    ready(world)
    world.base_ready = False
    with pytest.raises(common.Failure, match="never set up"):
        boot(world)


def lose_files(world):
    shutil.rmtree(world.folder / "data")
    (world.folder / "data").mkdir()


def test_lost_odoo_volume_stops_the_start_and_a_named_backup_repairs_it(world):
    ready(world)
    boot(world)
    lose_files(world)
    with pytest.raises(common.Failure, match="Odoo volume was lost"):
        boot(world)
    boot(world, OLD)
    assert is_restored(world)


def test_lost_odoo_volume_never_repeats_a_finished_restore(world):
    ready(world)
    boot(world, "latest")
    world.add("odoo", "newer", {"photo": "newer"})
    lose_files(world)
    with pytest.raises(common.Failure, match="Odoo volume was lost"):
        boot(world, "latest")
    assert world.databases == {"odoo": "newer"}


def test_missing_files_can_be_accepted_and_then_nothing_is_pruned(world, capsys):
    ready(world)
    old = "odoo-20.0-20200101-030000.zip"
    write_zip(world.store.folder / old, "oldest")
    lose_files(world)
    assert backup.run() == 1
    assert old in world.store.names()
    common.SETTINGS["ALLOW_MISSING_FILES"] = "yes"
    boot(world)
    assert backup.run() == 0
    assert old in world.store.names()
    assert "old backups were kept" in capsys.readouterr().out


def test_backup_without_its_files_is_refused_before_the_swap(world):
    ready(world)
    world.add("odoo", "live", {"photo": "live"})
    write_zip(world.store.folder / "bare.zip", "bare")
    original = world.add

    def add(name, content, files):
        original(name, content, files)
        world.listed[name] = {"photo"}

    world.add = add
    boot(world, "bare.zip")
    assert is_live(world)


def test_both_volumes_lost_is_noticed_through_the_bucket(world):
    write_zip(world.store.folder / OLD, "older", files={"photo": "older"})
    with pytest.raises(common.Failure, match="RESTORE_BACKUP=latest"):
        boot(world)
    assert not world.databases
    boot(world, "latest")
    assert is_restored(world)


@pytest.mark.parametrize("free, loads", [(50 * 1024 * 1024, False), (None, True)])
def test_full_postgres_volume_is_refused_before_loading(world, capsys, free, loads):
    ready(world)
    world.postgres_free = free
    boot(world, "latest")
    assert any("load" in call for call in world.calls) == loads
    assert is_restored(world) if loads else is_live(world)
    assert "Postgres volume" in capsys.readouterr().out


def test_no_database_and_unreachable_bucket_creates_nothing(world):
    write_zip(world.store.folder / OLD, "older", files={"photo": "older"})
    world.store.down = True
    with pytest.raises(common.Failure, match="nothing is created"):
        boot(world)
    assert not world.databases and not world.notes
    world.store.down = False
    assert world.store.names() == [OLD]
    boot(world, "latest")
    assert is_restored(world)


def test_malformed_endpoint_leaves_the_live_database_running(world, monkeypatch, capsys):
    ready(world)
    monkeypatch.setattr(storage, "Storage", REAL_STORAGE)
    common.SETTINGS["ENDPOINT"] = "bucket.example.com"
    boot(world, "latest")
    assert is_live(world)
    assert "the bucket settings are not valid" in capsys.readouterr().out
