ARG CADDY_BASE=caddy:2.11.9-alpine
FROM ${CADDY_BASE}
# Replace any vendor executable file capabilities; HTTPS listens on an unprivileged port.
RUN cp /usr/bin/caddy /tmp/caddy-unprivileged && mv /tmp/caddy-unprivileged /usr/bin/caddy && chmod 0755 /usr/bin/caddy
RUN addgroup -S -g 10001 eop && adduser -S -D -H -u 10001 -G eop eop \
    && mkdir -p /data /config && chown -R 10001:10001 /data /config
COPY ops/caddy/Caddyfile /etc/caddy/Caddyfile
USER 10001:10001
