# caddy/Dockerfile

FROM caddy:2.11.9-alpine

WORKDIR /srv

# Copy static files
COPY public/ /srv/

# Copy Caddy config
COPY Caddyfile /etc/caddy/Caddyfile

EXPOSE 8080
