import json
import os
import re
import shlex
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import psycopg2
import psycopg2.errors

DATA_DIR = Path("/var/lib/odoo")
RUN_DIR = Path("/run/odoo-railway")
LIVE = "odoo"
SETUP = "odoo_setup"
STAGING = "odoo_restore"
SERIES = "20.0"

REQUIRED = (
    "PGHOST",
    "PGUSER",
    "PGPASSWORD",
    "ODOO_ADMIN_PASSWORD",
    "ODOO_MASTER_PASSWORD",
    "BUCKET",
    "ENDPOINT",
    "ACCESS_KEY_ID",
    "SECRET_ACCESS_KEY",
)
DEFAULTS = {
    "PGPORT": "5432",
    "ODOO_ADMIN_LOGIN": "admin",
    "ODOO_COUNTRY": "",
    "ODOO_WORKERS": "0",
    "BACKUP_HOUR_UTC": "3",
    "BACKUP_KEEP_DAYS": "14",
    "RESTORE_BACKUP": "",
    "ALLOW_MISSING_FILES": "",
    "REGION": "auto",
    "S3_ADDRESSING_STYLE": "virtual",
    "PORT": "8080",
}
SECRETS = (
    "PGPASSWORD",
    "ODOO_ADMIN_PASSWORD",
    "ODOO_MASTER_PASSWORD",
    "ACCESS_KEY_ID",
    "SECRET_ACCESS_KEY",
)
HIDDEN_FROM_ODOO = (
    set(REQUIRED) | set(DEFAULTS)
) - {"PGHOST", "PGPORT", "PGUSER", "PGPASSWORD"}


SETTINGS = {}


class Failure(Exception):
    pass


def scrub(text):
    values = sorted((SETTINGS.get(name, "") for name in SECRETS), key=len, reverse=True)
    for value in values:
        if value:
            text = text.replace(value, "***")
    return text


def log(message):
    line = " ".join(scrub(str(message)).split())
    print(f"[odoo-railway] {line}", flush=True)


def whole_number(settings, name, low, high):
    value = settings[name]
    if not re.fullmatch(r"\d{1,5}", value) or not low <= int(value) <= high:
        raise Failure(f"{name} must be a whole number from {low} to {high}")
    settings[name] = int(value)


def read_settings(env):
    settings = {name: env.get(name, "").strip() for name in REQUIRED}
    for name, default in DEFAULTS.items():
        settings[name] = env.get(name, "").strip() or default
    missing = [name for name in REQUIRED if not settings[name]]
    if missing:
        raise Failure(f"Missing variable: {', '.join(missing)}")
    if len(settings["ODOO_ADMIN_PASSWORD"]) < 12:
        raise Failure("ODOO_ADMIN_PASSWORD must have at least 12 characters")
    if re.search(r"[\r\n]", settings["ODOO_MASTER_PASSWORD"]):
        raise Failure("ODOO_MASTER_PASSWORD must be a single line")
    if not re.fullmatch(r"([A-Za-z]{2})?", settings["ODOO_COUNTRY"]):
        raise Failure("ODOO_COUNTRY must be empty or a two-letter country code such as BE")
    if settings["S3_ADDRESSING_STYLE"] not in ("virtual", "path"):
        raise Failure("S3_ADDRESSING_STYLE must be virtual or path")
    if settings["ALLOW_MISSING_FILES"] not in ("", "yes"):
        raise Failure("ALLOW_MISSING_FILES must be empty or yes")
    whole_number(settings, "ODOO_WORKERS", 0, 64)
    whole_number(settings, "BACKUP_HOUR_UTC", 0, 23)
    whole_number(settings, "BACKUP_KEEP_DAYS", 1, 3650)
    whole_number(settings, "PORT", 1, 65535)
    return settings


def use_settings(settings):
    SETTINGS.clear()
    SETTINGS.update(settings)


