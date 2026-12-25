#!/bin/bash
set -euo pipefail
install -d -o odoo -g odoo -m 750 /var/lib/odoo
install -d -o odoo -g odoo -m 700 /run/odoo-railway
find /var/lib/odoo ! -user odoo -exec chown -h odoo:odoo {} +
export HOME=/var/lib/odoo
exec tini -s -- setpriv --reuid=odoo --regid=odoo --init-groups --no-new-privs \
    python3 /opt/odoo-railway/start.py
