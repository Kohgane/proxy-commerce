"""Build a disposable native UI evidence project from an exact Git revision.

Only the entry point, test access, isolated Keychain group and WebView transport
are adapted. Production receipt classification, queue, copy and layout run as-is.
The URLSession transport is intercepted by EvidenceTests; no account/network is used.
"""
import argparse
import json
from pathlib import Path
import subprocess


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--revision", required=True)
    p.add_argument("--phase", choices=("before", "after"), required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    root = Path(__file__).resolve().parents[4]
    revision = subprocess.check_output(
        ["git", "rev-parse", "--verify", args.revision + "^{commit}"], cwd=root, text=True
    ).strip()
    paths = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", revision, "mobile/ios"], cwd=root, text=True
    ).splitlines()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    group = "org.kohgane.gogabridj.visual-host.shared"
    # Server-only commits can move the base without changing the reviewed
    # pre-fix iOS tree (0eaf06da:mobile/ios). Never relax the head checks.
    ios_tree = subprocess.check_output(
        ["git", "rev-parse", "--verify", revision + ":mobile/ios"], cwd=root, text=True
    ).strip()
    legacy = args.phase == "before" and ios_tree == "1b03ebba4c4492b137cc4272857b8bf928807187"
    for path in paths:
        if not path.endswith(".swift") or not any(
            path.startswith("mobile/ios/" + part + "/") for part in ("Shared", "App", "Share")
        ):
            continue
        source = subprocess.check_output(["git", "show", revision + ":" + path], cwd=root, text=True)
        if path.endswith("Shared/Shared.swift"):
            old = 'return p + "org.kohgane.gogabridj.shared"'
            assert source.count(old) == 1
            source = source.replace(old, 'return "' + group + '"')
        if path.endswith("App/GogabridjApp.swift"):
            assert source.count("@main") == 1
            source = source.replace("@main", "")
            old = "web?.load(URLRequest(url: u))"
            assert source.count(old) == 1
            source = source.replace(old, 'web?.loadHTMLString("<html><body></body></html>", baseURL: nil)')
        if path.endswith("Share/ShareViewController.swift"):
            assert source.count("private func send(") == 1
            source = source.replace("private func send(", "func send(")
        target = out / "Production" / Path(path).relative_to("mobile/ios")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)
    here = Path(__file__).resolve().parent
    (out / "EvidenceTests.swift").write_text((here / "EvidenceTests.swift").read_text())
    (out / "TestHost.swift").write_text((here.parent / "Host/TestHost.swift").read_text())
    (out / "EvidenceBuild.swift").write_text(
        'enum EvidenceBuild { static let phase = ' + json.dumps(args.phase)
        + '; static let revision = ' + json.dumps(revision) + ' }\n'
    )
    project = {
        "name": "NativeEvidence",
        # Xcode 16.4's iOS 18.5 simulator omits the older WebKit Swift overlay.
        # Apple's documented workaround applies only to this disposable harness;
        # the production project's iOS 17 target is still compiled separately.
        # https://bugs.webkit.org/show_bug.cgi?id=293831
        "options": {"deploymentTarget": {"iOS": "18.4"}},
        "settings": {"base": {"SWIFT_VERSION": "5.0", "TARGETED_DEVICE_FAMILY": "1"}},
        "targets": {
            "VisualHost": {
                "type": "application", "platform": "iOS", "sources": ["TestHost.swift"],
                "entitlements": {"path": "VisualHost.entitlements", "properties": {
                    "application-identifier": "org.kohgane.gogabridj.visual-host",
                    "keychain-access-groups": [group]}},
                "settings": {"base": {"PRODUCT_BUNDLE_IDENTIFIER": "org.kohgane.gogabridj.visual-host",
                    "GENERATE_INFOPLIST_FILE": "YES", "INFOPLIST_KEY_UILaunchScreen_Generation": "YES"}},
            },
            "VisualTests": {
                "type": "bundle.unit-test", "platform": "iOS",
                "sources": ["Production", "EvidenceTests.swift", "EvidenceBuild.swift"],
                "dependencies": [{"target": "VisualHost"}],
                "scheme": {"testTargets": ["VisualTests"]},
                "settings": {"base": {"PRODUCT_BUNDLE_IDENTIFIER": "org.kohgane.gogabridj.visual-tests",
                    "GENERATE_INFOPLIST_FILE": "YES", "TEST_HOST": "$(BUILT_PRODUCTS_DIR)/VisualHost.app/VisualHost",
                    "BUNDLE_LOADER": "$(TEST_HOST)", "SWIFT_ACTIVE_COMPILATION_CONDITIONS":
                    "EVIDENCE_BEFORE" if legacy else "EVIDENCE_AFTER"}},
            },
        },
    }
    (out / "project.yml").write_text(json.dumps(project, indent=2))
    (out / "source.json").write_text(json.dumps({"revision": revision, "phase": args.phase,
        "scope": "native UI with injected transport; not live login, physical device or marketplace E2E"}, indent=2))


if __name__ == "__main__":
    main()
