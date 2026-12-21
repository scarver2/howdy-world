# Howdy from Rust [Leptos](https://www.leptos.dev)

A client-side rendered (CSR) Leptos app. [Trunk](https://trunkrs.dev) compiles it to WebAssembly, and lighttpd serves the static `dist/` output.

## Prerequisites

```bash
brew install rustup
rustup default stable
rustup target add wasm32-unknown-unknown
cargo install --locked trunk --version 0.21.14
```

## Run locally

```bash
trunk serve --open --public-url /
```

## Run with Docker

Development (rebuilds on file changes):

```bash
docker compose -f compose.dev.yml up --build
```

Then visit http://localhost:3000.

Production image:

```bash
docker compose up --build
```

Then visit http://localhost:3000/rust-leptos/ (or http://localhost:3000/). Behind the root NGINX proxy, it is served at `/rust-leptos/`.

&copy;2026 [Stan Carver II](http://stancarver.com)

![Made in Texas](https://raw.githubusercontent.com/scarver2/howdy-world/master/_dashboard/www/assets/made-in-texas.png)
