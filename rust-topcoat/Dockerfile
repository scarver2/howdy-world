# rust-topcoat/Dockerfile
FROM rust:1.99.0-slim AS build
WORKDIR /app
COPY Cargo.toml Cargo.lock ./
COPY src ./src
RUN cargo build --release --locked

FROM debian:trixie-slim
COPY --from=build /app/target/release/rust-topcoat /usr/local/bin/rust-topcoat
USER 10001:10001
ENV HOST=0.0.0.0 PORT=3000
EXPOSE 3000
CMD ["rust-topcoat"]
