FROM caddy:2.11.9@sha256:ba5419d52b77fc3e52d78418342ed27f009d9d36dbae790d12a5dfbbde1b4ab7 AS caddy

FROM odoo:20.0-20261215@sha256:6db78f0b6876775dca62bd693b847e589b0c6b9c49ff5dea3a805c0f614d0655
LABEL org.opencontainers.image.source="https://github.com/datagleaner/odoo-railway" \
      org.opencontainers.image.description="Unofficial Odoo 20 Community image with off-volume backups and restore" \
      org.opencontainers.image.licenses="MIT AND LGPL-3.0-only AND Apache-2.0"
USER root
RUN --mount=type=bind,from=caddy,source=/usr/bin/caddy,target=/mnt/caddy \
    cp /mnt/caddy /usr/local/bin/caddy \
    && chmod 755 /usr/local/bin/caddy \
    && echo 'deb [signed-by=/etc/apt/trusted.gpg.d/pgdg.gpg.asc] http://apt.postgresql.org/pub/repos/apt/ noble-pgdg main' > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client-18 python3-boto3 tini \
    && rm -rf /etc/apt/sources.list.d/pgdg.list /var/lib/apt/lists/* \
    && /usr/lib/postgresql/18/bin/pg_dump --version \
    && caddy version
COPY Caddyfile /opt/odoo-railway/Caddyfile
COPY LICENSE /usr/share/doc/odoo-railway/LICENSE
COPY licences/caddy-Apache-2.0.txt /usr/share/doc/caddy/LICENSE
COPY app/ /opt/odoo-railway/
COPY --chmod=755 entrypoint.sh /opt/odoo-railway/entrypoint.sh
COPY --chmod=755 backup-now /usr/local/bin/backup-now
ENTRYPOINT ["/opt/odoo-railway/entrypoint.sh"]
