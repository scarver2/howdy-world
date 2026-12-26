<!-- _infrastructure/development-port-audit.md -->

# Development port audit

Root Compose publishes the proxy on `127.0.0.1:80`. Endpoint services
in the root stack use `expose` for communication with the proxy. Endpoint
standalone and development Compose files bind published ports to
`127.0.0.1` so a local run is not reachable from the LAN.

Run the tracked-file check from the repository root:

```bash
bin/ci
bash bin/tests/loopback_ports.sh
```

The loopback contract checks tracked Compose files and rejects unrecognized
port forms. `compose.atlantis.yml` is the documented exception for the
shared Atlantis proxy. It publishes on the remote host using
`HOWDY_ATLANTIS_HTTP_PORT` (default 8088). Use the Atlantis wrapper only under
the shared stack's existing operator custody. Local endpoint Compose files
have no LAN opt-in by default. Any new LAN binding requires an explicit
configuration change and review.

This audit covers development Compose configuration. It makes no changes to
production networking or claims about running containers.
