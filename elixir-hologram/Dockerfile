# elixir-hologram/Dockerfile
FROM elixir:1.19-alpine

WORKDIR /app

RUN apk add --no-cache build-base git inotify-tools nodejs npm

# Hex and Rebar go to a shared MIX_HOME so the unprivileged user can use them.
ENV MIX_HOME=/opt/mix HEX_HOME=/opt/hex

ENV MIX_ENV=dev \
    HOLOGRAM_START=1 \
    PORT=4000

COPY mix.exs ./
RUN mix local.hex --force \
    && mix local.rebar --force \
    && mix deps.get \
    && mix deps.compile

COPY config ./config
COPY lib ./lib

RUN mix compile

RUN adduser -D -u 10001 app && chown -R app:app /app /opt/mix /opt/hex && rm -rf /tmp/mix_lock_*
USER app

EXPOSE 4000

CMD ["mix", "holo"]
