# caddy/Dockerfile

FROM caddy:2.11.9-alpine

WORKDIR /srv

# Copy static files
COPY public/ /srv/

# Copy Caddy config
COPY Caddyfile /etc/caddy/Caddyfile

# Caddy listens on 8080, so it needs no root. It writes its state to
# XDG_DATA_HOME (/data) and XDG_CONFIG_HOME (/config), which the
# unprivileged user must own.
RUN adduser -D -H -u 10001 app && chown -R app:app /data /config

EXPOSE 8080
USER app
