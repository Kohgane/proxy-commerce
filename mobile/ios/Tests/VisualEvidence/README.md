# Native before/after evidence

The CI job builds exact base/head revisions into disposable simulator test hosts.
It executes the actual `ShellModel.takeClip`, response classifier, Keychain outbox,
`ShellScreen` toast, and `ShareViewController.send` UI. PNGs and source SHAs are
retained as workflow artifacts; assertions fail if the expected state is absent.

Four comparisons cover HTTP-200 rejection, pending acknowledgement in both app
and share extension, and a full offline outbox. The before test deliberately documents the old wrong behaviour;
the after test requires the correction and preservation of the oldest entry.

Isolation: `prepare.py` removes the app entry point, exposes the share send method
inside the test copy, sets a simulator-only Keychain group and replaces WebView
page loading with empty local HTML. URLSession is intercepted with fixed response
or network-failure fixtures. It never sends a collection request to production.
Layout, messages, receipt handling and persistence logic are not replaced.

These are real native rendered screens with controlled inputs, not physical-device
or live-server evidence. They do not establish OAuth, shared app/extension signing,
push delivery, actual process restart, marketplace submission or TestFlight upload.
No generated test host or fixture is shipped in the production app.
