# Ruby (via Kino)

[Kino](https://yaroslav.io/opensource/kino) is a Rack 3 web server for Ruby 4.0+ with a Rust Tokio/Hyper front end and Ractor-parallel Ruby workers.

This example intentionally uses a `Ractor.shareable_proc` and runs Kino in `:ractor` mode.

## Prerequisites

Ruby 4.1.0, the version pinned in the `Gemfile`. `brew install ruby` installs whatever Ruby Homebrew currently ships, which may not be 4.1.0, so use a version manager to select it, for example:

```bash
mise use ruby@4.1.0
```

Kino 0.8.2 is built from its source gem for Ruby 4.1.0; install a Rust toolchain, C build tools, and libclang on your development machine. The Dockerfile supplies these build prerequisites.

## Run locally

```bash
bundle install
bundle exec kino -C kino.rb config.ru
```

then visit http://localhost:3000

Kino can also verify whether the Rack app is Ractor-compatible:

```bash
bundle exec kino --check -C kino.rb config.ru
```

## Run in Docker

```bash
docker compose up --build --remove-orphans
```

then visit http://localhost:3000

&copy;2026 Stan Carver II

![Made in Texas](../_dashboard/www/assets/made-in-texas.png)
