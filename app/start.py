import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg2

import restore
import storage
from common import (
    DATA_DIR,
    LIVE,
    RUN_DIR,
    SETTINGS,
    SETUP,
    Failure,
    child_env,
    create_notes,
    databases,
    filestore,
    log,
    odoo,
    query,
    read_note,
    read_settings,
    read_state,
    require_files,
    save_settings,
    use_settings,
    wait_for_postgres,
    write_note,
    write_private,
    write_state,
)

APP = Path(__file__).resolve().parent
ADDONS = DATA_DIR / "custom-addons"
RETRY_SECONDS = 3600
FIRST_BACKUP_DELAY = 180


def has_addons():
    return any(ADDONS.glob("*/__manifest__.py"))


def write_odoo_conf():
    lines = [
        "[options]",
        f"admin_passwd = {SETTINGS['ODOO_MASTER_PASSWORD']}",
        f"data_dir = {DATA_DIR}",
        f"db_name = {LIVE}",
        f"dbfilter = ^{LIVE}$",
        "list_db = False",
        "proxy_mode = True",
        "http_interface = 127.0.0.1",
        "http_port = 8069",
        "gevent_port = 8072",
        f"workers = {SETTINGS['ODOO_WORKERS']}",
        "limit_time_cpu = 900",
        "limit_time_real = 900",
        "pg_path = /usr/lib/postgresql/18/bin",
    ]
    if has_addons():
        lines.append(f"addons_path = {ADDONS}")
    write_private(RUN_DIR / "odoo.conf", "\n".join(lines) + "\n")


def create_database():
    log("First start: creating the database, this takes a few minutes")
    env = child_env()
    env["SETUP_DATABASE"] = SETUP
    env["SETUP_LOGIN"] = SETTINGS["ODOO_ADMIN_LOGIN"]
    env["SETUP_PASSWORD"] = SETTINGS["ODOO_ADMIN_PASSWORD"]
    env["SETUP_COUNTRY"] = SETTINGS["ODOO_COUNTRY"]
    result = subprocess.run(
        [sys.executable, "-P", str(APP / "create_database.py")],
        env=env,
        stderr=subprocess.STDOUT,
    )
    if result.returncode:
        raise Failure("The database could not be created, check ODOO_COUNTRY and the lines above")
    odoo("db", "rename", SETUP, LIVE)


def adopt_setup_files():
    if filestore(SETUP).exists() and not filestore(LIVE).exists():
        filestore(SETUP).rename(filestore(LIVE))


def mark_installed():
    write_state("installed", {"installed": True})
    write_note("installed", {"installed": True})


def require_unused_bucket():
    try:
        newest = storage.latest(storage.Storage().names())
    except Failure as error:
        raise Failure(
            "There is no database yet and the bucket could not be checked for earlier backups, "
            f"so nothing is created. Check the bucket variables and redeploy: {error}"
        ) from None
    if newest:
        raise Failure(
            f"There is no database but the bucket holds {newest}. Set RESTORE_BACKUP=latest "
            "to bring it back, or empty the bucket folder odoo-backups to start empty"
        )


def require_ready():
    if LIVE not in databases():
        raise Failure(f"There is no database named {LIVE}, so Odoo is not started")
    ready = "SELECT 1 FROM ir_module_module WHERE name = 'base' AND state IN ('installed', 'to upgrade')"
    if not query(LIVE, ready):
        raise Failure(f"Database {LIVE} was never set up, so Odoo is not started")
    if not query(LIVE, "SELECT 1 FROM res_users LIMIT 1"):
        raise Failure(f"Database {LIVE} has no users, so Odoo is not started")
    try:
        require_files(LIVE)
    except Failure as error:
        raise Failure(
            f"{error}. The Odoo volume was lost or replaced. Set RESTORE_BACKUP to the name of a "
            "backup file in the bucket, or set ALLOW_MISSING_FILES=yes to start without the files"
        ) from None


def prepare_database():
    create_notes()
    restore.finish_interrupted()
    present = databases()
    has_live = LIVE in present
    if has_live and SETUP not in present:
        adopt_setup_files()
    if not has_live and not SETTINGS["RESTORE_BACKUP"]:
        if read_state("installed") or read_note("installed"):
            raise Failure(
                "The database is gone but this volume was used before. Set RESTORE_BACKUP=latest "
                "to bring back the newest backup"
            )
        if SETUP not in present:
            require_unused_bucket()
        create_database()
        has_live = True
    if has_live:
        mark_installed()
    if restore.handle_request(has_live):
        mark_installed()
    require_ready()


def backup_due(state, hour, now):
    slot = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if slot > now:
        slot -= timedelta(days=1)
    if state.get("last_success", 0) >= slot.timestamp():
        return False
    return now.timestamp() - state.get("last_attempt", 0) >= RETRY_SECONDS


class Supervisor:
    def __init__(self):
        self.stopping = threading.Event()
        self.processes = {}
        self.backup = None

    def start(self, name, command, env):
        self.processes[name] = subprocess.Popen(
            command, env=env, stderr=subprocess.STDOUT
        )

    def start_all(self):
        port = 8072 if SETTINGS["ODOO_WORKERS"] else 8069
        self.start("Odoo", ["odoo"], child_env())
        self.start(
            "Caddy",
            ["caddy", "run", "--config", str(APP / "Caddyfile"), "--adapter", "caddyfile"],
            {
                "PATH": os.environ["PATH"],
                "HOME": "/tmp",
                "PORT": str(SETTINGS["PORT"]),
                "WEBSOCKET_PORT": str(port),
            },
        )

    def check_backup(self, started):
        if self.backup and self.backup.poll() is None:
            return
        if time.monotonic() - started < FIRST_BACKUP_DELAY:
            return
        now = datetime.now(timezone.utc)
        if backup_due(read_state("backup"), SETTINGS["BACKUP_HOUR_UTC"], now):
            self.backup = subprocess.Popen([sys.executable, str(APP / "backup.py")])

    def run(self):
        started = time.monotonic()
        while not self.stopping.wait(2):
            for name, process in self.processes.items():
                if process.poll() is not None:
                    log(f"{name} stopped with code {process.returncode}, the container restarts")
                    self.stop()
                    return 1
            self.check_backup(started)
        self.stop()
        return 0

    def stop(self):
        running = [p for p in (*self.processes.values(), self.backup) if p]
        for process in running:
            if process.poll() is None:
                process.terminate()
        deadline = time.monotonic() + 20
        for process in running:
            try:
                process.wait(max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def main():
    try:
        use_settings(read_settings(os.environ))
        ADDONS.mkdir(parents=True, exist_ok=True)
        write_odoo_conf()
        wait_for_postgres()
        prepare_database()
        save_settings()
    except (Failure, OSError, psycopg2.Error) as error:
        log(f"Cannot start: {error}")
        return 1
    supervisor = Supervisor()
    signal.signal(signal.SIGTERM, lambda *_: supervisor.stopping.set())
    signal.signal(signal.SIGINT, lambda *_: supervisor.stopping.set())
    supervisor.start_all()
    return supervisor.run()


if __name__ == "__main__":
    sys.exit(main())
