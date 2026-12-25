import fcntl
import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import psycopg2

import archive
import storage
from common import (
    LIVE,
    RUN_DIR,
    SERIES,
    SETTINGS,
    Failure,
    filestore,
    load_saved_settings,
    log,
    odoo,
    query,
    read_state,
    require_files,
    write_state,
)

SPARE_BYTES = 50 * 1024 * 1024


def megabytes(count):
    return f"{count / 1024 / 1024:.1f} MB"


def folder_bytes(folder):
    total = 0
    for root, _, files in os.walk(folder):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except FileNotFoundError:
                continue
    return total


def require_space(folder, needed, purpose):
    free = shutil.disk_usage(folder).free
    if free < needed:
        raise Failure(
            f"{purpose} needs {megabytes(needed)} free in {folder}, only {megabytes(free)} is free"
        )


def database_bytes():
    return query("postgres", f"SELECT pg_database_size('{LIVE}')")[0][0]


@contextmanager
def only_one():
    with open(RUN_DIR / "backup.lock", "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure("another backup is still running") from None
        yield


def create(store, before_restore=False):
    with only_one(), tempfile.TemporaryDirectory(prefix="odoo-railway-") as folder:
        missing = 0 if before_restore else require_files(LIVE)
        needed = 2 * folder_bytes(filestore(LIVE)) + database_bytes() + SPARE_BYTES
        require_space(folder, needed, "the backup")
        now = datetime.now(timezone.utc)
        name = storage.backup_name(now, before_restore)
        path = Path(folder) / name
        odoo("db", "dump", LIVE, str(path), quiet=True)
        if archive.inspect(path).series != SERIES:
            raise Failure("the new backup has an unexpected Odoo version")
        size = path.stat().st_size
        store.upload(path, name)
    return name, size, missing


def prune(store):
    old = storage.expired(
        store.names(), SETTINGS["BACKUP_KEEP_DAYS"], datetime.now(timezone.utc)
    )
    for name in old:
        store.delete(name)
    return len(old)


def run():
    now = datetime.now(timezone.utc).timestamp()
    state = {**read_state("backup"), "last_attempt": now}
    write_state("backup", state)
    try:
        store = storage.Storage()
        name, size, missing = create(store)
    except (Failure, OSError, ValueError, psycopg2.Error) as error:
        log(f"Backup FAILED: {error}")
        return 1
    write_state("backup", {**state, "last_success": now})
    if missing:
        removed = f"old backups were kept because {missing} stored files are missing"
    else:
        try:
            removed = f"{prune(store)} old backups removed"
        except Failure as error:
            removed = f"old backups were kept because {error}"
    log(f"Backup OK: {name}, {megabytes(size)}, {removed}")
    return 0


def main():
    try:
        load_saved_settings()
    except Failure as error:
        log(f"Backup FAILED: {error}")
        return 1
    return run()


if __name__ == "__main__":
    sys.exit(main())
