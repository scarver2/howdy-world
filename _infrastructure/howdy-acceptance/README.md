# Howdy World concurrent development acceptance (offline)

WO-HW-065-R1 rebuild of [#65](https://github.com/scarver2/howdy-world/pull/65)'s
offline restricted-broker adaptation. The first harness (#65 at `ab5edfee`)
drove Docker directly over an SSH context; that lifecycle is superseded and not
restored here. Everything below runs offline: no Docker daemon, SSH, Atlantis or
network is used, and this directory has no live transport.

## Run it

From the repository root, with Git and Python 3.9+:

```sh
python3 -B _infrastructure/howdy-acceptance/worktrees.py
python3 -B -m unittest discover -s _infrastructure/howdy-acceptance -p test_offline.py -v
```

`worktrees.py` is unchanged from `ab5edfee`: two workers overlap on separate
worktrees of a synthetic repository, and their staged, unstaged and untracked
work stays separate. The unit tests need no Docker; one test also checks the
Compose-normalized configs when `docker compose` is installed, with Docker
pointed at a socket that does not exist.

## What is here

| File | Purpose |
| --- | --- |
| `source.py` | Reads fixture files from an approved commit. Each commit, tree and blob read is hashed and compared with its ID; replacement objects are disabled and inert; inherited `GIT_*`, config and hooks are dropped; only regular files are exported. |
| `broker_client.py` | The lifecycle as broker v1 requests for the fixed slots `w1` and `w2`: empty starting inventory, stage each slot from its own worker commit, up, self and cross-slot probes, stop/start, down/re-up, down, purge, empty final inventory. |
| `isolation.py` | Per-worker Compose projects for the initial scope: Clojure, the dashboard and the NGINX proxy. |
| `fixture/` | The fixture app the broker stages, and one marker per slot. |
| `test_offline.py` | Regression tests for all of the above, against an in-memory broker. |

## Broker client rules

- **Source.** Each slot's `app.py` and marker come from that slot's approved
  commit through `source.py`, and the broker's `files_sha256` and `revision` must
  match what was sent. The two slots need different commits.
- **Reservation.** A run first creates `<state-dir>/reservation` with an exclusive
  create, in a directory owned by the user with mode 0700. A second run is refused
  while it exists. The run ID is generated here; no caller-chosen run ID or
  self-asserted approval URL is accepted. The reservation is released only when
  the run finishes cleanly.
- **Journal.** Each request is written to `<state-dir>/<run-id>.jsonl`, and
  fsynced, before it is sent, and its outcome after. File contents and probe
  output are never written; their SHA-256 is.
- **Stop.** The first refusal, unavailable answer, envelope or result mismatch,
  failed expectation or unknown transport outcome stops the run. Nothing more is
  sent: no retry, no cleanup and no recovery request.
- **Recovery.** `recover` is run by an operator. It reads the journal and can make
  one read-only `inventory` request. Each registered resource is *owned* (its ID
  came back to this run), *attributed* (unseen, but the only one of its kind in a
  slot where exactly one of this run's requests went unanswered, after an empty
  starting inventory) or *ambiguous*. Any ambiguous resource means no cleanup is
  proposed. Proposed cleanup requests are never sent: they need separate recovery
  authorization.

The CLI's `run` always refuses with `no_transport`. A reviewed, pinned transport
and an owner-opened G3 window are prerequisites for any live use.

## Clojure, dashboard and NGINX

The root `compose.yml` pins `container_name` for `clojure`, `dashboard` and
`infrastructure_proxy_nginx` and publishes the proxy on `127.0.0.1:80`, and
`clojure/compose.yml` publishes `127.0.0.1:3000`. Renaming the project changes
none of those, so two workers collide on one daemon. `isolation.py` writes a
standalone `howdy-<slot>` project per worker instead: no `container_name`, only
the proxy publishes a port (on 127.0.0.1, with a dynamic host port), images
build from that worker's worktree, and no volume, bind, host namespace or
privilege is used. NGINX resolves upstreams at request time, so `clojure` and
`dashboard` are that worker's own containers on its own network. Clojure and the
dashboard run as non-root (`bin/contracts/non_root.sh`); NGINX is exempt there.

This is an identity plan checked offline, not a lifecycle. Broker v1 runs only
its fixed Python fixture, so running these services through the broker needs a
separately reviewed Compose path.

## Not claimed

- Stronger object binding than Git's own IDs. Objects are checked against their
  SHA-1 IDs with plain SHA-1, without Git's collision detection, so the check is
  only as strong as the approved commit ID.
- Any live result. Historical results from the lost `e84ede27` candidate give no
  acceptance credit.
- Isolation between workers on SGC: all of Cora's workers share one account and
  key, so the broker separates slots, not workers.
- Atlantis or Bunkhouse qualification. G3, broker, live, retirement and merge
  holds are unchanged.
