![Howdy World](https://raw.githubusercontent.com/scarver2/howdy-world/master/_dashboard/www/assets/howdy-world.png)

# Howdy World

Howdy World is a web server demonstration of many software languages and frameworks. It uses NGINX as a reverse-proxy and Docker for deployment. It's _Hello World_ Texas-style!

## Usage

From the root of this repository, launch the Dockerized containers, then visit http://localhost.

```bash
bin/up
open http://howdy.localhost
```
The page will open with a list of endpoints of the currently supported languages, each clickable to demonstrate NGINX' reverse proxy functionality.

### Use Atlantis instead of local Docker

The Docker daemon runs on Atlantis; the Docker CLI and Compose plugin run on your workstation. Configure an SSH alias named `atlantis-docker` with key-only access and a pinned host key, then create the local context once:

```bash
docker context create atlantis --docker host=ssh://atlantis-docker
bin/atlantis info
bin/atlantis config
bin/atlantis up ruby-webrick
bin/atlantis doctor
```

`bin/atlantis` offers only these operations: `info`, `config`, `build [service…]`, `up [service…]`, `ps`, `logs [service]`, `down` and `doctor`. It always uses the `atlantis` context, the `howdy-world` project, `compose.yml` and [`compose.atlantis.yml`](./compose.atlantis.yml). It runs no raw Docker commands or project scripts, and it ignores `DOCKER_HOST`, `COMPOSE_FILE`, `COMPOSE_PROJECT_NAME` and `COMPOSE_PROFILES`. Service names must be ones `compose.yml` defines.

UGOS keeps host port 80 on Atlantis for its own web UI, so the overlay publishes the proxy on port **8088** instead (set `HOWDY_ATLANTIS_HTTP_PORT` to a port from 1024 to 65535 to pick another). `bin/atlantis doctor` checks the Atlantis daemon, that config renders, that this project has running containers and that `http://atlantis.local:<port>/` answers; it never counts a local response. The local `bin/doctor` refuses to run when the active Docker daemon is Atlantis.

Rather than typing Atlantis's address, add a DNS CNAME such as `howdy.<lan-domain>` that points at Atlantis, then open:

```bash
open http://howdy.<lan-domain>:8088/
```

The proxy answers any host name and sends relative redirects, so the CNAME and the port are kept. A CNAME only changes the name: it can't free port 80, which UGOS owns.

`bin/atlantis` checks that the context targets `ssh://atlantis-docker` and that the daemon responds **before** running an operation. It fails closed rather than falling back to OrbStack or local Docker. It does not change your global Docker context. Docker Compose sends local build contexts to the remote daemon, so building still reads source files locally but the build and containers run on Atlantis. Published ports bind on Atlantis, **not** localhost.

`compose.yml` gives every container a fixed name, so there is one Howdy World stack per daemon, and `bin/atlantis down` removes it for everyone using it. Coordinate before running `up` or `down` on the shared host; concurrent stacks are not supported.

If `bin/atlantis info` reports `This account is currently not available`, SSH authentication succeeded but the remote Docker command cannot start. Tell the Atlantis administrator; `bin/atlantis` changes no permissions. Do not switch to a local daemon as a workaround.

### Supported Servers, Languages and Frameworks.

* [.NET](./dotnet)
    * [ASP.NET](./dotnet-aspnet)
* [Caddy](./caddy)
* [Clojure](./clojure)
* Crystal
    * [Crystal Kemal](crystal-kemal)
* Elixir
    * [Bandit](./elixir-bandit)
    * [Phoenix](./elixir-phoenix)
* [Go](./go)
* Java
    * [Spring Boot](./java-spring-boot)
* [JavaScript](./javascript)
    * [Inertia](./javascript-inertia)
    * [jQuery](./javascript-jquery)
    * [React](./javascript-react)
    * [Stimulus](./javascript-stimulus)
    * [Vue](./javascript-vue)
* [NGINX](./nginx) (static HTML file)
* [Odin](./odin)
    * [Odin HTTP](./odin-http) (not working)
* [PHP](./php)
* [Python](./python)
    * [FastAPI](./python-fastapi)
* Ruby
    * [Falcon](./ruby-falcon)
    * [Rage](./ruby-rage)
    * [Ruby on Rails](./ruby-on-rails)
    * [Sinatra](./ruby-sinatra)
    * [WEBrick](./ruby-webrick)
* [Rust](./rust)
    * [Leptos](./rust-leptos)
* [Zig](./zig)

&copy;2026 [Stan Carver II](http://stancarver.com)

![Made in Texas](https://raw.githubusercontent.com/scarver2/howdy-world/master/_dashboard/www/assets/made-in-texas.png)
