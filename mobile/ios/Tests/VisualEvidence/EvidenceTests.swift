import XCTest
import UIKit
import SwiftUI
import Security

// A closed transport boundary for native UI tests. Every URLSession request is
// intercepted; an unexpected URL fails instead of reaching a real service.
final class EvidenceTransport: URLProtocol {
    static var body = Data()
    static var offline = false
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        guard request.url?.host == KG.host,
              request.url?.path == "/seller/collect/share" else {
            client?.urlProtocol(self, didFailWithError: URLError(.unsupportedURL)); return
        }
        if Self.offline {
            client?.urlProtocol(self, didFailWithError: URLError(.notConnectedToInternet)); return
        }
        let response = HTTPURLResponse(url: request.url!, statusCode: 200,
                                       httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Self.body)
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

@MainActor
final class EvidenceTests: XCTestCase {
    private var window: UIWindow!

    override func setUp() {
        super.setUp()
        XCTAssertTrue(URLProtocol.registerClass(EvidenceTransport.self))
        EvidenceTransport.offline = false
        // Only this disposable simulator host's explicitly isolated group.
        XCTAssertEqual(KG.group, "org.kohgane.gogabridj.visual-host.shared")
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                kSecAttrAccessGroup as String: KG.group,
                                kSecUseDataProtectionKeychain as String: true]
        let status = SecItemDelete(q as CFDictionary)
        XCTAssertTrue(status == errSecSuccess || status == errSecItemNotFound)
        UserDefaults.standard.set(true, forKey: "guide_taobao_v1")
        window = UIWindow(frame: UIScreen.main.bounds)
    }

    override func tearDown() {
        window.isHidden = true
        window = nil
        URLProtocol.unregisterClass(EvidenceTransport.self)
        super.tearDown()
    }

    private func settle(_ check: @escaping () -> Bool) {
        let exp = expectation(description: "production UI reached expected result")
        func poll(_ remaining: Int) {
            if check() { exp.fulfill(); return }
            guard remaining > 0 else { return }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) { poll(remaining - 1) }
        }
        poll(80)
        wait(for: [exp], timeout: 5)
        RunLoop.main.run(until: Date().addingTimeInterval(0.5))
    }

    private func capture(_ name: String) throws {
        window.layoutIfNeeded()
        let image = UIGraphicsImageRenderer(bounds: window.bounds).image { _ in
            window.drawHierarchy(in: window.bounds, afterScreenUpdates: true)
        }
        let folder = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("native-evidence")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        try XCTUnwrap(image.pngData()).write(to: folder.appendingPathComponent("\(name)-\(EvidenceBuild.phase).png"))
        let attachment = XCTAttachment(image: image)
        attachment.name = "\(name)-\(EvidenceBuild.phase)"
        attachment.lifetime = .keepAlways
        add(attachment)
        print("NATIVE_EVIDENCE", name, EvidenceBuild.phase, EvidenceBuild.revision)
    }

    private func labels(_ view: UIView) -> [String] {
        (view as? UILabel).map { [$0.text ?? ""] } ?? view.subviews.flatMap(labels)
    }

    private func app(_ response: String) -> ShellModel {
        EvidenceTransport.body = Data(response.utf8)
        let model = ShellModel(); model.showGuide = false
        window.rootViewController = UIHostingController(rootView: ShellScreen(m: model))
        window.makeKeyAndVisible()
        UIPasteboard.general.string = "https://example.com/native-evidence"
        model.takeClip()
        return model
    }

    func testRejectedResponse() throws {
        let model = app(#"{"ok":false,"error":"상품을 담지 못했어요. 다시 시도해 주세요."}"#)
        #if EVIDENCE_AFTER
        let expected = "상품을 담지 못했어요. 다시 시도해 주세요."
        #else
        let expected = "담았어요 ✓"
        #endif
        settle { model.toast == expected }
        XCTAssertEqual(model.toast, expected)
        try capture("app-rejected")
    }

    func testPendingReceipt() throws {
        let model = app(#"{"ok":true,"pending":true,"job":"isolated-ui-fixture"}"#)
        #if EVIDENCE_AFTER
        let expected = "받았어요 ✓"
        #else
        let expected = "담았어요 ✓"
        #endif
        settle { model.toast == expected }
        XCTAssertEqual(model.toast, expected)
        try capture("app-pending")
    }

    func testFullOfflineOutbox() throws {
        for n in 0..<50 {
            Outbox.add(ShareItem(text: "isolated fixture \(n)", url: "https://example.com/\(n)", title: "", ts: Double(n)))
        }
        EvidenceTransport.offline = true
        let share = ShareViewController()
        window.rootViewController = share
        window.makeKeyAndVisible()
        share.loadViewIfNeeded()
        share.send(text: "isolated overflow", url: "https://example.com/overflow", title: "", page: [:])
        #if EVIDENCE_AFTER
        let expected = "담지 못했어요"
        #else
        let expected = "담아 뒀어요"
        #endif
        settle { self.labels(share.view).contains(expected) }
        XCTAssertTrue(labels(share.view).contains(expected))
        #if EVIDENCE_AFTER
        let entries = try XCTUnwrap(Outbox.all())
        XCTAssertEqual(entries.count, 50)
        XCTAssertEqual(entries.first?.item.text, "isolated fixture 0")
        #else
        XCTAssertEqual(Outbox.all().count, 50)
        XCTAssertNotEqual(Outbox.all().first?.text, "isolated fixture 0")
        #endif
        try capture("share-outbox-full")
    }

    func testSharePendingReceipt() throws {
        EvidenceTransport.body = Data(#"{"ok":true,"pending":true,"job":"isolated-share-fixture"}"#.utf8)
        let share = ShareViewController()
        window.rootViewController = share
        window.makeKeyAndVisible()
        share.loadViewIfNeeded()
        share.send(text: "isolated pending", url: "https://example.com/pending", title: "", page: [:])
        #if EVIDENCE_AFTER
        let expected = "받았어요 ✓"
        #else
        let expected = "담았어요 ✓"
        #endif
        settle { self.labels(share.view).contains(expected) }
        XCTAssertTrue(labels(share.view).contains(expected))
        try capture("share-pending")
    }
}
