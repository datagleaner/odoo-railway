import subprocess
import sys
import threading
import time

import start

SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


def test_container_ends_when_one_process_dies(world):
    supervisor = start.Supervisor()
    supervisor.start("Odoo", SLEEP, None)
    supervisor.start("Caddy", [sys.executable, "-c", "raise SystemExit(3)"], None)
    assert supervisor.run() == 1
    assert supervisor.processes["Odoo"].poll() is not None


def test_stop_request_ends_every_process_cleanly(world):
    supervisor = start.Supervisor()
    supervisor.start("Odoo", SLEEP, None)
    supervisor.backup = subprocess.Popen(SLEEP)
    threading.Timer(0.5, supervisor.stopping.set).start()
    began = time.monotonic()
    assert supervisor.run() == 0
    assert time.monotonic() - began < 10
    assert supervisor.processes["Odoo"].poll() is not None
    assert supervisor.backup.poll() is not None
