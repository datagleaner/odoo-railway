import base64
import http.cookiejar
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path

FOLDER = Path(__file__).resolve().parent
URL = "http://127.0.0.1:28418"
SECRET_NAMES = (
    "TEST_PG_PASSWORD",
    "TEST_ADMIN_PASSWORD",
    "TEST_MASTER_PASSWORD",
    "TEST_KEY_ID",
    "TEST_KEY_SECRET",
)
ENV = {**os.environ, **{name: secrets.token_hex(16) for name in SECRET_NAMES}}
LOGS = []


def compose(*args, check=True, data=None):
    return subprocess.run(
        ["docker", "compose", "-f", str(FOLDER / "compose.yml"), *args],
        env=ENV,
        check=check,
        input=data,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    ).stdout


def keep_logs():
    LOGS.append(compose("logs", "--no-color", "odoo", check=False))
    return LOGS[-1]


def wait_for_log(text, seconds=600):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if text in compose("logs", "--no-color", "odoo"):
            return
        time.sleep(1)
    raise AssertionError(f"not logged within {seconds} s: {text}")


def status(path):
    try:
        with urllib.request.urlopen(URL + path, timeout=20) as answer:
            return answer.status
    except urllib.error.HTTPError as error:
        return error.code
    except OSError:
        return 0


def wait_until_healthy(seconds=600):
    began = time.monotonic()
    while time.monotonic() - began < seconds:
        if status("/web/health") == 200:
            return round(time.monotonic() - began)
        time.sleep(2)
    raise AssertionError(f"not healthy within {seconds} s")


def recreate(**changes):
    keep_logs()
    ENV.update(changes)
    compose("up", "-d", "--force-recreate", "--no-deps", "odoo")
    return wait_until_healthy()


class Session:
    def __init__(self, password=None):
        jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        answer = self.post(
            "/web/session/authenticate",
            {
                "db": "odoo",
                "login": "admin",
                "password": password or ENV["TEST_ADMIN_PASSWORD"],
            },
        )
        self.uid = (answer.get("result") or {}).get("uid")

    def post(self, path, params):
        request = urllib.request.Request(
            URL + path,
            json.dumps({"jsonrpc": "2.0", "method": "call", "params": params}).encode(),
            {"Content-Type": "application/json"},
        )
        with self.opener.open(request, timeout=900) as answer:
            return json.load(answer)

    def call(self, model, method, *args, **kwargs):
        answer = self.post(
            f"/web/dataset/call_kw/{model}/{method}",
            {"model": model, "method": method, "args": args, "kwargs": kwargs},
        )
        assert "error" not in answer, answer["error"]["data"]["message"]
        return answer["result"]


def add_contact(session, name, content):
    partner = session.call("res.partner", "create", [{"name": name}])[0]
    session.call(
        "ir.attachment",
        "create",
        [
            {
                "name": f"{name}.bin",
                "res_model": "res.partner",
                "res_id": partner,
                "raw": base64.b64encode(content).decode(),
            }
        ],
    )
    return partner


def contact(session, name):
    found = session.call("res.partner", "search", [["name", "=", name]])
    if not found:
        return None
    files = session.call(
        "ir.attachment",
        "search_read",
        [["res_model", "=", "res.partner"], ["res_id", "=", found[0]]],
        fields=["raw"],
    )
    return base64.b64decode(files[0]["raw"]["content"]) if files else b""


def bucket(code):
    script = (
        "import sys; sys.path.insert(0, '/opt/odoo-railway')\n"
        "import common, storage\n"
        "common.use_settings(common.read_settings(__import__('os').environ))\n"
        "store = storage.Storage(); s3 = store.client\n"
    )
    return compose(
        "run", "--rm", "--no-deps", "-T", "--entrypoint", "python3", "odoo", "-", data=script + code
    )


def bucket_names():
    return set(bucket("print('NAMES', *store.names())").split("NAMES", 1)[1].split())


def memory():
    ids = compose("ps", "-q", "odoo", "postgres").split()
    return subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.MemUsage}}", *ids],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
    ).stdout.strip().replace("\n", "; ")


def passed(text):
    print(f"PASS {text}", flush=True)


