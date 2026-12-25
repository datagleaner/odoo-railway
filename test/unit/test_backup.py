from datetime import datetime, timedelta, timezone

import pytest
from conftest import ENV, REAL_STORAGE
from moto.server import ThreadedMotoServer

import backup
import common
import start
import storage

NOW = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)


@pytest.fixture
def bucket(world, monkeypatch):
    monkeypatch.setattr(storage, "Storage", REAL_STORAGE)
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    host, port = server.get_host_and_port()
    common.SETTINGS.update(
        ENDPOINT=f"http://{host}:{port}", S3_ADDRESSING_STYLE="path", REGION="us-east-1"
    )
    store = storage.Storage()
    store.client.create_bucket(Bucket="backups")
    yield store
    server.stop()


def test_backup_reaches_the_bucket_and_prunes_only_our_old_files(world, bucket, capsys):
    world.add("odoo", "live", {"photo": "live"})
    old = "odoo-20.0-20200101-030000.zip"
    for key in (f"odoo-backups/{old}", "odoo-backups/notes.txt", f"other/{old}", old):
        bucket.client.put_object(Bucket="backups", Key=key, Body=b"x")
    assert backup.run() == 0
    names = bucket.names()
    assert old not in names and "notes.txt" in names and len(names) == 2
    bucket.client.head_object(Bucket="backups", Key=f"other/{old}")
    bucket.client.head_object(Bucket="backups", Key=old)
    output = capsys.readouterr().out
    assert output.count("\n") == 1 and "Backup OK" in output
    assert common.read_state("backup")["last_success"]


def test_download_returns_the_same_bytes_and_missing_file_is_named(world, bucket, tmp_path):
    source = tmp_path / "source.zip"
    source.write_bytes(bytes(range(256)) * 40000)
    bucket.upload(source, "a.zip")
    bucket.download("a.zip", tmp_path / "copy.zip")
    assert (tmp_path / "copy.zip").read_bytes() == source.read_bytes()
    with pytest.raises(common.Failure, match="no backup named b.zip"):
        bucket.size("b.zip")


def test_unreachable_bucket_is_one_line_without_secrets(world, monkeypatch, capsys):
    monkeypatch.setattr(storage, "Storage", REAL_STORAGE)
    world.add("odoo", "live", {})
    assert backup.run() == 1
    output = capsys.readouterr().out
    assert output.count("\n") == 1 and "Backup FAILED" in output
    assert not any(ENV[name] in output for name in common.SECRETS)


def test_too_little_space_is_refused(world, monkeypatch, capsys):
    world.add("odoo", "live", {})
    monkeypatch.setattr(backup, "SPARE_BYTES", 10**18)
    assert backup.run() == 1
    assert "free" in capsys.readouterr().out
    assert not world.calls


def test_newest_backup_survives_even_when_expired():
    names = [
        "odoo-20.0-20260101-030000.zip",
        "odoo-20.0-20260102-030000.zip",
        "odoo-20.0-20260103-030000-before-restore.zip",
        "odoo-19.0-20200101-030000.zip",
        "odoo-20.0-20269999-030000.zip",
    ]
    assert storage.expired(names, 14, NOW) == names[:1]
    assert storage.latest(names) == names[1]


def test_schedule():
    slot = NOW.replace(hour=3, minute=0)
    done = {"last_success": slot.timestamp() + 60, "last_attempt": slot.timestamp()}
    assert start.backup_due({}, 3, NOW)
    assert not start.backup_due(done, 3, NOW)
    assert start.backup_due(done, 3, NOW + timedelta(days=1))
    failed = {"last_attempt": NOW.timestamp() - 600}
    assert not start.backup_due(failed, 3, NOW)
    assert start.backup_due(failed, 3, NOW + timedelta(hours=1))
