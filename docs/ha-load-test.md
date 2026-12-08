# HA Load Test Results

Load and failover-under-load results for the HA stack
([docs/ha-setup.md](ha-setup.md)), compared with the single-node stack on the
same machine.

## Environment

| | |
|---|---|
| Date | 2026-12-07 |
| Commit | `main` at `60c0c07` |
| Host | One machine: Intel i9-9880H (16 threads), 30 GB RAM, Docker 29.10.1 |
| Keycloak | 26.6.3, plugin 1.1.1, admin UI 1.2.0 |
| Single-node stack | `docker-compose.yml` + `docker-compose.e2e.yml` |
| HA stack | `docker-compose.ha.yml`: 2 Keycloak nodes (Infinispan cluster, both members confirmed in the logs before testing), 2 engine replicas, nginx |

Both stacks ran on the same host, one after the other, with the same script
options. Because every container shares one machine, these results show that HA
works correctly under load and how the load splits. They do not show how
capacity grows when the nodes run on separate hosts.

## Scenarios

The two scenarios of `scripts/stress_test.py`, run with the same options on both stacks:

```bash
# login mode: real direct-grant logins through Keycloak
python3 scripts/stress_test.py --mode login --users 300 --duration 60 \
    --kc-url https://keycloak:8443

# decision mode: /auth_context + /decision straight to the engine
python3 scripts/stress_test.py --mode decision --users 2000 --duration 60 \
    --kc-url https://keycloak:8443
```

For the HA stack, add
`--engine-container amfa-ha-adaptive_auth_1-1 --db-container amfa-ha-postgres-1`.
The script samples the CPU and memory of one engine container only, so for HA
the engine CPU below is that of `adaptive_auth_1`; the requests per replica,
counted from the `upstream=` field of the nginx access log, show that
`adaptive_auth_2` carried the same load. nginx was sampled separately with
`docker stats`.

`--kc-url https://keycloak:8443` is needed because the certificate is issued for
`keycloak`, not `localhost`.

Both scenarios run at the script's per-user ceiling (users x 3 per minute:
15 logins/s for 300 users, 100 decisions/s for 2,000 users). They test
correctness and latency at that rate, not the maximum throughput.

## Results

### Login mode (300 users, 60 s)

| | Single node | HA |
|---|---|---|
| Throughput | 14.8 logins/s | 14.7 logins/s |
| Latency p50 / p95 / p99 | 240 / 312 / 354 ms | 147 / 351 / 431 ms |
| Unexpected responses | 0 | 0 |
| Engine storage check | all match | all match |
| Engine CPU avg | 51% (the only engine) | 39% (`adaptive_auth_1`) |
| Engine requests per replica | n/a | 1,259 / 1,259 |
| Keycloak requests per node | n/a | 1,262 / 1,280 |

### Decision mode (2,000 users, 60 s)

| | Single node | HA |
|---|---|---|
| Throughput | 99.1 decisions/s | 99.2 decisions/s |
| `/auth_context` p50 / p95 / p99 | 48 / 65 / 82 ms | 9 / 15 / 24 ms |
| `/decision` p50 / p95 / p99 | 68 / 96 / 115 ms | 32 / 56 / 74 ms |
| Unexpected responses | 0 | 0 |
| Engine CPU avg | 163% (the only engine) | 125% (`adaptive_auth_1`) |
| Engine requests per replica | n/a | 6,000 / 6,001 |

In decision mode the engine latency is lower on HA, most likely because each
replica carries half the load. In login mode the median is lower on HA but
p95 and p99 are somewhat higher; this was not investigated further. nginx used
about 2% CPU and 20 MiB of memory.

The client IP passes through nginx correctly: both engine replicas logged the
varied public addresses that the script sends in `X-Forwarded-For`, so the
IP-based risk signals see the same input as on the single-node stack.

## Failover under load

Login mode, 300 users. One node was stopped 22 s into the run and started again
30 s later.

### Engine replica (`adaptive_auth_1`, 90 s run)

| | |
|---|---|
| Logins | 1,500 at 14.9/s, 0 unexpected responses |
| Engine storage check | all match (1,369 LOGIN decisions, 131 LOGIN_ERROR) |
| Latency p50 / p95 / p99 / max | 164 / 313 / 2,083 / 2,278 ms |
| Requests retried on the other replica | 17 |

nginx detected the stopped replica through its 2 s `proxy_connect_timeout` and
retried those requests on `adaptive_auth_2`, which then carried all traffic.
That retry delay is the p99 of about 2 s. Within 20 s of the restart,
the traffic was split evenly again.

### Keycloak node (`keycloak-1`, 120 s run)

This test was run first with a 5 s `proxy_connect_timeout` on the Keycloak
upstream, then twice more after lowering it to 2 s, the value
`nginx-ha.conf` now uses.

| | 5 s connect timeout | 2 s, run 1 | 2 s, run 2 |
|---|---|---|---|
| Logins | 1,800 at 14.9/s | 1,800 at 14.9/s | 1,800 at 14.9/s |
| Unexpected responses | 0 | 0 | 0 |
| Latency p50 / p95 / p99 | 121 / 257 / 5,088 ms | 144 / 286 / 2,104 ms | 154 / 280 / 2,095 ms |
| Latency max | 5,185 ms | 2,151 ms | 2,197 ms |
| Requests retried on the other node | 21 | 22 | 21 |
| Service-account token errors | 5 | 0 | 0 |
| Logins not scored by the engine | **2 of 1,619** | 0 of 1,627 | 0 of 1,633 |

In every run, each login was answered and users stayed logged in. nginx
retried the requests caught by the stop on `keycloak-2`, which is the p99 of
about the connect timeout. Within 20 s of the restart, the traffic was split
across both nodes again.

**Finding with the 5 s timeout.** 11 to 14 s after `keycloak-1` stopped, the
plugin on `keycloak-2` timed out fetching its service-account token
(`Error obtaining service account token for client 'adaptive-auth-api': SocketTimeoutException: Read timed out`),
called the engine without a token (HTTP 401), and fell back to the realm's
fallback risk. The 2 logins succeeded, but their risk came from
`fallbackRisk` instead of the engine. The token request goes through nginx,
which can send it to the stopped node, and the plugin's read timeout expired
before nginx's 5 s connect timeout let it retry on the live node.

**Fix.** `proxy_connect_timeout` for the Keycloak upstream is now 2 s, the same
as the engine upstream. nginx then gives up on the stopped node and retries on
the live one before the plugin's token request times out. With this value, two
runs had no token errors and every login was scored by the engine, and the
worst-case delay for the requests caught by the stop dropped from about 5 s to
about 2 s.

## Summary

- At these rates, the HA stack gives the same throughput with no errors,
  stores every decision and event correctly, and splits the load evenly across
  both engine replicas and both Keycloak nodes.
- Losing an engine replica under load costs no logins and no engine decisions;
  the requests caught in flight are about 2 s slower.
- Losing a Keycloak node under load costs no logins and, with the 2 s connect
  timeout, no engine decisions; the requests caught in flight are about 2 s
  slower. With the earlier 5 s timeout, 2 of 1,619 logins fell back to
  `fallbackRisk` because the surviving node could not get its service-account
  token in time.

## Not covered

- Maximum throughput: both stacks ran at the script's per-user ceiling.
- Multi-host deployment: all containers ran on one machine.
- Postgres, Redis and nginx failover: they are single instances in this stack
  (see [What this setup does NOT cover](ha-setup.md#what-this-setup-does-not-cover)).