def check_first_start():
    compose("up", "-d", "postgres", "s3")
    time.sleep(5)
    bucket("s3.create_bucket(Bucket='backups')")
    compose("up", "-d", "odoo")
    wait_for_log("creating the database")
    time.sleep(15)
    compose("kill", "-s", "KILL", "odoo")
    keep_logs()
    compose("up", "-d", "--force-recreate", "--no-deps", "odoo")
    seconds = wait_until_healthy()
    names = compose(
        "exec", "-T", "postgres", "psql", "-U", "odoo", "-d", "postgres", "-Atc",
        "SELECT datname FROM pg_database",
    ).split()
    assert "odoo" in names and "odoo_setup" not in names, names
    passed(f"first start killed, second start healthy after {seconds} s")


def check_access():
    assert Session().uid
    assert not Session("admin").uid
    for page in ("manager", "selector"):
        assert status(f"/web/database/{page}") == 404
    passed("generated password works, admin/admin fails, database pages are closed")


def check_versions():
    version = compose("exec", "-T", "odoo", "/usr/lib/postgresql/18/bin/pg_dump", "--version")
    assert " 18." in version, version
    for path in ("odoo-railway/LICENSE", "caddy/LICENSE"):
        compose("exec", "-T", "odoo", "test", "-s", f"/usr/share/doc/{path}")
    passed(f"dump client is {version.strip()}, licences are in the image")


def check_backup_and_restore():
    content = secrets.token_bytes(300_000)
    add_contact(Session(), "Kept contact", content)
    before = bucket_names()
    output = compose("exec", "-T", "odoo", "backup-now")
    assert "Backup OK" in output, output
    created = bucket_names() - before
    assert len(created) == 1, created
    session = Session()
    partner = session.call("res.partner", "search", [["name", "=", "Kept contact"]])
    files = session.call("ir.attachment", "search", [["res_id", "in", partner], ["res_model", "=", "res.partner"]])
    session.call("ir.attachment", "unlink", files)
    session.call("res.partner", "unlink", partner)
    assert contact(session, "Kept contact") is None
    recreate(TEST_RESTORE="latest")
    assert contact(Session(), "Kept contact") == content
    assert any(name.endswith("-before-restore.zip") for name in bucket_names())
    passed("backup and restore return the contact and its file byte for byte")
    return created.pop(), content


def check_no_second_restore(content):
    newer = secrets.token_bytes(1000)
    add_contact(Session(), "Newer contact", newer)
    compose("restart", "odoo")
    time.sleep(5)
    wait_until_healthy()
    assert contact(Session(), "Newer contact") == newer
    recreate()
    assert contact(Session(), "Newer contact") == newer
    assert contact(Session(), "Kept contact") == content
    passed("restart and new container keep newer data and files")
    return newer


def check_bad_backups(name, newer):
    bucket(
        "import io, json, zipfile\n"
        f"body = s3.get_object(Bucket='backups', Key='odoo-backups/{name}')['Body'].read()\n"
        "def put(key, data): s3.put_object(Bucket='backups', Key='odoo-backups/' + key, Body=data)\n"
        "put('corrupt.zip', body[: len(body) // 2])\n"
        "source = zipfile.ZipFile(io.BytesIO(body)); target = io.BytesIO()\n"
        "with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as copy:\n"
        "    for item in source.namelist():\n"
        "        data = source.read(item)\n"
        "        if item == 'manifest.json':\n"
        "            data = json.dumps({**json.loads(data), 'major_version': '19.0'}).encode()\n"
        "        copy.writestr(item, data)\n"
        "put('version.zip', target.getvalue())\n"
        "target = io.BytesIO()\n"
        "with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as copy:\n"
        "    for item in source.namelist():\n"
        "        data = source.read(item)\n"
        "        if item == 'dump.sql':\n"
        "            head, rest = data.split(b'COPY public.res_country (', 1)\n"
        "            columns, rows = rest.split(b'\\n', 1)\n"
        "            data = head + b'COPY public.res_country (' + columns + b'\\nx' + rows\n"
        "        copy.writestr(item, data)\n"
        "put('rows.zip', target.getvalue())\n"
    )
    for request, message in (
        ("corrupt.zip", "not a readable zip"),
        ("version.zip", "from Odoo 19.0"),
        ("missing.zip", "no backup named missing.zip"),
        ("rows.zip", "rows were loaded into public.res_country"),
    ):
        recreate(TEST_RESTORE=request)
        logs = keep_logs()
        assert "live database was not changed" in logs and message in logs, logs[-3000:]
        assert contact(Session(), "Newer contact") == newer
    passed("damaged, wrong-version, missing and partly loading backups leave the data alone")


