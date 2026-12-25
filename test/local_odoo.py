import os
import secrets
import shutil
import tempfile
import zipfile
from pathlib import Path

from moto.server import ThreadedMotoServer
from passlib.context import CryptContext

import archive
import backup
import common
import restore
import start
import storage

ROOT = Path(tempfile.mkdtemp(prefix="local-odoo-"))
LINES = []


def record(message):
    LINES.append(common.scrub(str(message)))
    print(f"  | {LINES[-1]}", flush=True)


def prepare():
    for module in (common, start, restore):
        module.DATA_DIR = ROOT / "data"
    for module in (common, start, backup):
        module.RUN_DIR = ROOT / "run"
    start.ADDONS = ROOT / "data" / "custom-addons"
    for module in (start, restore, backup):
        module.log = record
    (ROOT / "data").mkdir()
    (ROOT / "run").mkdir()


def configure(endpoint):
    env = {
        "PGHOST": os.environ["PGHOST"],
        "PGPORT": os.environ["PGPORT"],
        "PGUSER": os.environ["PGUSER"],
        "PGPASSWORD": os.environ.get("PGPASSWORD", "unused"),
        "ODOO_ADMIN_PASSWORD": secrets.token_hex(12),
        "ODOO_MASTER_PASSWORD": secrets.token_hex(16),
        "BUCKET": "backups",
        "ENDPOINT": endpoint,
        "REGION": "us-east-1",
        "ACCESS_KEY_ID": secrets.token_hex(8),
        "SECRET_ACCESS_KEY": secrets.token_hex(16),
        "S3_ADDRESSING_STYLE": "path",
    }
    os.environ.update(env)
    common.use_settings(common.read_settings(env))
    start.write_odoo_conf()
    path = common.RUN_DIR / "odoo.conf"
    path.write_text(
        path.read_text().replace("/usr/lib/postgresql/18/bin", os.environ["PG_BIN"])
        + "skip_auto_install = True\n"
    )


def boot(request=""):
    common.SETTINGS["RESTORE_BACKUP"] = request
    LINES.clear()
    start.prepare_database()


def refused(request=""):
    try:
        boot(request)
    except common.Failure as error:
        record(f"Cannot start: {error}")
        return str(error)
    raise AssertionError("the start was not refused")


def sql(statement):
    with common.cursor(common.LIVE) as handle:
        handle.execute(statement)
        return handle.fetchall() if handle.description else None


def countries():
    return sql("SELECT count(*) FROM res_country")[0][0]


def marker():
    return {name for (name,) in sql("SELECT name FROM res_partner WHERE name LIKE 'Marker%'")}


def add_marker(name):
    sql(f"INSERT INTO res_partner (name, active) VALUES ('Marker {name}', true)")


def files():
    root = common.filestore(common.LIVE)
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def tampered(store, source, target, change):
    with tempfile.TemporaryDirectory() as folder:
        old, new = Path(folder) / "old.zip", Path(folder) / "new.zip"
        store.download(source, old)
        with zipfile.ZipFile(old) as reader, zipfile.ZipFile(new, "w") as writer:
            for item in reader.namelist():
                data = reader.read(item)
                writer.writestr(item, change(data) if item == "dump.sql" else data)
        store.upload(new, target)


def spoil_countries(data):
    head, rest = data.split(b"COPY public.res_country (", 1)
    columns, rows = rest.split(b"\n", 1)
    return head + b"COPY public.res_country (" + columns + b"\nx" + rows


def spoil_index(data):
    head, rest = data.split(b"CREATE INDEX ", 1)
    line, tail = rest.split(b"\n", 1)
    return head + b"CREATE INDEX " + line.replace(b"public.", b"public.no_", 1) + b"\n" + tail


def passed(text):
    print(f"PASS {text}", flush=True)