def write_private(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    partial.unlink(missing_ok=True)
    with open(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    partial.replace(path)


def save_settings():
    write_private(RUN_DIR / "settings.json", json.dumps(SETTINGS))


def load_saved_settings():
    try:
        use_settings(json.loads((RUN_DIR / "settings.json").read_text()))
    except FileNotFoundError:
        raise Failure("Odoo has not started yet, try again in a minute") from None


def state_path(name):
    return DATA_DIR / ".odoo-railway" / f"{name}.json"


def read_state(name):
    try:
        return json.loads(state_path(name).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def write_state(name, state):
    write_private(state_path(name), json.dumps(state))


def filestore(database):
    return DATA_DIR / "filestore" / database


def attachment_files(database):
    listed = query(
        database,
        "SELECT DISTINCT store_fname FROM ir_attachment"
        " WHERE store_fname ~ '^[0-9a-f]{2}/[0-9a-f]+$'",
    )
    folder = filestore(database)
    missing = sum(not (folder / name).is_file() for (name,) in listed)
    return len(listed), missing


def require_files(database):
    listed, missing = attachment_files(database)
    if missing * 2 > listed and not SETTINGS["ALLOW_MISSING_FILES"]:
        raise Failure(
            f"{missing} of the {listed} stored files listed in database {database} are missing"
        )
    return missing


def child_env():
    env = {k: v for k, v in os.environ.items() if k not in HIDDEN_FROM_ODOO}
    for name in ("PGHOST", "PGPORT", "PGUSER", "PGPASSWORD"):
        env[name] = str(SETTINGS[name])
    env["ODOO_RC"] = str(RUN_DIR / "odoo.conf")
    return env


def odoo(*args, quiet=False):
    result = subprocess.run(
        ["odoo", *args],
        env=child_env(),
        text=True,
        stdout=subprocess.PIPE if quiet else None,
        stderr=subprocess.STDOUT,
    )
    if result.returncode:
        lines = (result.stdout or "").strip().splitlines()
        causes = [line for line in lines if line.startswith("pg_dump: error")] or lines[-1:]
        reason = f": {causes[0][:300]}" if causes else ""
        raise Failure(f"odoo {args[0]} {args[1]} ended with code {result.returncode}{reason}")


@contextmanager
def cursor(database):
    connection = psycopg2.connect(
        host=SETTINGS["PGHOST"],
        port=SETTINGS["PGPORT"],
        user=SETTINGS["PGUSER"],
        password=SETTINGS["PGPASSWORD"],
        dbname=database,
        connect_timeout=5,
    )
    try:
        connection.autocommit = True
        with connection.cursor() as handle:
            yield handle
    finally:
        connection.close()


def query(database, sql):
    with cursor(database) as handle:
        handle.execute(sql)
        return handle.fetchall()


def row_counts(database, tables):
    counts = {}
    with cursor(database) as handle:
        for table in tables:
            try:
                handle.execute(f"SELECT count(*) FROM ONLY {table}")
            except psycopg2.errors.UndefinedTable:
                counts[table] = 0
            else:
                counts[table] = handle.fetchone()[0]
    return counts


def postgres_free_bytes():
    try:
        with cursor("postgres") as handle:
            handle.execute("SHOW data_directory")
            command = f"df -Pk {shlex.quote(handle.fetchone()[0])}"
            handle.execute("CREATE TEMP TABLE free_space (line text)")
            handle.execute("COPY free_space FROM PROGRAM %s", (command,))
            handle.execute("SELECT line FROM free_space")
            text = " ".join(line for (line,) in handle.fetchall())
    except psycopg2.Error:
        return None
    found = re.search(r"\s(\d+)\s+\d+%", text)
    return int(found[1]) * 1024 if found else None


def create_notes():
    with cursor("postgres") as handle:
        handle.execute(
            "CREATE TABLE IF NOT EXISTS public.odoo_railway_notes"
            " (name text PRIMARY KEY, value text NOT NULL)"
        )


def read_note(name):
    with cursor("postgres") as handle:
        handle.execute("SELECT value FROM public.odoo_railway_notes WHERE name = %s", (name,))
        row = handle.fetchone()
    return json.loads(row[0]) if row else {}


def write_note(name, value):
    with cursor("postgres") as handle:
        handle.execute(
            "INSERT INTO public.odoo_railway_notes VALUES (%s, %s)"
            " ON CONFLICT (name) DO UPDATE SET value = excluded.value",
            (name, json.dumps(value)),
        )


def clear_note(name):
    with cursor("postgres") as handle:
        handle.execute("DELETE FROM public.odoo_railway_notes WHERE name = %s", (name,))


def databases():
    return {name for (name,) in query("postgres", "SELECT datname FROM pg_database")}


def wait_for_postgres(seconds=180):
    deadline = time.monotonic() + seconds
    while True:
        try:
            query("postgres", "SELECT 1")
            return
        except psycopg2.OperationalError:
            if time.monotonic() > deadline:
                raise Failure(f"Postgres did not answer within {seconds} seconds") from None
            time.sleep(2)
