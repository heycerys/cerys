# Cerys kernel

Nim kernel: bus, audit trail, policy, vault, RPC. Apps and plugins reach it only
over the Unix-socket JSON-RPC contract; nothing Python runs inside this process.

## Build and run

```bash
cd cerys-kernel
nimble build                       # bin/cerysd (Nim 2.2.14, --mm:orc, checks on)
./bin/cerysd --state-dir /tmp/cerys-app --socket /tmp/cerys-kernel/s.sock
./bin/cerysd --state-dir /tmp/cerys-app --socket /tmp/cerys-kernel/s.sock \
               --issuer human:owner:<hex-ed25519-public-key>
```

State (ADR-0004):

```
<state>/cerys-app.db        bus + policy + audit index + entity graph (0600)
<state>/audit/            audit trail segments                    (0600, dir 0700)
<state>/artifacts/        content-addressed blobs             (0600, dir 0700)
<socket>                  Unix socket                           (0600)
<socket>.json             daemon status: socket, pid, protocol  (0600)
```

`bus.poll` takes `wait_ms` (0–30000) and returns `{"messages", "cursor",
"timed_out"}`; a client resumes with `after = cursor`. The daemon writes the
status file after `listen()` and removes it on SIGTERM/SIGINT or `--one-shot`
(`--status PATH` overrides the location, ADR-0011).

## Scoped network execution (ADR-0013)

`task.run` stays network-closed and refuses `allow_network`. The only path that
opens egress is `task.run_net`:

```json
{
  "receipt_id": "<ulid>",
  "task": "<ulid>",
  "command": ["/bin/echo", "stub"],
  "env": {},
  "egress": ["crt.sh:443", "cloudflare-dns.com:443"],
  "rate": "10/min",
  "scope": {"kind": "domain", "value": "example.com", "include_subdomains": true},
  "capability": [<net.outbound token>, ...],
  "subject": "plugin:example",
  "timeout": 60,
  "limits": {},
  "cwd": "",
  "stdin_text": ""
}
```

`approval.request` with `action: "net.outbound"` takes the same `command`,
`env`, `egress`, `rate` and `scope`, computes the bound resource
(`net:sha256:<sha256(canonical JSON)>`) and returns the raw command, egress,
rate and scope in the owner-only `detail` the human reviews. The human signs the
receipt; `../scripts/cerys-app-capability.py mint --egress HOST:PORT ...` emits one
standing `net.outbound` token per declared endpoint. The kernel proves the
receipt and exactly one token per endpoint (no wildcard, duplicate, surplus or
uncovered endpoint) before spending either and calling the sandbox with
`allowNetwork = true`. A refusal spends neither the receipt nor a token use, and
the audit trail records only the receipt id, token ids, `scope_hash` and
`net_resource` hash — never the raw host, target or argv.

## Test

```bash
bash tests/run.sh            # build daemon + every t_*.nim
../scripts/check-kernel.sh   # profile + boundary + contracts + kernel suite
```

The kernel's `t_netrun` holds the refusal matrix of `task.run_net`; CI never touches
public egress.

## Modules

| File | Role |
|---|---|
| `src/cerys_kernel/bus.nim` | append-only envelopes, addressed + broadcast polling, replay, resumable cursors |
| `src/cerys_kernel/audit.nim` | hash-chained segments, index, `verify` |
| `src/cerys_kernel/policy.nim` | Ed25519 capability validation, uses/rate, issuance |
| `src/cerys_kernel/approvals.nim` | approval requests, one-shot human receipts, audited checks |
| `src/cerys_kernel/handoff.nim` | receipted sandbox execution; `runReceiptedNet` is the only egress path (ADR-0013) |
| `src/cerys_kernel/artifacts.nim` | content-addressed artifact store, re-hashed on read |
| `src/cerys_kernel/graph.nim` | kernel entity graph: upsert/merge, idempotent edges, traversal, audited, no delete |
| `src/cerys_kernel/sandbox.nim` | contained execution: rlimits, no-new-privs, netns, group kill, env, output cap |
| `src/cerys_kernel/vault.nim` | libsodium secretbox over an owner-only file |
| `src/cerys_kernel/rpc.nim` | NDJSON JSON-RPC 2.0 over AF_UNIX; single-threaded selector loop with deferred long-poll |
| `src/cerys_kernel/db.nim` | SQLite wrapper (WAL, single writer) |
| `src/cerys_kernel/linux.nim` | libc shim: `prctl`, `unshare`, rlimit constants (integers only) |
| `src/cerys_kernel/seccomp.nim` | seccomp entry point; BPF program lives in `seccomp_shim.c` |
| `src/cerys_kernel/seccomp_shim.c` | the baseline filter and its `sock_fprog` (audited FFI) |
| `src/cerys_kernel/sqlite3.nim` | C shim (opaque handles only) |
| `src/cerys_kernel/sodium.nim` | libsodium shim: sha256, Ed25519, secretbox |
| `src/cerys_kernel/ulid.nim` | monotonic ULIDs |
| `src/cerys_kernel/timefmt.nim` | RFC3339 parse/emit |
| `src/cerysd.nim` | daemon and RPC method table |
| `src/sandbox_run.nim` | JSON-in/JSON-out runner for the sandbox parity harness |

## The sandbox

The sandbox runs one command per child, network **denied by default**, with CPU,
address-space, file-size, process, open-file and core limits; `PR_SET_NO_NEW_PRIVS`;
a private session/process group killed on timeout; a sanitised environment;
1 MB caps per output stream; and a mandatory seccomp-BPF deny-list installed
after the network namespace and before `exec`. Setup failures exit `125`, an
unavailable network namespace `126`, a missing command `127`; a timeout is `-9`
with `timed_out`. There is no switch to run a command unfiltered.

When the ambient policy denies a bare `CLONE_NEWNET`, the sandbox retries through an
unprivileged user namespace (`unshare -Urn` sequence); if that fails it still
exits `126`. The filter keeps `unshare`/mount denied afterwards, and
`/proc/net/dev` (not `/sys/class/net`) is the netns-aware view tests assert.

`processes` is headroom, not an absolute cap: because `RLIMIT_NPROC` counts tasks
per real UID, the sandbox sets it to the UID's ambient task count plus the configured
value, clamped to the inherited hard limit (O6, ADR-0007).

```bash
echo '{"command":["/bin/echo","hi"],"allow_network":false}' | ./bin/sandbox-run
python3 ../scripts/sandbox-parity.py     # oracle vs port (ADR-0007)
```

The Python original (not in every copy of the app) remains the oracle
until parity is green; the harness stays in CI afterwards.

## Security notes

- `cast`, `ptr`, `unsafeAddr` and `-d:danger` are banned and CI-checked; the
  four audited FFI surfaces are `sqlite3.nim`, `sodium.nim`, `linux.nim` and
  `seccomp_shim.c` (ADR-0002). Only the first two declare opaque `pointer`
  handles; `linux.nim` is integers only, and `seccomp_shim.c` keeps the one
  filter pointer away from Nim entirely.
- The daemon is single-threaded: one writer, no shared `ref` graphs (D12).
- RPC is one request per connection (the client reconnects for the next call);
  a single selector loop multiplexes all connections. `bus.poll` may be parked
  for up to 30 s; the loop keeps serving other clients and re-runs the read when
  a publish lands, so a slow subscriber cannot stall the writer (ADR-0011).
- A status file is a hint, not authority: it is owner-only, but a crash can
  leave it stale, so check that the socket it names exists.
- Vault secrets never appear in the bus, audit log or RPC responses; only
  `secret:` handles do.
