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
bin/atlantis compose config --quiet
bin/atlantis compose build ruby-on-rails
# Or use the existing project wrappers against the same daemon:
bin/atlantis -- bin/up --build -d
```

UGOS keeps host port 80 on Atlantis for its own web UI, so `bin/atlantis` adds [`compose.atlantis.yml`](./compose.atlantis.yml), which publishes the proxy on port **8088** instead (set `HOWDY_ATLANTIS_HTTP_PORT` to pick another). `bin/atlantis compose …` loads `compose.yml` plus that overlay unless you pass your own `-f`, and `bin/atlantis -- bin/…` passes it to the project wrappers.

Rather than typing Atlantis's address, add a DNS CNAME such as `howdy.<lan-domain>` that points at Atlantis, then open:

```bash
open http://howdy.<lan-domain>:8088/
```

The proxy answers any host name and sends relative redirects, so the CNAME and the port are kept. A CNAME only changes the name: it can't free port 80, which UGOS owns.

`bin/atlantis` checks that the context targets `ssh://atlantis-docker` and that the daemon responds **before** running a command. It fails closed rather than falling back to OrbStack or local Docker. It does not change your global Docker context. Docker Compose sends local build contexts to the remote daemon, so building still reads source files locally but the container/build workload runs on Atlantis. Published ports bind on Atlantis, **not** localhost; use the CNAME above, Atlantis's address or an explicitly configured tunnel. Bind mounts, if added later, resolve on the remote host. Avoid launching the entire stack on a shared host without coordinating ports and container names with other users.

If `bin/atlantis info` reports `This account is currently not available`, SSH authentication succeeded but the remote Docker SSH command cannot start; the Atlantis administrator must provide a working restricted Docker command/shell for that account. Do not switch to a local daemon as a workaround.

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
