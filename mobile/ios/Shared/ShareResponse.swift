import Foundation

enum CollectResult {
    case ok(Data?, URL?)
    case rejected(Data?, URL?)
    case offline
    case auth
    case fail(Int)

    // Only a durable server acknowledgement permits removing a local item.
    var acknowledged: Bool {
        if case .ok = self { return true }
        return false
    }
}

enum ShareResponse {
    static func acceptanceMessage(_ data: Data?) -> String {
        let json = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
        if let headline = json?["headline"] as? String,
           !headline.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return headline }
        return (json?["pending"] as? Bool) == true ? "받았어요 ✓" : "담았어요 ✓"
    }

    private struct Receipt: Decodable {
        let ok: Bool
        let pending: Bool?
        let job: String?
        let item_id: Identifier?
    }

    private struct Identifier: Decodable {
        let value: String
        init(from decoder: Decoder) throws {
            let container = try decoder.singleValueContainer()
            if let string = try? container.decode(String.self) { value = string }
            else { value = String(try container.decode(Int.self)) }
        }
    }

    static func classify(data: Data?, status: Int, url: URL?, networkError: Bool) -> CollectResult {
        if networkError || status == 0 { return .offline }
        if status == 401 || status == 403 || (url?.path.contains("/login") ?? false) { return .auth }
        if status >= 500 || status == 408 || status == 429 { return .offline }
        if status >= 400 { return .fail(status) }
        guard (200..<300).contains(status), url?.scheme == "https", url?.host == KG.host,
              let data = data,
              let receipt = try? JSONDecoder().decode(Receipt.self, from: data) else { return .offline }
        if !receipt.ok { return .rejected(data, url) }
        // The server returns either a persisted item or a persisted pending job.
        let item = !(receipt.item_id?.value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true)
        let job = receipt.pending == true && !(receipt.job?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true)
        guard item || job else { return .offline }
        return .ok(data, url)
    }
}
