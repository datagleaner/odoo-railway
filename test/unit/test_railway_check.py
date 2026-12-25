import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import railway_check as check


def test_every_phase_passes_against_a_simulated_deployment(monkeypatch, capsys):
    contacts, stored, events = {}, {}, {"down": 0, "lost": False}

    class Session:
        def __init__(self, password=None):
            self.uid = None if password else 2

        def call(self, model, method, *args):
            if method == "button_immediate_install":
                events["installed"] = True
            return [] if events.get("installed") else [7]

    def say(text):
        print(text)
        if "now set RESTORE" in text:
            contacts[check.KEPT] = check.CONTENT
            stored["odoo-20.0-20261225-040000-before-restore.zip"] = 1
        if "now redeploy" in text or "now replace" in text:
            events["down"] = 2
        if "now replace" in text:
            events["lost"] = True

    def status(path):
        if path != "/web/health":
            return 404
        if events["down"]:
            events["down"] -= 1
            return 0
        if events["lost"]:
            contacts.pop(check.NEWER, None)
        return 200

    def add_contact(session, name, content):
        contacts[name] = content
        stored["odoo-20.0-20261225-030000.zip"] = 1

    monkeypatch.setattr(check, "Session", Session)
    monkeypatch.setattr(check, "say", say)
    monkeypatch.setattr(check, "status", status)
    monkeypatch.setattr(check, "websocket_status", lambda: 101)
    monkeypatch.setattr(check, "objects", lambda: dict(stored))
    monkeypatch.setattr(check, "contact", lambda session, name: contacts.get(name))
    monkeypatch.setattr(check, "add_contact", add_contact)
    monkeypatch.setattr(check, "remove_contact", lambda name: contacts.pop(name, None))
    monkeypatch.setattr(check.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(check.time, "monotonic", iter(range(5000)).__next__)
    monkeypatch.setitem(check.integration.ENV, "TEST_ADMIN_PASSWORD", "")
    monkeypatch.setenv("CHECK_URL", "https://odoo.example.com/")
    monkeypatch.setenv("ODOO_ADMIN_PASSWORD", "generated-value")
    assert check.main() == 0
    output = capsys.readouterr().out
    assert "ALL PASSED" in output and "generated-value" not in output
