import json
import unittest
from unittest.mock import patch

from src.services.percenty_takeover import Hold, link_sources
from src.services.percenty_takeover_sources import PublicSourceSession, observe_shopify


class ResponseSession:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        return self.replies.pop(0)


def reply(value, status=200, content_type="application/json"):
    return {"status": status, "body": json.dumps(value).encode(), "content_type": content_type}


def mapping():
    return {"family": "direct", "url": "https://store.example/en-us/products/widget", "source_variant_id": "2"}


def replies():
    product = {"handle": "widget", "variants": [{"id": 1, "price": 100, "available": True},
                                                  {"id": 2, "price": 250000, "available": True}]}
    return [reply({"currency": "JPY"}), reply(product), reply({"currency": "JPY"})]


class SourceTests(unittest.TestCase):
    def test_missing_source_url_retains_exact_recovery_identity(self):
        row = {"market": "naver", "account": "a", "listing_id": "1", "seller_code": "x"}
        result = link_sources([row], {"x": {"f": "temu", "u": None}})
        self.assertEqual(result["added"], 0)
        self.assertEqual(result["held"][0]["reason"], "source_url_missing")
        self.assertEqual(result["held"][0]["account"], "a")
        self.assertEqual(result["held"][0]["percenty_id"], "x")

    def test_live_protocol_exact_variant_currency_locale_and_evidence(self):
        session = ResponseSession(replies())
        quote = observe_shopify(mapping(), session, now=100)
        self.assertEqual(quote["price"], "2500")
        self.assertEqual(quote["currency"], "JPY")
        self.assertEqual(quote["variant_id"], "2")
        self.assertEqual(quote["observed_at"], 100)
        self.assertEqual(session.calls, ["https://store.example/en-us/cart.js",
                                        "https://store.example/en-us/products/widget.js",
                                        "https://store.example/en-us/cart.js"])
        self.assertTrue(quote["evidence"].startswith("shopify_ajax_sha256:"))

    def test_currency_drift_never_becomes_actionable_quote(self):
        docs = replies()
        docs[-1] = reply({"currency": "USD"})
        with self.assertRaisesRegex(Hold, "currency_changed"):
            observe_shopify(mapping(), ResponseSession(docs))

    def test_json_404_or_redirect_never_means_source_page_removed(self):
        for status in (301, 302, 401, 403, 404, 429, 500):
            session = ResponseSession([replies()[0], reply({}, status)])
            with self.subTest(status=status), self.assertRaisesRegex(Hold, "http_unverified"):
                observe_shopify(mapping(), session)
            self.assertEqual(len(session.calls), 2)

    def test_html_challenge_or_invalid_json_never_accepted(self):
        for doc in (reply({}, content_type="text/html"),
                    {"status": 200, "body": b"bad", "content_type": "application/json"}, reply([])):
            with self.assertRaises(Hold):
                observe_shopify(mapping(), ResponseSession([doc]))

    def test_other_sources_and_non_shopify_paths_never_guessed(self):
        for m in ({**mapping(), "family": "amazon"},
                  {**mapping(), "url": "https://store.example/product/123.html"},
                  {**mapping(), "url": "https://store.example/../../products/widget"}):
            session = ResponseSession([])
            with self.assertRaises(Hold):
                observe_shopify(m, session)
            self.assertEqual(session.calls, [])

    def test_no_cheapest_variant_fallback(self):
        with self.assertRaisesRegex(Hold, "variant_required"):
            observe_shopify({**mapping(), "source_variant_id": ""}, ResponseSession(replies()))

    def test_observed_family_aliases_are_not_dropped(self):
        row = {"market": "naver", "account": "a", "listing_id": "1", "seller_code": "x"}
        aliases = {"tb": "taobao", **{f"amz_{c}": "amazon" for c in ("us", "jp", "de", "it", "fr", "uk", "ca", "es", "mx")}}
        for alias, expected in aliases.items():
            result = link_sources([row], {"x": {"f": alias, "u": "https://store.example/p"}})
            with self.subTest(alias=alias):
                self.assertEqual(result["added"], 1)
                self.assertEqual(next(iter(result["map"].values()))["family"], expected)

    def test_unapproved_hosts_and_plaintext_do_not_resolve(self):
        session = PublicSourceSession(["store.example"])
        with patch("src.services.percenty_takeover_sources.socket.getaddrinfo") as dns:
            for url in ("http://store.example/p", "https://other.example/p", "https://store.example:8443/p"):
                with self.assertRaises(Hold):
                    session.get(url)
            dns.assert_not_called()

    def test_private_mixed_and_metadata_addresses_do_not_connect(self):
        session = PublicSourceSession(["store.example"])
        for addresses in (["127.0.0.1"], ["169.254.169.254"], ["::1"], ["8.8.8.8", "10.1.2.3"]):
            answers = [(2, 1, 6, "", (ip, 443)) for ip in addresses]
            with patch("src.services.percenty_takeover_sources.socket.getaddrinfo", return_value=answers), \
                    patch("src.services.percenty_takeover_sources._PinnedHTTPS") as connection:
                with self.assertRaisesRegex(Hold, "not_public"):
                    session.get("https://store.example/p")
                connection.assert_not_called()

    def test_denied_host_is_paused_without_retry(self):
        session = PublicSourceSession(["store.example"])
        answers = [(2, 1, 6, "", ("8.8.8.8", 443))]
        with patch("src.services.percenty_takeover_sources.socket.getaddrinfo", return_value=answers), \
                patch("src.services.percenty_takeover_sources._PinnedHTTPS") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 429
            response.read.return_value = b"rate limited"
            response.getheaders.return_value = []
            response.getheader.return_value = "text/plain"
            self.assertEqual(session.get("https://store.example/p")["status"], 429)
            with self.assertRaisesRegex(Hold, "paused"):
                session.get("https://store.example/other")
            self.assertEqual(connection.call_count, 1)
            self.assertEqual(connection.call_args.args, ("store.example", "8.8.8.8"))
            self.assertEqual(connection.return_value.request.call_args.args[:2], ("GET", "/p"))

    def test_large_payload_stops_and_closes_connection(self):
        session = PublicSourceSession(["store.example"], max_bytes=3)
        with patch("src.services.percenty_takeover_sources.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("8.8.8.8", 443))]), \
                patch("src.services.percenty_takeover_sources._PinnedHTTPS") as connection:
            connection.return_value.getresponse.return_value.read.return_value = b"1234"
            with self.assertRaisesRegex(Hold, "too_large"):
                session.get("https://store.example/p")
            connection.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
