<!-- javascript-node/BENCHMARK.md -->
# Native Node.js benchmark receipt

Durable copy of the measured `benchmark.txt` from [run 52052495766](https://github.com/scarver2/howdy-world/actions/runs/52052495766),
artifact 17952832975. The original downloaded ZIP SHA-256 matches GitHub's recorded digest:
`970a87a4158a57c2365e34d43a0a80d63bf913066b99624e8a442e5377fc6b62`.
Only trailing table padding is stripped from the receipt; the values and provenance are unchanged.
This was an isolated GitHub-hosted run, not Atlantis deployment or qualification.

```text
PR head: b72c2b7b73798e96253b316f38dedbf755d5094d
Tested commit: b33431b328909a89fde967a55736fc83fa072c68
Runner architecture: x86_64
Image ID: dc526fa37cd8a074661fb7d96dc01b149a8dcebd2316aa0469135381dfd3529d
Node.js: v24.24.0
hey: v0.1.5 (go version go1.26.12 linux/amd64)
Howdy World CLI
Version: no-git
Root:    /home/runner/work/_temp/howdy-node-bench
Command: benchmark

🏇 Benchmark
-----------------------------------------------
Concurrency : 20
Duration    : 5s
Host        : http://127.0.0.1
Requests    : 0

Endpoint                  Req/sec      Avg(ms)      P95(ms)      Errors
--------                  --------     -------      -------      ------
javascript-node           3218.1537    6.2          35.4         0

✅ Benchmark complete.

```
