import XCTest

final class OutboxXCTests: XCTestCase {
    func testPersistentDeliveryContracts() throws {
        try ShareOutboxTests.run()
    }
}
