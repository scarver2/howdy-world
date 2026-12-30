<!-- javascript-node/README.md -->
# Node.js (native HTTP)

A dependency-free server using Node.js's built-in `node:http` API. Unlike the
browser-only JavaScript endpoint, this renders HTML on the server. There are
no external assets, framework packages or database.

The pinned runtime is [Node.js 24.24.0 LTS](https://nodejs.org/en/blog/release/v24.24.0).
The server uses [native HTTP](https://nodejs.org/download/docs/v24.24.0/api/http.html)
and the [built-in test runner](https://nodejs.org/download/docs/v24.24.0/api/test.html).

## Native development

Install Node.js 24.24.0 (with npm), then run from this directory:

```sh
bin/doctor
bin/setup
bin/lint
bin/test
PORT=3035 npm run dev
```

The native server binds to loopback by default; each test uses an ephemeral
loopback port. The development command watches the JavaScript source.

## Containers

A local Unix Docker context is required; remote Docker contexts are refused
by the endpoint scripts. Select your intended local context with
`HOWDY_CI_DOCKER_CONTEXT` (highest priority), a single ambient local
`DOCKER_HOST` or `DOCKER_CONTEXT`, or the saved context. Ambiguous targets
are refused. Builds use the selected daemon's default builder with
a disposable Buildx state directory; configured remote builders, explicit
`--builder` overrides, inherited Bake settings and automatic Compose dotenv
loading are not used. Logs and teardown do not require Buildx state.
If a dotenv file may have supplied the project name, explicitly export the
intended `COMPOSE_PROJECT_NAME` first. Never point these scripts at a shared remote host.

```sh
bin/run                       # development, with file watching
# Or, when development is stopped:
bin/up                        # standalone production
bin/logs
bin/down
```

Both containers listen on port 3000, run as the unprivileged `node` user and
publish only `127.0.0.1:3035` for standalone access. Visit
<http://127.0.0.1:3035/>. From the repository's root Compose stack, visit
<http://howdy.localhost/javascript-node/>. NGINX strips the prefix; the server
also accepts the exact prefixed route for direct checks. Unknown routes return
404.

The lockfile records the empty external dependency tree. Production copies
only the server and package metadata; the development image additionally
includes the native test suite.

## Verification

Hosted verification exercises native tests in the development container,
standalone production and development HTTP/bindings, root routing, and the
repository benchmark. Benchmark results belong in `BENCHMARK.md` only after
a measured run.

---
Stan Carver II — Made in Texas 🤠
