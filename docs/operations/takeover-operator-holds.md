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

This provides bounded snapshot protection. It does not automatically refresh the
vault file, lock Oracle's external schedulers, import Naver holds, detect newly
protected domains, or replace trademark/compliance review. Refresh and distribute
the snapshot before a run; re-fetch immediately when an operator changes holds.
A hold discovered after journal preparation leaves an uncertain attempt that
must be reconciled, even if no marketplace write occurred.
