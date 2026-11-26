# SPDX-License-Identifier: MIT
# Postgres 17 + pgvector from Debian packages, on the same base image as the application (no other image is pulled).
FROM python:3.12-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-17 postgresql-17-pgvector gosu \
 && rm -rf /var/lib/apt/lists/* /var/lib/postgresql/17
ENV PGDATA=/var/lib/quotedesk/pgdata PATH=/usr/lib/postgresql/17/bin:$PATH
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 755 /usr/local/bin/entrypoint.sh && mkdir -p /var/lib/quotedesk && chown postgres:postgres /var/lib/quotedesk
VOLUME /var/lib/quotedesk
EXPOSE 5432
HEALTHCHECK --interval=5s --timeout=3s --start-period=20s --retries=12 CMD pg_isready -h 127.0.0.1 -U quotedesk -d quotedesk || exit 1
STOPSIGNAL SIGINT
ENTRYPOINT ["entrypoint.sh"]