def check_retention():
    bucket(
        "for key in ('odoo-backups/odoo-20.0-20200101-030000.zip', 'odoo-backups/notes.txt',\n"
        "            'other/odoo-20.0-20200101-030000.zip'):\n"
        "    s3.put_object(Bucket='backups', Key=key, Body=b'x')\n"
    )
    assert "Backup OK" in compose("exec", "-T", "odoo", "backup-now")
    names = bucket_names()
    assert "odoo-20.0-20200101-030000.zip" not in names and "notes.txt" in names
    bucket("s3.head_object(Bucket='backups', Key='other/odoo-20.0-20200101-030000.zip')")
    passed("only our own expired backup was removed")


def check_unreachable_bucket(newer):
    recreate(TEST_RESTORE="", TEST_ENDPOINT="http://127.0.0.1:9")
    output = compose("exec", "-T", "odoo", "backup-now", check=False)
    assert "Backup FAILED" in output, output
    assert contact(Session(), "Newer contact") == newer
    passed("Odoo keeps running without the bucket and the failure is logged")


def websocket_status():
    target = urllib.parse.urlsplit(URL)
    kind = HTTPSConnection if target.scheme == "https" else HTTPConnection
    connection = kind(target.netloc, timeout=20)
    try:
        connection.request(
            "GET",
            "/websocket",
            headers={
                "Connection": "Upgrade",
                "Upgrade": "websocket",
                "Sec-WebSocket-Version": "13",
                "Sec-WebSocket-Key": base64.b64encode(secrets.token_bytes(16)).decode(),
                "Origin": URL,
            },
        )
        return connection.getresponse().status
    finally:
        connection.close()


def cpu_seconds():
    text = compose("exec", "-T", "odoo", "cat", "/sys/fs/cgroup/cpu.stat")
    return int(text.split("usage_usec", 1)[1].split()[0]) / 1_000_000


def check_lost_files(name, content):
    compose("stop", "odoo")
    compose(
        "run", "--rm", "--no-deps", "-T", "--entrypoint", "bash", "odoo", "-c",
        "rm -rf /var/lib/odoo/filestore /var/lib/odoo/.odoo-railway",
    )
    keep_logs()
    compose("up", "-d", "--force-recreate", "--no-deps", "odoo")
    wait_for_log("The Odoo volume was lost or replaced")
    assert status("/web/health") == 0
    recreate(TEST_RESTORE=name)
    assert contact(Session(), "Kept contact") == content
    passed("missing files stop the start and a named backup repairs them")


def check_workers():
    time.sleep(60)
    began, used = time.monotonic(), cpu_seconds()
    time.sleep(120)
    share = (cpu_seconds() - used) / (time.monotonic() - began)
    print(f"IDLE 0 workers: {memory()}; Odoo container {share:.4f} vCPU", flush=True)
    assert websocket_status() == 101
    recreate(TEST_WORKERS="2", TEST_ENDPOINT="http://s3:5000")
    assert Session().uid and websocket_status() == 101
    time.sleep(60)
    print(f"MEMORY 2 workers: {memory()}", flush=True)
    passed("web and websocket work with 0 and 2 workers")


def check_logs():
    keep_logs()
    everything = "".join(LOGS)
    assert not [name for name in SECRET_NAMES if ENV[name] in everything]
    passed("no secret in any log")


def main():
    try:
        check_first_start()
        check_versions()
        check_access()
        name, content = check_backup_and_restore()
        newer = check_no_second_restore(content)
        check_bad_backups(name, newer)
        check_retention()
        check_unreachable_bucket(newer)
        check_workers()
        check_lost_files(name, content)
        check_logs()
        return 0
    except Exception:
        text = keep_logs()[-8000:]
        for secret in SECRET_NAMES:
            text = text.replace(ENV[secret], "***")
        print(text, flush=True)
        raise
    finally:
        compose("down", "--volumes", check=False)


if __name__ == "__main__":
    sys.exit(main())
