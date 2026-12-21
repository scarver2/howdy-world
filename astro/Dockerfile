# astro/Dockerfile
FROM node:24.24.0-alpine3.25 AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY astro.config.mjs ./
COPY src ./src
RUN npm run build

FROM alpine:3.20.10
# lighttpd pinned to its upstream version; the Alpine -rN revision may move.
RUN apk add --no-cache lighttpd=~1.4.85 \
  && mkdir -p /srv/www/astro /var/cache/lighttpd/compress \
  && chown -R lighttpd:lighttpd /srv/www /var/cache/lighttpd
COPY lighttpd.conf /etc/lighttpd/lighttpd.conf
COPY --from=build --chown=lighttpd:lighttpd /app/dist/ /srv/www/astro/
USER lighttpd
EXPOSE 8080
CMD ["lighttpd", "-D", "-f", "/etc/lighttpd/lighttpd.conf"]
