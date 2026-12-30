<!-- _infrastructure/howdy-acceptance/README.md -->
# Howdy World concurrent development acceptance (offline)

WO-HW-065-R1 rebuild of [#65](https://github.com/scarver2/howdy-world/pull/65)'s
offline restricted-broker adaptation. The first harness (#65 at `ab5edfee`)
drove Docker directly over an SSH context; that lifecycle is superseded and not
restored here. The tests run offline: no Docker daemon, SSH connection, Atlantis or
network is used. The one connection (`connection.py`) refuses until an operator
installs a pinned route and a one-time owner approval, and nothing in this
repository says where the broker is.

## Run it

From the repository root, with Git and Python 3.9+:

```sh
python3 -B _infrastructure/howdy-acceptance/worktrees.py
python3 -B -m unittest discover -s _infrastructure/howdy-acceptance -p 'test_*.py' -v
```

`worktrees.py` is unchanged from `ab5edfee`: two workers overlap on separate
worktrees of a synthetic repository, and their staged, unstaged and untracked
work stays separate. The unit tests need no Docker; one test also checks the
Compose-normalized configs when `docker compose` is installed, with Docker
pointed at a socket that does not exist.

## What is here

| File | Purpose |
| --- | --- |
| `source.py` | Reads fixture files from an approved commit. Each commit, tree and blob read is hashed and compared with its ID; replacement objects and lazy fetching are disabled, so a partial clone's missing object is an error, never fetched; inherited `GIT_*`, config and hooks are dropped; only regular files are exported. |
| `broker_client.py` | The lifecycle as broker v1 requests for the fixed slots `w1` and `w2`: empty starting inventory, stage each slot from its own worker commit, up, self and cross-slot probes, stop/start, down/re-up, down, purge, empty final inventory. |
| `connection.py` | The pinned SSH route and the one-time owner approval, both read from operator-owned files. |
| `isolation.py` | Per-worker Compose projects for the initial scope: Clojure, the dashboard and the NGINX proxy. |
| `fixture/` | The fixture app the broker stages, and one marker per slot. |
| `test_offline.py` | Regression tests for the client, source and isolation, against an in-memory broker. |
| `test_connection.py` | Regression tests for the route and approval. The real connection code runs; only SSH itself is replaced. |

## Broker client rules

- **Source.** Each slot's `app.py` and marker come from that slot's approved
  commit through `source.py`, and the broker's `files_sha256` and `revision` must
  match what was sent. The two slots need different commits.
- **Approval.** `run` needs `/etc/howdy-acceptance/route.json` and
  `/etc/howdy-acceptance/approval.json`. Both, and every folder above them, must
  belong to root and be writable by no one else. No option or environment
  variable changes either path. The approval names the route by its SHA-256,
  binds each slot to one commit, app hash and marker hash, and has a start and an
  end. All of that is checked before anything is reserved or sent. Both files are
  read again, and the time checked, before every request is journaled and once
  more right before SSH starts: if either changed or is gone, or the approval has
  ended, the run stops, so removing the approval stops a run. A refusal at the
  second check is journaled as an unknown outcome and keeps the reservation, since
  the request was already recorded as sent. Removing the approval cannot recall a
  request SSH has already started; the broker's own admission check covers that.
  The first run that reserves with an approval uses it up, whatever happens next;
  that is kept under the scope's `used-approvals/`. Every request carries `grant` (approval
  digest, route digest, run ID) so the broker can hold the approval to one run too.
- **Route.** `route.json` is `{"v": 1, "host", "port", "user", "host_key",
  "identity_file"}`. SSH runs with no config file, agent, proxy, forwarding or
  shared connection, and accepts only the pinned `ssh-ed25519` host key. That key is
  written to a new private file under `/tmp`, whatever `TMPDIR`, `TEMP` or `TMP`
  say, and removed after the request. A path that SSH would split, expand or
  unquote is refused (`bad_pin_path`). The answer
  must be exactly one JSON object on one line; anything else is an unknown outcome.
  The broker cannot see which host key was accepted, so that check is only here.
- **Reservation.** Broker v1 has two fixed slots, so one reservation scope per
  local user covers them: `~/.local/state/howdy-acceptance/atlantis-broker-v1/`
  (from the account's passwd entry, not `$HOME`; no CLI option changes it). The
  directory must be owned by the user with mode 0700. A run takes the scope's
  `lock` (`flock`, non-blocking) and holds it while it sends, then creates the
  scope's `reservation` with an exclusive create before its first request. The
  reservation records the run ID and the run's state directory. A run with any
  state directory is refused while another run is active (`busy`) or while a
  reservation exists (`reserved`). The run ID is generated here; no caller-chosen
  run ID or self-asserted approval is accepted. The reservation is released
  only when the run finishes cleanly. This serializes runs on this account only:
  exclusivity across accounts or hosts is the broker's and the G3 window's.
- **Journal.** Each request is written to `<state-dir>/<run-id>.jsonl`, and
  fsynced, before it is sent, and its outcome after. File contents and probe
  output are never written; their SHA-256 is. That includes stop details: a
  wrong or missing marker answer names the expected body only by its hash.
- **Stop.** The first refusal, unavailable answer, envelope or result mismatch,
  failed expectation or unknown transport outcome stops the run. Nothing more is
  sent: no retry, no cleanup and no recovery request.
- **Serving check.** A self HTTP probe is polled again only while it fails with
  exit 1 and one of the probe's startup not-ready names (`URLError`,
  `ConnectionRefusedError`, `ConnectionResetError`, `RemoteDisconnected`,
  `TimeoutError`), at most 8 times. A successful answer that is not exactly
  `200 howdy <slot> <marker> boots=<n>` stops the run at once (`wrong_identity`),
  so a peer's or another revision's marker is never polled past. Any other
  failure stops it at once too.
- **Recovery.** `recover` is run by an operator. It takes the same scope lock and
  holds it while it reads, so it is refused while a run (or another recovery) is
  active, and no run can start while it reads. It recovers only the run that holds
  the reservation, and only from the state directory that run recorded. Before it
  opens the journal for append or sends anything, it validates the whole journal
  (`validate_journal`): every line is an object for that run with exactly the
  fields its event has; one `start` line comes first; requests are numbered 1, 2,
  3 … (plain integers) with one `sent` and then at most one outcome each, with the
  same request number, request ID, verb and slot (strings from the fixed sets), one
  at a time; ok results have the shape the client checks for each verb (a
  stage result names the revision and file digests that were sent); nothing of the run follows a
  non-ok outcome or `stopped`; and after a `recover` line only inventory requests
  appear. Only the run's final send may lack an outcome; a recovery's unanswered
  inventory, even as the last line, is refused. Any other journal stops
  recovery with nothing sent or appended. A reservation file that exists but
  can't be read still refuses every run, and recovery reports it as unreadable
  rather than absent. Likewise, a journal that exists but can't be read is
  reported as unreadable, and a missing journal as missing; neither is taken to
  mean no request was sent. A run that recorded `complete` after an empty final
  inventory but whose reservation was not released is reported as such, with
  nothing appended or sent; releasing it is the owner's step. A `complete` line
  that does not follow an empty inventory is reported for the owner to inspect. Without a transport (as the CLI runs it), a valid journal
  gives a journal-only report: no `recover` line and no inventory request. With
  a transport supplied from code, it writes a `recover` line and
  makes one read-only `inventory` request (only under the approval that run used, while it
  still holds), whose rows must
  have one of the four kinds, a fixed slot and string fields. Each registered
  resource is:
  - *owned*: this run got its ID back in an ok answer, for the same slot and kind.
  - *attributed*: unseen, but the only one of its kind in a slot where exactly one
    of this run's requests that could create that kind has an unknown outcome
    (transport failure, malformed answer, or no recorded outcome), after an empty
    starting inventory, with no refused or unavailable request in the run.
  - *ambiguous*: anything else, including an ID the run saw for another slot or
    kind, a malformed row, and any unseen resource after a refused or
    unavailable request. A resource that is *owned* stays owned after a later
    refusal, because its ID, slot and kind came back in an ok answer.

  Any ambiguous resource means no cleanup is proposed. Proposed cleanup requests
  are never sent: they need separate recovery authorization.

The CLI's `run` refuses with `no_transport` while the operator's files are absent.
The CLI's `recover` reads the journal only. An owner-opened G3 window is still a
prerequisite for any live use: installing the files does not open one.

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
