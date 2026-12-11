import Foundation

// Compile the production response classifier, not a reimplementation.
// This harness has no network, credentials, or production persistence.
enum KG { static let host = "kohganepercentiii.com" }

@main
struct ShareResponseTests {
    static func main() {
        let endpoint = URL(string: "https://kohganepercentiii.com/seller/collect/share")!
        func result(_ body: String?, _ status: Int = 200, _ url: URL? = nil, error: Bool = false) -> CollectResult {
            ShareResponse.classify(data: body?.data(using: .utf8), status: status,
                                   url: url ?? endpoint, networkError: error)
        }
        var checks = 0
        func expect(_ condition: Bool, _ name: String) {
            guard condition else { fatalError("FAIL: \(name)") }
            checks += 1
        }
        func offline(_ r: CollectResult) -> Bool { if case .offline = r { return true }; return false }
        func auth(_ r: CollectResult) -> Bool { if case .auth = r { return true }; return false }

        expect(result(#"{"ok":true,"item_id":"abc"}"#).acknowledged, "saved item")
        expect(result(#"{"ok":true,"item_id":123}"#).acknowledged, "numeric legacy item ID")
        expect(result(#"{"ok":true,"item_id":"abc","dup":true}"#).acknowledged, "duplicate receipt")
        expect(result(#"{"ok":true,"pending":true,"job":"job-1"}"#).acknowledged, "persisted pending job")
        expect(result(#"{"ok":true,"item_id":"abc"}"#, 201).acknowledged, "created receipt")
        expect(ShareResponse.acceptanceMessage(Data(#"{"ok":true,"pending":true,"job":"j"}"#.utf8)) == "받았어요 ✓", "queued is not collected")
        expect(ShareResponse.acceptanceMessage(Data(#"{"ok":true,"item_id":"a","headline":"주소만 담았어요"}"#.utf8)) == "주소만 담았어요", "partial collection copy retained")
        expect(ShareResponse.acceptanceMessage(Data(#"{"ok":true,"item_id":"a"}"#.utf8)) == "담았어요 ✓", "saved fallback")

        let rejected = #"{"ok":false,"error":"다시 공유해 주세요","headline":"담지 못했어요"}"#
        if case .rejected(let body, _) = result(rejected) {
            expect(body == rejected.data(using: .utf8), "preserve server rejection copy")
        } else { fatalError("FAIL: application rejection must not be success") }

        for body: String? in [nil, "", "<html>login</html>", "{", "[]", "null", "{}",
                             #"{"ok":1,"item_id":"abc"}"#, #"{"ok":"true","item_id":"abc"}"#,
                             #"{"ok":true}"#, #"{"ok":true,"item_id":"  "}"#,
                             #"{"ok":true,"pending":true}"#, #"{"ok":true,"pending":true,"job":" "}"#,
                             #"{"ok":true,"pending":false,"job":"job-1"}"#,
                             #"{"ok":true,"item_id":true}"#] {
            expect(offline(result(body)), "unconfirmed body retained")
        }
        for status in [0, 204, 302, 408, 429, 500, 503] {
            expect(offline(result(nil, status)), "unconfirmed HTTP \(status) retained")
        }
        for status in [401, 403] { expect(auth(result(nil, status)), "authentication \(status)") }
        expect(auth(result("<html>login</html>", 200, URL(string: "https://kohganepercentiii.com/auth/login"))), "login redirect")
        expect(offline(result(#"{"ok":true,"item_id":"abc"}"#, error: true)), "network error wins")
        expect(offline(result(#"{"ok":true,"item_id":"abc"}"#, 200, URL(string: "https://example.com/"))), "foreign receipt")
        expect(offline(result(#"{"ok":true,"item_id":"abc"}"#, 200, URL(string: "http://kohganepercentiii.com/"))), "insecure receipt")
        for status in [400, 404, 413, 422] {
            let r = result(nil, status)
            if case .fail(let code) = r { expect(code == status, "HTTP failure identity") }
            else { fatalError("FAIL: HTTP failure") }
            expect(!r.acknowledged, "HTTP failure cannot remove local item")
        }
        // The app uses this predicate to retain every non-acknowledged entry.
        for r in [result(rejected), CollectResult.offline, .auth, .fail(400), .fail(413)] {
            expect(!r.acknowledged, "failed delivery retained in retry snapshot")
        }
        print("ShareResponse: \(checks) checks passed (production classifier; no network)")
    }
}
