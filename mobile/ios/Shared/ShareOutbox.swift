import Foundation
import Security
import CryptoKit

struct OutboxEntry {
    let key: String
    let item: ShareItem
}

protocol OutboxBackend {
    func records() throws -> [String: Data]
    func insert(_ key: String, data: Data) throws
    func acknowledge(_ key: String, tombstone: Data) throws
}

// One keychain item per delivery: a retry never rewrites another process's queue.
struct KeychainOutboxBackend: OutboxBackend {
    let service: String
    let group: String?
    private var query: [String: Any] {
        var q: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                kSecAttrService as String: service,
                                kSecUseDataProtectionKeychain as String: true]
        if let group = group { q[kSecAttrAccessGroup as String] = group }
        return q
    }
    private func check(_ status: OSStatus) throws {
        if status != errSecSuccess { throw NSError(domain: NSOSStatusErrorDomain, code: Int(status)) }
    }
    func records() throws -> [String: Data] {
        var q = query
        q[kSecMatchLimit as String] = kSecMatchLimitAll
        q[kSecReturnAttributes as String] = true
        q[kSecReturnData as String] = true
        var value: CFTypeRef?
        let status = SecItemCopyMatching(q as CFDictionary, &value)
        if status == errSecItemNotFound { return [:] }
        try check(status)
        guard let rows = value as? [[String: Any]] else {
            throw NSError(domain: "ShareOutbox", code: 1)
        }
        var records: [String: Data] = [:]
        for row in rows {
            guard let key = row[kSecAttrAccount as String] as? String,
                  let data = row[kSecValueData as String] as? Data else {
                throw NSError(domain: "ShareOutbox", code: 2)
            }
            records[key] = data
        }
        return records
    }
    func insert(_ key: String, data: Data) throws {
        var q = query
        q[kSecAttrAccount as String] = key
        q[kSecValueData as String] = data
        q[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
        let status = SecItemAdd(q as CFDictionary, nil)
        // A concurrent legacy migration may have already stored or acknowledged it.
        if status != errSecDuplicateItem { try check(status) }
    }
    func acknowledge(_ key: String, tombstone: Data) throws {
        var q = query
        q[kSecAttrAccount as String] = key
        let status: OSStatus
        if key.hasPrefix("legacy-") {
            // Keep this receipt so the untouched old array cannot resurrect it.
            status = SecItemUpdate(q as CFDictionary, [kSecValueData as String: tombstone] as CFDictionary)
        } else {
            status = SecItemDelete(q as CFDictionary)
        }
        if status != errSecItemNotFound { try check(status) }
    }
}

final class DeliveryOutbox {
    private struct Record: Codable { let item: ShareItem? }
    private let backend: OutboxBackend
    private let legacy: () throws -> Data?
    init(backend: OutboxBackend, legacy: @escaping () throws -> Data? = { nil }) {
        self.backend = backend; self.legacy = legacy
    }
    private func encode(_ item: ShareItem?) throws -> Data {
        let encoder = JSONEncoder(); encoder.outputFormatting = [.sortedKeys]
        return try encoder.encode(Record(item: item))
    }
    func entries() throws -> [OutboxEntry] {
        if let old = try legacy() {
            for item in try JSONDecoder().decode([ShareItem].self, from: old) {
                let data = try encode(item)
                let key = "legacy-" + SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
                try backend.insert(key, data: data)
            }
        }
        return try backend.records().compactMap { key, data in
            let record = try JSONDecoder().decode(Record.self, from: data)
            return record.item.map { OutboxEntry(key: key, item: $0) }
        }.sorted { $0.item.ts < $1.item.ts }
    }
    func add(_ item: ShareItem) throws {
        // Admission limit only. Never discard an older pending item to make room.
        // Concurrent app/extension additions may exceed 50 slightly; both are kept.
        guard try entries().count < 50 else { throw NSError(domain: "ShareOutbox", code: 50) }
        try backend.insert("item-" + UUID().uuidString, data: encode(item))
    }
    func acknowledge(_ entry: OutboxEntry) throws {
        try backend.acknowledge(entry.key, tombstone: encode(nil))
    }
}

enum Outbox {
    private static let queue = DeliveryOutbox(
        backend: KeychainOutboxBackend(service: "org.kohgane.gogabridj.outbox.v2", group: KG.group),
        legacy: { Vault.get("outbox")?.data(using: .utf8) })
    static func all() -> [OutboxEntry]? { try? queue.entries() }
    @discardableResult static func add(_ item: ShareItem) -> Bool {
        do { try queue.add(item); return true } catch { return false }
    }
    @discardableResult static func acknowledge(_ entry: OutboxEntry) -> Bool {
        do { try queue.acknowledge(entry); return true } catch { return false }
    }
}
