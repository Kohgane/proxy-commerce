# Health checks and worker roles

`/health` reports `process.tick_expected` separately from the observed tick time.
A deployed web-only service (`WORKERS_ENABLED` unset or false) does not become
unhealthy solely because it has never received a cron tick. Its real tick time
remains null; no synthetic heartbeat is written.

A worker-enabled service still returns HTTP 503 after the configured
`HEALTH_TICK_STALE_MIN` (default 20 minutes) without a completed tick. Invalid
worker settings or a failed role lookup keep this monitoring enabled.

For a web-only service that is intentionally the external cron receiver, set
`HEALTH_TICK_REQUIRED=1` to monitor from startup. Once any process has received
a tick, subsequent tick gaps are monitored regardless of its worker flag or
`HEALTH_TICK_REQUIRED=0`. The existing `HEALTH_TICK_STALE_MIN=0` explicit override
is unchanged.

This change does not start workers, move cron schedules, change leases, or prove
that marketplace actions completed. Deployment verification must check the
primary worker's real post-boot tick as well as the web-only service's readiness.
