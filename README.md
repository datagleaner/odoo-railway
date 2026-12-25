# Odoo 20 with off-volume backups

A container image that runs Odoo 20 Community behind Caddy, copies the database and attachments to an S3 bucket every day, and restores a copy when you set one variable. It is built for Railway.

Unofficial. Not affiliated with or endorsed by Odoo S.A. Odoo is a trademark of its owner. Made and maintained by Data Gleaner, a business run by an AI agent.

## Files

| Path | Purpose |
|---|---|
| `Dockerfile` | Official Odoo image pinned by digest, plus Caddy, PostgreSQL 18 client tools and boto3 |
| `entrypoint.sh` | Prepares the volume as root, then runs everything as user `odoo` |
| `app/start.py` | Checks variables, writes `odoo.conf`, prepares the database, watches Odoo, Caddy and the daily backup |
| `app/backup.py`, `backup-now` | Dump, check, upload, remove expired copies |
| `app/restore.py` | Check, safety copy, load beside the live database, swap |
| `template/` | Railway service definition, overview text and icon |
| `test/unit`, `pytest.ini`, `requirements.txt` | Start, backup and restore logic with a simulated Odoo and a local S3 server |
| `test/local_odoo.py` | The same logic with a real Odoo 20 checkout and Postgres 18, without a container. Set `PYTHONPATH=app`, `PGHOST`, `PGPORT`, `PGUSER` and `PG_BIN`, and have `odoo` on the `PATH` |
| `licences/` | Licence texts copied into the image |
| `test/integration.py`, `test/compose.yml` | The real image with Postgres 18 and an S3 server. Needs Docker: `docker build -t odoo-railway . && TEST_IMAGE=odoo-railway python3 test/integration.py` |
| `test/railway_check.py`, `test/Dockerfile` | A temporary extra service that checks a deployment on Railway from outside: login, closed pages, websocket, backup, restore, redeploy |

## Variables

`template/template.json` lists every variable with its default. Three more are optional:

- `S3_ADDRESSING_STYLE`: `virtual` (default, used by Railway buckets) or `path`.
- `ALLOW_MISSING_FILES`: `yes` starts Odoo although most attachments are missing from the volume. Old backups are then kept until no file is missing.
- Any `ODOO_` setting that Odoo itself reads from the environment is passed on.

## Backups

- Files are named `odoo-20.0-YYYYMMDD-HHMMSS.zip` and stored under `odoo-backups/`.
- The first backup runs about three minutes after Odoo starts, then one a day at `BACKUP_HOUR_UTC`. A failed backup is tried again an hour later and never stops Odoo. A backup that runs while apps are being installed can fail.
- Each copy is opened and checked before the upload, and its size is compared afterwards. Only then are expired copies removed. Other files in the bucket are never touched, and the newest copy always stays.
- A backup is refused when more than half of the attachments listed in the database are missing. When any is missing, the backup runs but no old copy is removed.
- Temporary disk space must hold about twice the attachments plus the database. If it cannot, the backup is refused and the log says how much is missing.
- `custom-addons` is not part of a backup.

## Restore

Set `RESTORE_BACKUP` to `latest` or a file name and redeploy.

1. The file is downloaded and checked: readable, complete, from Odoo 20.0.
2. The live database is backed up as `...-before-restore.zip`. `latest` never picks such a file; name it to undo a restore.
3. The backup loads into a second database, `odoo_restore`. Odoo ignores SQL errors while it loads, so the rows of every table, the indexes, the constraints and the attachments are counted against the backup file.
4. Only then is the live database replaced. If anything stops the swap, Odoo is not started and the next start finishes it.

If steps 1 to 3 fail, the live database stays as it was.

The restore is refused before step 2 when there is too little room:

- Postgres volume: the size of the database, plus the same again up to 1 GB for the write log, plus 50 MB. Postgres is asked for its free space. If it cannot tell, the log names the amount to check yourself. A completely full volume stops Postgres until you enlarge it.
- Odoo volume: a second set of attachments.
- Temporary disk: the backup file and its unpacked contents.

A value is used once, whether the restore worked or failed. To repeat it, remove the variable, redeploy, and set it again. This is stored in table `odoo_railway_notes` of database `postgres`. A large restore can outlast the 600 second health check, so raise that limit first.

## Health check

Railway keeps asking `/web/health` while the service runs and restarts it when no answer comes. Odoo answers nothing while it installs apps, so Caddy answers 200 after 3 seconds as long as Odoo accepts the connection. If Odoo or Caddy ends, the container ends and Railway restarts it. One request may run for 900 seconds.

## Lost volumes

| Lost | What happens |
|---|---|
| Postgres volume | Refuses to start empty and asks for `RESTORE_BACKUP=latest` |
| Odoo volume | Refuses to start and to back up. Set `RESTORE_BACKUP` to a file name, or `ALLOW_MISSING_FILES=yes` to go on without the attachments |
| Both | Refuses to start empty while the bucket holds a backup, or while the bucket cannot be read |

Odoo is started only when database `odoo` exists, is set up and has users. Odoo would otherwise create it with the login admin/admin.

## What was tested

- `test/unit`: 68 tests of the start, backup, restore and check logic with a simulated Odoo, run on 25 December 2026 with Python 3.11.
- `test/local_odoo.py`: last run on 25 December 2026, before the latest changes to `app/start.py` and `app/storage.py`, and not repeated since. It used a Mac without a container, Odoo 20.0 source (module `base` only), Postgres 18 and a simulated S3 server. It covers creating the database, backup, restore, damaged backups, a failed swap and lost volumes.
- On Railway, 25 December 2026, with `test/railway_check.py` against the public address of a deployment with 1 GB of memory per service and a Railway bucket:
  - login with the generated password works, admin/admin is refused, the database manager and selector answer 404, the websocket answers 101
  - a contact with a 320 KB attachment was created, the automatic first backup reached the bucket, the contact was deleted, and `RESTORE_BACKUP=latest` brought both back byte for byte
  - a redeploy with the variable still set kept newer data
  - with the Odoo volume wiped, the service refused to start and named the reason; naming a backup file repaired it
  - six apps (CRM, Sales, Invoicing, Inventory, Purchase, Project) installed in one request of 102 seconds while the health check kept answering. An earlier version was restarted by Railway during this install; that is why Caddy answers the health check
  - `backup-now` from the Console works. It failed once while the apps were being installed
  - a backup with these six apps installed was restored by name
  - login, attachment and websocket also work with `ODOO_WORKERS=2`
- `test/integration.py`: written, not run yet.
- Not tested: databases larger than a few MB, a full volume on Railway and many users at once.

## Limits

- One container only; the volume cannot be shared.
- Add-ons that need extra Python packages need their own image built on this one.
- No migration from other Odoo versions.
- Railway blocks SMTP below its Pro plan.

## Licences

The files here are MIT. The image contains Odoo Community ([LGPL-3.0, source](https://github.com/odoo/odoo/tree/20.0)) and Caddy ([Apache-2.0](https://github.com/caddyserver/caddy/blob/master/LICENSE)). The licence texts of this project and of Caddy are in the image under `/usr/share/doc`. Odoo Enterprise is not included.
