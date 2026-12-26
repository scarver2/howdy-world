<!-- DEVELOPMENT.md -->

# Development setup

## Docker

Install Docker with the Compose v2 plugin and start the local daemon. From the repository root:

```bash
bin/doctor
bin/up
bin/test
```

Open http://howdy.localhost/ to browse the dashboard. Each endpoint is available at
`http://howdy.localhost/<endpoint>/`. Use `bin/status` and `bin/logs` to inspect the
stack. Stop it with `bin/down`. The root stack publishes the proxy on loopback.

For a smaller stack, pass service names to Compose directly, including
`infrastructure_proxy_nginx` and `dashboard` if you need the dashboard:

```bash
docker compose up -d --build infrastructure_proxy_nginx dashboard ruby-webrick
docker compose down
```

## Local development

Each endpoint has its own README and dependency manifests. Install the runtime
and dependencies described there, then use its `bin/setup`, `bin/run`, and
`bin/test` scripts where provided. A locally running endpoint is available on
the port documented in its README. Endpoint-local Compose files can also run
individual endpoints independently.

## Workflow

Create a feature branch, make a focused change and run `bin/ci` from the root.
This runs repository contracts and does not start the entire stack. Run the
affected endpoint's lint and tests and use `bin/test` against a running stack
for HTTP smoke checks. Open a pull request with the issue link and verification
results. See [CONTRIBUTING.md](./CONTRIBUTING.md) and [POLICY.md](./POLICY.md)
for contribution and endpoint conventions.
