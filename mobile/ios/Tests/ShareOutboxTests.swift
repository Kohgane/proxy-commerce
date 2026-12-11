import Foundation

struct ShareOutboxTests {
    static func run() throws {
        var checks = 0
        func expect(_ condition: Bool, _ name: String) {
            guard condition else { fatalError("FAIL: \(name)") }
            checks += 1
        }
        func item(_ n: Int) -> ShareItem {
            ShareItem(text: "test \(n)", url: "https://example.com/\(n)", title: "fixture", ts: Double(n))
        }
        // Actual simulator Keychain, unique test service, no production access group.
        let service = "org.kohgane.test.outbox." + UUID().uuidString
        let backend = KeychainOutboxBackend(service: service, group: nil)
        let app = DeliveryOutbox(backend: backend)
        let shareExtension = DeliveryOutbox(backend: backend)
        try app.add(item(1))
        let snapshot = try app.entries()
        expect(snapshot.count == 1, "stored in keychain")
        let restarted = DeliveryOutbox(backend: KeychainOutboxBackend(service: service, group: nil))
        expect(try restarted.entries().first?.item.text == "test 1", "new queue instance reads persisted item")
        try shareExtension.add(item(2))
        try app.acknowledge(snapshot[0])
        expect(try restarted.entries().map { $0.item.text } == ["test 2"], "old snapshot ack preserves concurrent addition")
        try app.acknowledge(snapshot[0])
        expect(try restarted.entries().count == 1, "repeated ack is safe")
        for n in 3...51 { try app.add(item(n)) }
        expect(try app.entries().count == 50, "50 pending items retained")
        do { try app.add(item(52)); fatalError("FAIL: full queue accepted new item") }
        catch { checks += 1 }
        expect(try app.entries().map { $0.item.ts } == Array(2...51).map(Double.init), "full queue does not evict oldest")

        let legacyBytes = try JSONEncoder().encode([item(101), item(102)])
        let migrationBackend = KeychainOutboxBackend(service: service + ".legacy", group: nil)
        let migration = DeliveryOutbox(backend: migrationBackend, legacy: { legacyBytes })
        let old = try migration.entries()
        expect(old.count == 2, "legacy items preserved")
        try migration.acknowledge(old[0])
        let migrationRestart = DeliveryOutbox(backend: migrationBackend, legacy: { legacyBytes })
        expect(try migrationRestart.entries().map { $0.item.ts } == [102], "acknowledged legacy item never resurrects")
        try migrationRestart.add(item(103))
        expect(try migration.entries().count == 2, "new and legacy records coexist")

        // Fault injection verifies preservation, not production success.
        final class FailingBackend: OutboxBackend {
            var values: [String: Data] = [:]
            var failInsert = false
            var failAck = false
            func records() throws -> [String: Data] { values }
            func insert(_ key: String, data: Data) throws {
                if failInsert { throw NSError(domain: "test", code: 1) }
                if values[key] == nil { values[key] = data }
            }
            func acknowledge(_ key: String, tombstone: Data) throws {
                if failAck { throw NSError(domain: "test", code: 2) }
                if key.hasPrefix("legacy-") { values[key] = tombstone }
                else { values.removeValue(forKey: key) }
            }
        }
        let failing = FailingBackend()
        let faultQueue = DeliveryOutbox(backend: failing)
        try faultQueue.add(item(201))
        failing.failInsert = true
        do { try faultQueue.add(item(202)); fatalError("FAIL: failed write reported success") }
        catch { checks += 1 }
        expect(try faultQueue.entries().map { $0.item.ts } == [201], "failed insertion preserves old data")
        failing.failAck = true
        do { try faultQueue.acknowledge(faultQueue.entries()[0]); fatalError("FAIL: failed ack reported success") }
        catch { checks += 1 }
        expect(try faultQueue.entries().count == 1, "failed ack remains pending")
        let corruptLegacy = DeliveryOutbox(backend: failing, legacy: { Data("broken".utf8) })
        do { _ = try corruptLegacy.entries(); fatalError("FAIL: corrupt legacy silently erased") }
        catch { checks += 1 }
        expect(failing.values.count == 1, "corrupt legacy leaves existing records untouched")
        print("ShareOutbox: \(checks) checks passed (real isolated simulator Keychain + injected failures)")
    }
}
