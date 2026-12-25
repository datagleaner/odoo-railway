import json
import shutil
import zipfile
from pathlib import Path

import pytest

import backup
import common
import restore
import start
import storage

REAL_STORAGE = storage.Storage

ENV = {
    "PGHOST": "db",
    "PGUSER": "odoo",
    "PGPASSWORD": "pg-secret-value",
    "ODOO_ADMIN_PASSWORD": "admin-secret-value",
    "ODOO_MASTER_PASSWORD": "master-secret%value",
    "BUCKET": "backups",
    "ENDPOINT": "http://127.0.0.1:1",
    "ACCESS_KEY_ID": "key-id-value",
    "SECRET_ACCESS_KEY": "key-secret-value",
}


class PowerCut(BaseException):
    pass


def write_zip(path, content, series="20.0", complete=True, files=None, damage=False):
    sql = (
        f"CREATE TABLE public.res_users (\n    id integer\n);\n-- {content}\n"
        "COPY public.res_users (id) FROM stdin;\n1\n2\n\\.\n"
        "ALTER TABLE ONLY public.res_users\n    ADD CONSTRAINT res_users_pkey PRIMARY KEY (id);\n"
        "CREATE INDEX res_users_index ON public.res_users USING btree (id);\n"
    )
    if complete:
        sql += "-- PostgreSQL database dump complete\n"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("dump.sql", sql)
        archive.writestr("manifest.json", json.dumps({"major_version": series, "modules": {"base": "1"}}))
        for name, text in (files or {}).items():
            archive.writestr(f"filestore/{name}", text)
    if damage:
        data = path.read_bytes()
        path.write_bytes(data.replace(content.encode(), b"X" * len(content), 1))


class World:
    def __init__(self, folder):
        self.folder = folder
        self.databases = {}
        self.calls = []
        self.cut_at = None
        self.fail_at = None
        self.tables = 1
        self.rows = 2
        self.built = (1, 1)
        self.base_ready = True
        self.listed = {}
        self.notes = {}
        self.postgres_free = 10**12

    def files(self, name):
        return {p.name: p.read_text() for p in common.filestore(name).glob("*")}

    def add(self, name, content, files):
        self.databases[name] = content
        self.listed[name] = set(files)
        common.filestore(name).mkdir(parents=True, exist_ok=True)
        for file, text in files.items():
            (common.filestore(name) / file).write_text(text)

    def drop(self, name):
        self.databases.pop(name, None)
        shutil.rmtree(common.filestore(name), ignore_errors=True)

    def step(self, name):
        if self.cut_at == name:
            self.cut_at = None
            raise PowerCut(name)
        if self.fail_at == name:
            raise common.Failure(name)

    def rename(self, source, target):
        self.step("rename-start")
        if target in self.databases:
            self.databases.pop(target)
            self.step("rename-dropped")
            shutil.rmtree(common.filestore(target), ignore_errors=True)
        self.databases[target] = self.databases.pop(source)
        self.listed[target] = self.listed.pop(source)
        self.step("rename-database")
        if common.filestore(source).exists() and not common.filestore(target).exists():
            common.filestore(source).rename(common.filestore(target))

    def odoo(self, *args, quiet=False):
        self.calls.append(args)
        action = args[1]
        if action == "dump":
            self.step("dump")
            write_zip(Path(args[3]), self.databases[args[2]], files=self.files(args[2]))
        elif action == "drop":
            self.drop(args[2])
        elif action == "rename":
            force = "--force" in args
            source, target = args[-2:]
            if target in self.databases and not force:
                raise common.Failure("target exists")
            self.rename(source, target)
        elif action == "load":
            name, path = args[-2:]
            self.drop(name)
            with zipfile.ZipFile(path) as archive:
                sql = archive.read("dump.sql").decode()
                files = {
                    n.split("/", 1)[1]: archive.read(n).decode()
                    for n in archive.namelist()
                    if n.startswith("filestore/")
                }
            self.add(name, sql.split("-- ")[1].splitlines()[0], files)
            self.step("load")

    def query(self, database, sql):
        if "pg_database_size" in sql:
            return [(1000,)]
        if "ir_attachment" in sql:
            return [(name,) for name in self.listed[database]]
        if "pg_index" in sql:
            return [self.built]
        if "state IN" in sql:
            return [(1,)] if self.base_ready else []
        if "ir_module_module" in sql:
            return [("base",)]
        if "pg_tables" in sql:
            return [(self.tables,)]
        return [(1,)]

    def row_counts(self, database, tables):
        return dict.fromkeys(tables, self.rows)


class FakeStore:
    def __init__(self, folder):
        self.folder = folder
        self.down = False

    def check(self):
        if self.down:
            raise common.Failure("the bucket could not be reached")

    def names(self):
        self.check()
        return [p.name for p in self.folder.iterdir()]

    def upload(self, path, name):
        self.check()
        shutil.copy(path, self.folder / name)

    def size(self, name):
        self.check()
        if not (self.folder / name).exists():
            raise common.Failure(f"no backup named {name} in the bucket")
        return (self.folder / name).stat().st_size

    def download(self, name, path):
        self.check()
        shutil.copy(self.folder / name, path)

    def delete(self, name):
        (self.folder / name).unlink()


@pytest.fixture
def world(tmp_path, monkeypatch):
    for module in (common, start, restore):
        monkeypatch.setattr(module, "DATA_DIR", tmp_path / "data")
    for module in (common, start, backup):
        monkeypatch.setattr(module, "RUN_DIR", tmp_path / "run")
    monkeypatch.setattr(start, "ADDONS", tmp_path / "data" / "custom-addons")
    (tmp_path / "data").mkdir()
    (tmp_path / "run").mkdir()
    (tmp_path / "bucket").mkdir()
    common.use_settings(common.read_settings(ENV))
    world = World(tmp_path)
    world.store = FakeStore(tmp_path / "bucket")
    for module in (common, start, restore, backup):
        monkeypatch.setattr(module, "odoo", world.odoo)
    for module in (common, start, restore, backup):
        monkeypatch.setattr(module, "query", world.query)
    monkeypatch.setattr(restore, "row_counts", world.row_counts)
    monkeypatch.setattr(restore, "postgres_free_bytes", lambda: world.postgres_free)
    monkeypatch.setattr(start, "create_notes", lambda: None)
    for module in (start, restore):
        monkeypatch.setattr(module, "read_note", lambda name: world.notes.get(name, {}))
        monkeypatch.setattr(module, "write_note", world.notes.__setitem__)
    monkeypatch.setattr(restore, "clear_note", lambda name: world.notes.pop(name, None))
    for module in (common, start, restore):
        monkeypatch.setattr(module, "databases", lambda: set(world.databases))
    monkeypatch.setattr(storage, "Storage", lambda: world.store)

    def create_database():
        world.drop("odoo_setup")
        world.step("setup")
        world.add("odoo_setup", "fresh", {"logo": "fresh"})
        world.step("setup-done")
        world.odoo("db", "rename", "odoo_setup", "odoo")

    monkeypatch.setattr(start, "create_database", create_database)
    return world
