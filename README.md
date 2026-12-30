![Howdy World](./_dashboard/www/assets/howdy-world.png)

# Howdy World

Howdy World is a web server demonstration of many software languages and frameworks. It uses NGINX as a reverse-proxy and Docker for deployment. It's _Hello World_ Texas-style!

## Usage

From the root of this repository, launch the Dockerized containers, then visit http://localhost.

```bash
bin/up
open http://howdy.localhost
```
The page will open with a list of endpoints of the currently supported languages, each clickable to demonstrate NGINX' reverse proxy functionality.

The root lifecycle commands (`bin/build`, `bin/up`, `bin/down`, and `bin/logs`,
including start/stop/restart aliases) and `bin/doctor` use only a local Unix
Docker socket. Explicit `HOWDY_CI_DOCKER_CONTEXT` takes priority; otherwise
a single ambient `DOCKER_HOST` or `DOCKER_CONTEXT` is honored only when it
resolves to a local Unix socket. Without either, the saved context is used.
Ambiguous or non-Unix targets are refused before daemon operations.
Builds use disposable local builder state; logs and teardown do not depend on
allocating that state. Compose dotenv loading is disabled to prevent hidden
build routing. If a dotenv file may have selected your existing project's
name, export the intended `COMPOSE_PROJECT_NAME` explicitly (not a guessed
default) before running any lifecycle command. For example, select a known
local context and project with
`HOWDY_CI_DOCKER_CONTEXT=default COMPOSE_PROJECT_NAME=howdy-world bin/up`.
This is protection against accidental remote use, not an access boundary.

### Remote Docker hosts

The scripts here only use local Docker. To run Howdy World on a remote host, keep that host's Compose overlay, addresses and access details in a private repository.

### Supported Servers, Languages and Frameworks.

* .NET
    * [ASP.NET](./dotnet-aspnet)
* [Astro](./astro)
* [Caddy](./caddy)
* [Clojure](./clojure)
* Crystal
    * [Crystal Kemal](crystal-kemal)
* Elixir
    * [Bandit](./elixir-bandit)
    * [Phoenix](./elixir-phoenix)
* [Go](./go)
    * [Fiber](./go-fiber)
* Java
    * [Spring Boot](./java-spring-boot)
* [JavaScript](./javascript)
    * [Inertia](./javascript-inertia)
    * [jQuery](./javascript-jquery)
    * [Node.js (native HTTP)](./javascript-node)
    * [React](./javascript-react)
    * [Stimulus](./javascript-stimulus)
    * [Vue](./javascript-vue)
* [NGINX](./_infrastructure/proxy/nginx) (static HTML file)
* [Odin](./odin)
    * [Odin HTTP](./odin-http) (not working)
* [PHP](./php)
* Python
    * [FastAPI](./python-fastapi)
* Ruby
    * [Falcon](./ruby-falcon)
    * [Hanami](./ruby-hanami)
    * [Kino](./ruby-kino)
    * [Passenger](./ruby-passenger)
    * [Rage](./ruby-rage)
    * [Ruby on Rails](./ruby-on-rails)
    * [WEBrick](./ruby-webrick)
* Rust
    * [Leptos](./rust-leptos)
    * [Topcoat](./rust-topcoat)
* [Zig](./zig)

&copy;2026 [Stan Carver II](http://stancarver.com)

![Made in Texas](./_dashboard/www/assets/made-in-texas.png)
