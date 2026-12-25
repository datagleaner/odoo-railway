import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "../../app/create_database.py"


def test_password_reaches_odoo_but_not_the_process_list(tmp_path):
    fake = tmp_path / "odoo"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import json, os, subprocess, sys\n"
        "shown = subprocess.run(['ps', '-o', 'args=', '-p', str(os.getpid())],"
        " capture_output=True, text=True).stdout\n"
        "print(json.dumps([sys.argv, shown, 'SETUP_PASSWORD' in os.environ]))\n"
    )
    fake.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "SETUP_LOGIN": "admin",
        "SETUP_PASSWORD": "-generated-value",
        "SETUP_COUNTRY": "",
        "SETUP_DATABASE": "odoo_setup",
    }
    output = subprocess.run(
        [sys.executable, "-P", str(SCRIPT)], env=env, check=True, capture_output=True, text=True
    ).stdout
    arguments, shown, inherited = json.loads(output)
    assert arguments[1:] == [
        "db", "init", "--force", "--username=admin", "--password=-generated-value", "odoo_setup",
    ]
    assert "generated-value" not in shown and not inherited
