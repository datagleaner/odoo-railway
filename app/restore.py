import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import psycopg2

import archive
import backup
import storage
from common import (
    DATA_DIR,
    LIVE,
    SERIES,
    SETTINGS,
    STAGING,
    Failure,
    clear_note,
    databases,
    filestore,
    log,
    odoo,
    postgres_free_bytes,
    query,
    read_note,
    require_files,
    row_counts,
    write_note,
)

BUILT = """
    SELECT
        (SELECT count(*) FROM pg_index i
            JOIN pg_class c ON c.oid = i.indexrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND i.indisvalid
            AND NOT EXISTS (
                SELECT 1 FROM pg_constraint k
                WHERE k.conindid = i.indexrelid AND k.contype IN ('p', 'u', 'x')
            )),
        (SELECT count(*) FROM pg_constraint k
            JOIN pg_namespace n ON n.oid = k.connamespace
            WHERE n.nspname = 'public' AND k.contype IN ('p', 'u', 'x', 'f'))
"""
EMPTY_DATABASE = 20 * 1024 * 1024
WRITE_AHEAD_LOG = 1024 * 1024 * 1024
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.zip")


def replace_live_files():
    if filestore(STAGING).exists():
        shutil.rmtree(filestore(LIVE), ignore_errors=True)
        filestore(STAGING).rename(filestore(LIVE))


def swap():
    present = databases()
    if STAGING in present:
        if LIVE not in present:
            shutil.rmtree(filestore(LIVE), ignore_errors=True)
        odoo("db", "rename", "--force", STAGING, LIVE)
    replace_live_files()


def finish_interrupted():
    state = read_note("restore")
    if state.get("status") != "swapping":
        return
    present = databases()
    if STAGING not in present and LIVE not in present:
        clear_note("restore")
        return
    log(f"Finishing the restore of {state['file']} that was interrupted")
    swap()
    write_note("restore", {**state, "status": "done"})


def discard_staging():
    if STAGING in databases():
        odoo("db", "drop", STAGING, quiet=True)
    shutil.rmtree(filestore(STAGING), ignore_errors=True)


def choose(store, requested):
    if requested == "latest":
        name = storage.latest(store.names())
        if not name:
            raise Failure("the bucket holds no backup yet")
        return name
    if not FILE_NAME.fullmatch(requested):
        raise Failure("RESTORE_BACKUP must be latest or the name of a zip file in the bucket")
    return requested


def verify_loaded(expected):
    installed = {
        name
        for (name,) in query(
            STAGING, "SELECT name FROM ir_module_module WHERE state = 'installed'"
        )
    }
    if not expected.modules <= installed:
        raise Failure("the loaded database does not list every module of the backup")
    tables = query(
        STAGING, "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"
    )[0][0]
    if tables < expected.tables:
        raise Failure(f"only {tables} of {expected.tables} tables were loaded")
    loaded = row_counts(STAGING, expected.rows)
    for table, count in expected.rows.items():
        if loaded[table] < count:
            raise Failure(
                f"only {loaded[table]} of {count} rows were loaded into {table}, "
                "check the free space of the Postgres volume"
            )
    if not loaded.get("public.res_users"):
        raise Failure("the loaded database has no users")
    indexes, constraints = query(STAGING, BUILT)[0]
    if indexes < expected.indexes or constraints < expected.constraints:
        raise Failure(
            f"only {indexes} of {expected.indexes} indexes and {constraints} of "
            f"{expected.constraints} constraints were built, "
            "check the free space of the Postgres volume"
        )
    if backup.folder_bytes(filestore(STAGING)) < expected.filestore_bytes:
        raise Failure("not every attachment of the backup was restored")
    require_files(STAGING)


def fetch(store, name, folder):
    size = store.size(name)
    backup.require_space(folder, size + backup.SPARE_BYTES, "the download")
    path = Path(folder) / name
    store.download(name, path)
    found = archive.inspect(path)
    if found.series != SERIES:
        raise Failure(f"the backup is from Odoo {found.series}, this template runs {SERIES}")
    backup.require_space(folder, found.total_bytes + backup.SPARE_BYTES, "unpacking the backup")
    backup.require_space(
        DATA_DIR, found.filestore_bytes + backup.SPARE_BYTES, "the restored files"
    )
    return path, found


def require_postgres_space(dump_bytes, has_live):
    size = max(EMPTY_DATABASE + 2 * dump_bytes, backup.database_bytes() if has_live else 0)
    needed = size + min(size, WRITE_AHEAD_LOG) + backup.SPARE_BYTES
    free = postgres_free_bytes()
    if free is None:
        log(f"Make sure the Postgres volume has {backup.megabytes(needed)} free, it could not be read")
    elif free < needed:
        raise Failure(
            f"the second database needs {backup.megabytes(needed)} free in the Postgres volume, "
            f"only {backup.megabytes(free)} is free"
        )


def restore(requested, has_live):
    store = storage.Storage()
    with tempfile.TemporaryDirectory(prefix="odoo-railway-") as folder:
        name = choose(store, requested)
        log(f"Restore of {name} requested, checking it first")
        path, found = fetch(store, name, folder)
        require_postgres_space(found.dump_bytes, has_live)
        if has_live:
            safety, _, _ = backup.create(store, before_restore=True)
            log(f"Current database saved as {safety}")
        state = {
            "requested": requested,
            "file": name,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        write_note("restore", {**state, "status": "loading"})
        try:
            discard_staging()
            odoo("db", "load", "--force", "--move", STAGING, str(path))
            verify_loaded(found)
        except (Failure, OSError, psycopg2.Error):
            write_note("restore", {**state, "status": "failed"})
            discard_staging()
            raise
    write_note("restore", {**state, "status": "swapping"})
    swap()
    write_note("restore", {**state, "status": "done"})
    log(f"Restore OK: {name} is now the live database")


def handle_request(has_live):
    requested = SETTINGS["RESTORE_BACKUP"]
    state = read_note("restore")
    if not requested:
        clear_note("restore")
        return False
    if has_live and state.get("requested") == requested:
        done = state["status"] == "done"
        outcome = "was already restored" if done else "did not finish last time"
        if not done:
            discard_staging()
        log(
            f"RESTORE_BACKUP={requested} {outcome} ({state['file']}), nothing to do. "
            "Empty the variable, redeploy and set it again to repeat it"
        )
        return False
    try:
        restore(requested, has_live)
    except (Failure, OSError, psycopg2.Error) as error:
        if not has_live:
            raise Failure(f"Restore FAILED: {error}") from None
        if read_note("restore").get("status") == "swapping":
            raise Failure(
                "The restore stopped while it replaced the live database, "
                f"the next start finishes it: {error}"
            ) from None
        write_note("restore", {"requested": requested, "file": requested, "status": "failed"})
        log(f"Restore FAILED, the live database was not changed: {error}")
        return False
    return True
