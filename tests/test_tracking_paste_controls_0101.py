from pathlib import Path

from playwright.sync_api import sync_playwright


def test_tracking_controls_checked_before_unwrapping():
    source = (Path(__file__).resolve().parents[1] / "src/seller_console/static/orders.js").read_text(
        encoding="utf-8"
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.set_content('<html lang="en"></html>')
        start = source.index("function unwrapPasteCell(")
        end = source.index("function hasTrackingReceipt(")
        page.add_script_tag(content=source[start:end])
        result = page.evaluate(r"""() => {
            const orders = [{orderId: "A1", marketplace: "shopify"}];
            const paste = cell => trackingItems(orders,
                'order_id\ttracking_no\tmemo\r\nA1\t' + cell + '\t"first\nsecond"\r\n', "CJ", []);
            const failures = [];
            if (trackingInputNotice(new Error("private detail")) !== "Check the tracking number format.") {
                failures.push("unexpected error exposed");
            }
            if (trackingInputNotice(trackingQuoteError()) !== "Check the quotation marks in the pasted rows.") {
                failures.push("quotation guidance lost");
            }
            for (const control of ["\r", "\n", "\t"]) {
                for (const value of [control + "12345678", "12345678" + control]) {
                    for (const cell of ['"' + value + '"', '="' + value + '"']) {
                        try { paste(cell); failures.push(cell); }
                        catch (error) {
                            if (!error.message.includes("Check the tracking number format.")) throw error;
                        }
                    }
                }
            }
            return {failures, valid: paste('=" 1234-5678 "')[0].tracking_no};
        }""")
        browser.close()
    assert result == {"failures": [], "valid": "12345678"}
