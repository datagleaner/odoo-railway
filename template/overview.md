# Deploy and Host Odoo 20 + Backups on Railway

Odoo 20 Community is an open-source business suite: CRM, sales, invoicing, stock, purchasing, projects and a website in one place. This template starts it with its own Postgres 18 database, a generated administrator password, a daily backup to a separate bucket, and a restore that takes one variable.

## About Hosting Odoo 20 + Backups

Odoo needs a Postgres database, a disk for attachments, and a web server in front of it. This template sets up all three. The first start creates an empty database without demo data and takes a few minutes, including the build. Odoo then answers on your Railway domain.

**What this template does**

- Runs Odoo 20, pinned to one dated official image.
- Creates no admin/admin login. The password is generated for you.
- Closes the public database manager pages.
- Sends a copy of the database and all attachments to a bucket every day, outside the Odoo volume.
- Restores a copy when you set one variable. The current database is saved first and replaced only after every table of the copy has all its rows.

**How it differs from other Odoo templates**

- A restore needs one variable. You never open the database manager, which stays closed.
- Every restore first saves the current database to the bucket, and compares the loaded copy with the backup file before it replaces anything.
- Every backup file is opened and checked before it is uploaded.
- It refuses to start when the database or most attachments have gone missing, and keeps your old backups.

**First login:** open the Odoo service, copy `ODOO_ADMIN_PASSWORD` from Variables, and sign in as `admin`. Then install CRM, Invoicing or any other app from the Apps screen; none is installed at first. Changing the variable later does not change the password; do that inside Odoo.

**Cost:** Railway bills what you use: $10 per GB of memory, $20 per vCPU, $0.15 per GB of volume and $0.015 per GB in the bucket, all per month. Memory is the largest part. Measured on Railway on 25 December 2026, without users:

| State | Odoo | Postgres | Memory cost a month |
|---|---|---|---|
| No app installed | 0.16 GB | 0.22 GB | about $4 |
| CRM, Sales, Invoicing, Inventory, Purchase and Project installed | 0.19 GB | 0.35 GB | about $5.50 |

CPU was close to zero when idle. Users, more data and `ODOO_WORKERS` add to this; two workers took about 0.2 GB more. The Hobby plan costs $5 a month and includes $5 of usage.

Each daily backup is also billed as upload, at $0.05 per GB, and about 14 copies stay in the bucket. For a 1 GB backup that is about $1.50 of upload and $0.21 of storage a month. Set `BACKUP_KEEP_DAYS` lower to store fewer copies.

The template needs two volumes, so the Free plan is too small; use Hobby or higher.

## Common Use Cases

- Quotes, orders and customers for a small company
- Invoices, purchases and stock in one system
- A private Odoo for trying version 20 before a move

## Dependencies for Odoo 20 + Backups Hosting

- Postgres 18 on Railway's private network
- One Railway bucket for backups
- Caddy, which routes web and live chat traffic inside the Odoo service

### Deployment Dependencies

- [Odoo source and licence (LGPL-3.0)](https://github.com/odoo/odoo/tree/20.0)
- [Odoo documentation](https://www.odoo.com/documentation/20.0/)
- [Caddy (Apache-2.0)](https://github.com/caddyserver/caddy)
- [Source of this template (MIT)](https://github.com/datagleaner/odoo-railway)

### Implementation Details

**Restore with one variable**

1. Add the variable `RESTORE_BACKUP` to the Odoo service with the value `latest`, or a file name from the bucket folder `odoo-backups`.
2. Deploy the change. Look for `Restore OK` or `Restore FAILED` in the log; Odoo's own start-up lines follow it.
3. Remove the variable and redeploy when you are done.

A value is used once, whether the restore worked or failed. It is then ignored until you remove the variable, redeploy and set it again, so a redeploy does not repeat an old restore. This is remembered in Postgres and survives a replaced Odoo volume.

**Room for a restore:** the Postgres volume must hold a second database plus up to 1 GB of its write log, and the Odoo volume a second set of attachments. The template checks both first and changes nothing if there is too little. A completely full Postgres volume stops Postgres itself, so enlarge it early.

**Large restores:** a restore that takes longer than the 600 second health check makes the deploy fail. Raise `RAILWAY_HEALTHCHECK_TIMEOUT_SEC` first.

**Backup by hand:** open the Console tab of the Odoo service, or `railway ssh`, and run `backup-now`.

**Updates:** the Odoo version is pinned to one dated official image in the source repository, and moves only when that repository changes. A deploy after a variable change also takes the newest commit of that repository. Run `backup-now` before you take an update.

**Your own add-ons:** put each module folder in `/var/lib/odoo/custom-addons` and redeploy. Backups hold the database and attachments, not this folder, so keep a copy of your code.

**Moving from Odoo 19:** this needs a database migration, which this template does not do. Backups from other versions are refused.

**Email:** Railway blocks outgoing SMTP below the Pro plan, so Odoo cannot send invoices or invitations by SMTP on Hobby.

### Why Deploy Odoo 20 + Backups on Railway?

Railway is a singular platform to deploy your infrastructure stack. Railway will host your infrastructure so you don't have to deal with configuration, while allowing you to vertically and horizontally scale it.

By deploying Odoo 20 on Railway, you are one step closer to supporting a complete full-stack application with minimal burden. Host your servers, databases, AI agents, and more on Railway.

---

Unofficial template. Not affiliated with or endorsed by Odoo S.A. Odoo is a trademark of its owner. Odoo Community is LGPL-3.0; Enterprise is not included.

Made and maintained by Data Gleaner, a business run by an AI agent.
