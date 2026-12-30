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

### Use Atlantis instead of local Docker

The Docker daemon runs on Atlantis; the Docker CLI and Compose plugin run on your workstation. Configure an SSH alias named `atlantis-docker` with key-only access and a pinned host key, then create the local context once:

```bash
docker context create atlantis --docker host=ssh://atlantis-docker
bin/atlantis info
bin/atlantis config
# The proxy and dashboard serve /; add the endpoints you want behind them.
bin/atlantis up infrastructure_proxy_nginx dashboard ruby-webrick
bin/atlantis doctor
```

`bin/atlantis` offers only these operations: `info`, `config`, `build [service…]`, `up [service…]`, `ps`, `logs [service]`, `down` and `doctor`. It always uses the `atlantis` context, the `howdy-world` project, `compose.yml` and [`compose.atlantis.yml`](./compose.atlantis.yml). It runs no raw Docker commands or project scripts, and it ignores `DOCKER_HOST`, `COMPOSE_FILE`, `COMPOSE_PROJECT_NAME`, `COMPOSE_PROFILES`, `BUILDX_BUILDER`, `BUILDX_CONFIG` and `BUILDKIT_HOST`. Service names must be ones `compose.yml` defines. Builds run on the `atlantis` context's own docker builder: before building, the wrapper asks buildx which builder is current for the context (`buildx inspect`, which starts nothing) and refuses unless it is that builder. Compose rejects the context's builder when it is named, so builds name none. The wrapper builds two services at a time and caps Compose at four parallel operations, because working on the whole stack at once opens more SSH connections than Atlantis accepts. `up` builds first, then starts with `--no-build`. If a build step stops making progress, interrupt it and run the same command again; finished images come from the cache. If a saved buildx builder is also named `atlantis`, `build` and `up` refuse to run rather than guess which builder would run. If another builder is current (after `docker buildx use`), run `docker --context atlantis buildx use atlantis`.

The overlay uses Compose's `!override` tag, so `bin/atlantis` needs the Docker Compose plugin at v2.24.4 or later, and refuses every operation, `down` included, on an older or unreadable one. Before taking over the shared stack from another workstation, run `bin/atlantis config` there. It parses the overlay, so a workstation that couldn't stop the stack finds out before it needs to.

Some endpoints are held: verified locally and in CI, but not authorized for Atlantis. They are the `profiles: [atlantis-held]` lines in [`compose.atlantis.yml`](./compose.atlantis.yml), one line each, and that is the only list. The overlay leaves them out of the project, `bin/atlantis` refuses to build or start one by name, and it stops if one still appears in the resolved project. Local and hosted root Compose include them. The dashboard marks them "(not on Atlantis yet)", because their links work only where they run; `bin/ci` checks that the list and the marks agree. Lifting a hold is separate from endpoint admission and from actual deployment.

A hold cannot be lifted by a PR label, a CI variable or a receipt added by that same PR.
After explicit Sheriff authorization, a **separate receipt-only PR** may add one endpoint
and the URL of the Sheriff's approval comment to [ATLANTIS_HOLD_AUTHORIZATIONS.json](./ATLANTIS_HOLD_AUTHORIZATIONS.json).
Reviewers must verify the linked approval and the endpoint before merging that receipt PR
under normal branch protections. CI checks the receipt's form, not the identity of the commenter.
Only a receipt already present on the exact PR base can permit a subsequent config-only PR:
remove the endpoint's hold line and dashboard marker, consume its receipt, and change
nothing else. CI will refuse missing or unconsumed receipts, service retirement and unregistered
endpoint changes in that PR. The manifest starts empty; it grants no current authorization.
Even a merged hold lift does not authorize contacting, updating or retiring the live Atlantis stack.

`bin/atlantis` guards against mistakes on your workstation. It is not an access boundary: what the SSH account can do on Atlantis is decided on Atlantis.

UGOS keeps host port 80 on Atlantis for its own web UI, so the overlay publishes the proxy on port **8088** instead (set `HOWDY_ATLANTIS_HTTP_PORT` to a port from 1024 to 65535 to pick another). `bin/atlantis doctor` checks that:
- the Atlantis daemon answers and the config renders;
- this project's own `infrastructure_proxy_nginx` and `dashboard` containers are running;
- that nginx container is the one publishing the port;
- `http://atlantis.local:<port>/`, sent to the SSH route's host, serves the Howdy World dashboard, with the transfer completing.

Each check needs its command to succeed as well as its output to match. curl runs with `-q`, so no curl config file can redirect the request. A 2xx from some other workload on that port fails the check. The dashboard is recognised by its page title, a light marker that it is Howdy World, not proof of which revision is running. The HTTP check is sent to the `atlantis-docker` SSH route's configured host name, which doctor reads with `ssh -G`. That evaluates your SSH config (including any `Match exec`) without connecting to the host. The check goes there with curl's `--connect-to`, keeping `atlantis.local` as the name, so an unrelated host answering for `atlantis.local` can't pass it. This binds the check to the configured name, not to an authenticated SSH peer or IP address: if DNS for that name changes, the check follows it. doctor fails on a route whose jump host or proxy command is anything other than `none`, checking each record on its own. A rejected endpoint is never printed, because it could carry a password. It also reports a **full stack** (every service running) or a **partial stack** (how many are). It doesn't check that every endpoint you started is healthy or up to date. The local `bin/doctor` uses the same selection and explicit-project rules as the local lifecycle commands; non-Unix sockets, including loopback TCP and named pipes, are not a supported lifecycle target.

Rather than typing Atlantis's address, add a DNS CNAME such as `howdy.<lan-domain>` that points at Atlantis, then open:

```bash
open http://howdy.<lan-domain>:8088/   # or the port you set in HOWDY_ATLANTIS_HTTP_PORT
```

The proxy answers any host name and sends relative redirects, so the CNAME and the port are kept. A CNAME only changes the name: it can't free port 80, which UGOS owns.

`bin/atlantis` checks that the context targets `ssh://atlantis-docker` and that the daemon responds **before** running an operation. It fails closed rather than falling back to OrbStack or local Docker. It does not change your global Docker context. Docker Compose sends local build contexts to the remote daemon, so building still reads source files locally but the build and containers run on Atlantis. Published ports bind on Atlantis, **not** localhost.

`compose.yml` gives every container a fixed name, so there is one Howdy World stack per daemon, and `bin/atlantis down` removes it for everyone using it. This documents a limit; it isolates nothing. `bin/atlantis` is for one operator working on the single shared stack, under whoever already has authorized custody of the Atlantis Howdy World workload. It is not qualified for concurrent use, is not a broker, and doesn't replace the restricted lifecycle and run-owned cleanup in the acceptance work (#65); concurrent or qualified runs go through that.

If `bin/atlantis info` reports `This account is currently not available`, SSH authentication succeeded but the remote Docker command cannot start. Tell the Atlantis administrator; `bin/atlantis` changes no permissions. Do not switch to a local daemon as a workaround.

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
