# odin/Dockerfile

FROM primeimages/odin:dev-2025-12-ubuntu24.04 AS build

WORKDIR /app
COPY . .

RUN odin build main.odin -file -o:speed -out:server

FROM debian:bookworm-slim

WORKDIR /app
COPY --from=build /app/server .

RUN useradd --system --uid 10001 --no-create-home app && chown -R app:app /app
USER app
EXPOSE 6969

CMD ["./server"]
