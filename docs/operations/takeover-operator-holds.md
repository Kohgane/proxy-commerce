# Operator price holds in Coupang takeover

Coupang takeover preparation and every write (including rollback and sale-state
changes) require a complete operator hold snapshot. The guard uses the account
and **seller product ID**, not the vendor item ID. All IDs still present in
`Kohgane/kohgane-vault:radar/price_hold.json` remain held, including entries with
historical `until` fields. Expiry is not permission to override an owner price.

Retrieve that file from the authenticated vault at its current revision. Use
`price-hold-snapshot --source <export> --observed-at <retrieval UTC epoch>
--output <new path>` to compact it. The command preserves the exact Git blob SHA
and rejects malformed entries; compare the SHA with the retrieval receipt.
Copying an old export is not a new observation. Do not commit the private export
or snapshot to the application repository.

Supply `--price-holds <snapshot>` to `apply` or `rollback`, or configure
`PERCENTY_PRICE_HOLD_PATH` to its runtime path. Missing, malformed, altered,
future-dated, or more than 24-hour-old snapshots block preparation and writes.
Snapshots are read again after the pre-send marketplace read. Direct calls to
`CoupangTakeover.change` have the same guard. Inventory and reconciliation remain
readable when policy evidence is unavailable.

Render may instead store the compact JSON as gzip-compressed base64 in
`PERCENTY_PRICE_HOLD_B64`. Save without deploying, then apply it in the next code
deploy; existing variables must be preserved. A supplied file path takes
precedence and never silently falls back on a failed read. Decompression is
bounded to 1 MiB. The same 24-hour freshness check applies, and snapshots carry
no credentials or prices. Updating an environment snapshot requires a deploy;
use a fresh explicit file for immediate operator changes.

Automatic delivery is available with `PERCENTY_PRICE_HOLD_STORE=postgres` on both
services. Install `scripts/gogabridj_holds_publish.py` and the workflow template
`docs/operations/gogabridj-holds.yml` at `.github/workflows/gogabridj-holds.yml` in
the private vault. It reads the exact triggering Git blob, exports only account
IDs, and sends the same snapshot to both fixed service URLs. Pushes changing the
source refresh immediately; the schedule is every six hours, with manual dispatch
for operational verification. No PAT, CRON_SECRET, or long-lived credential is
copied to the vault. GitHub OIDC is restricted by immutable repository/owner IDs,
repository name, main ref, exact workflow, event, audience, issuer, subject,
signature, and a five-minute token/delivery age. PR and fork jobs are rejected.

The single `app_state` row `percenty:operator-holds:v1` is committed before the
receipt is returned. A transaction lock and workflow run/attempt ordering prevent
an older delivery from replacing newer policy; exact duplicate delivery is a
no-op. Both responses must match the exported digest and account counts. Request
bodies and tokens are omitted/masked in server logs. Delivery never changes a
marketplace, customer record, or job queue.

In PG mode, the shared row is authoritative even if a caller supplies an older
file. Missing, corrupt, stale, or unavailable storage blocks writes; environment
snapshots never silently replace failed live reads. Enabling PG mode before the
first successful delivery therefore blocks takeover writes until the first
receipt. Scheduled failures do not extend the last observation time. The 24-hour
expiration remains enforced. A failed schedule is visible as a failed GitHub run.
Rollback: disable the delivery workflow and deliberately restore the previous
store mode with a freshly verified file/environment snapshot; do not disable
guards or renew a timestamp on an old export.

This does not lock Oracle's external schedulers, import Naver holds, detect newly
protected domains, or replace trademark/compliance review.
A hold discovered after journal preparation leaves an uncertain attempt that
must be reconciled, even if no marketplace write occurred.

Authentication reference: https://docs.github.com/en/actions/reference/security/oidc
