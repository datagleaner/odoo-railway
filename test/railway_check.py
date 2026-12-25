import hashlib
import os
import sys
import threading
import time

import boto3
from botocore.config import Config

import integration
from integration import Session, add_contact, contact, status, websocket_status

FOLDER = "odoo-backups/"
KEPT = "Kept contact"
NEWER = "Newer contact"
CONTENT = b"".join(hashlib.sha256(str(n).encode()).digest() for n in range(10_000))
PHASES = ("first", "restore", "redeploy", "lost", "apps")
APPS = ("crm", "sale_management", "account", "stock", "purchase", "project")


def say(text):
    print(f"{time.strftime('%H:%M:%S')} {text}", flush=True)


def wait(purpose, ready, seconds=3600, pause=3):
    say(f"WAIT {purpose}")
    began = time.monotonic()
    while time.monotonic() - began < seconds:
        try:
            value = ready()
        except (OSError, ValueError):
            value = None
        if value:
            say(f"DONE {purpose}, {time.monotonic() - began:.0f} s")
            return value
        time.sleep(pause)
    raise AssertionError(f"not reached within {seconds} s: {purpose}")


def healthy():
    return status("/web/health") == 200


def down():
    return not healthy()


def objects():
    client = boto3.client(
        "s3",
        endpoint_url=os.environ["ENDPOINT"],
        region_name=os.environ["REGION"],
        aws_access_key_id=os.environ["ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["SECRET_ACCESS_KEY"],
        config=Config(s3={"addressing_style": "virtual"}),
    )
    found = client.list_objects_v2(Bucket=os.environ["BUCKET"], Prefix=FOLDER)
    return {item["Key"][len(FOLDER):]: item["Size"] for item in found.get("Contents", [])}


def remove_contact(name):
    session = Session()
    found = session.call("res.partner", "search", [["name", "=", name]])
    files = session.call(
        "ir.attachment", "search", [["res_id", "in", found], ["res_model", "=", "res.partner"]]
    )
    if files:
        session.call("ir.attachment", "unlink", files)
    if found:
        session.call("res.partner", "unlink", found)
    assert contact(session, name) is None


def check_first():
    wait("Odoo answers", healthy)
    assert Session().uid
    say("PASS login with the generated password")
    assert not Session("admin").uid
    say("PASS admin/admin is refused")
    for page in ("manager", "selector"):
        assert status(f"/web/database/{page}") == 404
    say("PASS database manager and selector answer 404")
    answer = websocket_status()
    assert answer == 101, answer
    say("PASS websocket answers 101")
    remove_contact(KEPT)
    earlier = set(objects())
    add_contact(Session(), KEPT, CONTENT)
    assert contact(Session(), KEPT) == CONTENT
    say(f"PASS contact with a {len(CONTENT)} byte attachment created")
    created = wait("a new backup in the bucket", lambda: objects().keys() - earlier)
    say(f"PASS backup in the bucket: {[(n, objects()[n]) for n in sorted(created)]}")
    remove_contact(KEPT)
    say("PASS contact and attachment deleted, now set RESTORE_BACKUP=latest")


def check_restore():
    wait("the contact is back", lambda: healthy() and contact(Session(), KEPT))
    assert contact(Session(), KEPT) == CONTENT
    assert any(name.endswith("-before-restore.zip") for name in objects())
    say("PASS contact and attachment are back byte for byte, safety copy is in the bucket")
    add_contact(Session(), NEWER, CONTENT[:1000])
    say("PASS newer contact created, now redeploy")


def check_redeploy():
    wait("Odoo stops for the redeploy", down, pause=1)
    wait("Odoo answers after the redeploy", healthy)
    assert contact(Session(), NEWER) == CONTENT[:1000]
    assert contact(Session(), KEPT) == CONTENT
    say("PASS redeploy keeps newer data and files, now replace the Odoo volume")


def check_lost():
    wait("Odoo stops for the volume change", down, pause=1)
    wait("the named backup is live", lambda: healthy() and not contact(Session(), NEWER))
    assert contact(Session(), KEPT) == CONTENT
    say("PASS a named backup repairs a lost Odoo volume")


def missing_apps():
    return Session().call(
        "ir.module.module", "search", [["name", "in", APPS], ["state", "!=", "installed"]]
    )


def check_apps():
    began = time.monotonic()
    assert missing_apps(), "the apps are installed already"
    finished = threading.Event()
    answers = []

    def watch_health():
        while True:
            asked = time.monotonic()
            answers.append((status("/web/health"), time.monotonic() - asked))
            if finished.wait(5):
                break

    watcher = threading.Thread(target=watch_health)
    watcher.start()
    try:
        Session().call("ir.module.module", "button_immediate_install", missing_apps())
    finally:
        finished.set()
        watcher.join()
    assert not missing_apps()
    say(f"PASS {len(APPS)} apps installed in {time.monotonic() - began:.0f} s")
    refused = [code for code, _ in answers if code != 200]
    slowest = max(seconds for _, seconds in answers)
    assert not refused and slowest < 10, (refused, slowest)
    say(f"PASS {len(answers)} health checks during the install, slowest {slowest:.1f} s")


def main():
    integration.URL = os.environ["CHECK_URL"].rstrip("/")
    integration.ENV["TEST_ADMIN_PASSWORD"] = os.environ["ODOO_ADMIN_PASSWORD"]
    first = PHASES.index(os.environ.get("CHECK_FROM") or "first")
    for phase in PHASES[first:]:
        say(f"PHASE {phase}")
        globals()[f"check_{phase}"]()
    say("ALL PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
