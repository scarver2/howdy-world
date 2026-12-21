# __ENDPOINT__/Dockerfile
FROM alpine:3.20
RUN apk add --no-cache lighttpd
COPY lighttpd.conf /etc/lighttpd/lighttpd.conf
COPY index.html /var/www/localhost/htdocs/index.html
EXPOSE 3000
USER lighttpd
CMD ["lighttpd", "-D", "-f", "/etc/lighttpd/lighttpd.conf"]