def check_first_start():
    boot()
    stored = sql("SELECT password FROM res_users WHERE login = 'admin'")[0][0]
    context = CryptContext(["pbkdf2_sha512"])
    assert context.verify(common.SETTINGS["ODOO_ADMIN_PASSWORD"], stored)
    assert not context.verify("admin", stored)
    passed("Odoo creates the database with the generated password, admin/admin is wrong")


def check_restore(store):
    add_marker("one")
    before = files()
    assert before
    assert backup.run() == 0
    name = storage.latest(store.names())
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / name
        store.download(name, path)
        found = archive.inspect(path)
    exact = common.row_counts(common.LIVE, found.rows)
    assert exact == found.rows, {k: (v, exact[k]) for k, v in found.rows.items() if exact[k] != v}
    add_marker("two")
    boot("latest")
    assert marker() == {"Marker one"} and files().items() >= before.items()
    assert LINES[-1].startswith("Restore OK")
    passed(
        f"backup and restore, {len(found.rows)} tables, {sum(found.rows.values())} rows, "
        f"{found.indexes} indexes, {found.constraints} constraints, {len(before)} files"
    )
    return name


def check_incomplete_loads(store, name):
    total = countries()
    for file, change, reason in (
        ("rows.zip", spoil_countries, "rows were loaded into public.res_country"),
        ("index.zip", spoil_index, "indexes"),
    ):
        tampered(store, name, file, change)
        boot(file)
        assert reason in LINES[-1] and "was not changed" in LINES[-1], LINES[-1]
        assert countries() == total and marker() == {"Marker one"}
        assert common.STAGING not in common.databases()
        passed(f"{file}: psql ignored the error, the check refused the restore")


def check_full_postgres_volume(name):
    free = common.postgres_free_bytes()
    assert free and free > 0
    real = restore.postgres_free_bytes
    restore.postgres_free_bytes = lambda: 1024 * 1024
    boot(name)
    restore.postgres_free_bytes = real
    assert "in the Postgres volume" in LINES[-1] and "was not changed" in LINES[-1]
    boot()
    passed("Postgres reports its free space and a full volume is refused before loading")


def check_failed_swap(name):
    real = restore.odoo

    def broken(*args, **options):
        if args[1] == "rename":
            real("db", "drop", common.LIVE, quiet=True)
            raise common.Failure("rename failed after the live database was dropped")
        return real(*args, **options)

    restore.odoo = broken
    assert "next start finishes it" in refused(name)
    assert common.LIVE not in common.databases() and common.STAGING in common.databases()
    restore.odoo = real
    boot(name)
    assert marker() == {"Marker one"} and files()
    assert common.LIVE in common.databases() and common.STAGING not in common.databases()
    passed("a failed swap stops the start and the next start finishes it")


def check_lost_files(name):
    boot()
    add_marker("newer")
    shutil.rmtree(common.DATA_DIR)
    common.DATA_DIR.mkdir()
    assert "Odoo volume was lost" in refused("")
    assert backup.run() == 1
    boot(name)
    assert marker() == {"Marker one"} and files()
    passed("a lost Odoo volume stops the start and the backup, a named restore repairs it")


def check_lost_database():
    common.odoo("db", "drop", common.LIVE, quiet=True)
    common.clear_note("installed")
    assert "The database is gone" in refused("")
    common.state_path("installed").unlink()
    assert "the bucket holds" in refused("")
    boot("latest")
    assert marker() == {"Marker one"} and files()
    passed("a lost Postgres volume and two lost volumes are noticed, latest repairs both")


def main():
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    host, port = server.get_host_and_port()
    try:
        prepare()
        configure(f"http://{host}:{port}")
        store = storage.Storage()
        store.client.create_bucket(Bucket="backups")
        check_first_start()
        name = check_restore(store)
        check_incomplete_loads(store, name)
        check_full_postgres_volume(name)
        check_failed_swap(name)
        check_lost_files(name)
        check_lost_database()
    finally:
        server.stop()
        shutil.rmtree(ROOT, ignore_errors=True)


if __name__ == "__main__":
    main()
