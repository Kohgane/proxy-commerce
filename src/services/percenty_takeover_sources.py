"""Read-only Shopify observations for the operator takeover command.

Only operator-allowlisted HTTPS origins are contacted. Public DNS addresses are
pinned for each TLS connection, with the original hostname verified. No proxy,
redirect, authentication, cart mutation, retry or source-family fallback.
"""
from __future__ import annotations

import http.client
from http.cookies import CookieError, SimpleCookie
import ipaddress
import json
import re
import socket
import ssl
import time
from urllib.parse import urlsplit, urlunsplit

from src.services.percenty_takeover import Hold, fingerprint, source_url
from src.services.percenty_takeover_naver import shopify_quote


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, address, *, timeout):
        super().__init__(host, timeout=timeout, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        sock = socket.create_connection((self.address, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise


class PublicSourceSession:
    def __init__(self, allowed_hosts, *, timeout=15, max_bytes=2_000_000):
        self.allowed_hosts = set(allowed_hosts)
        self.timeout, self.max_bytes = timeout, max_bytes
        self.cookies = {}
        self.blocked_hosts = set()

    def get(self, url):
        p = urlsplit(source_url(url))
        if (p.scheme != "https" or p.port not in (None, 443)
                or p.hostname not in self.allowed_hosts):
            raise Hold("source_host_not_allowed")
        if p.hostname in self.blocked_hosts:
            raise Hold("source_host_paused_after_denial")
        try:
            addresses = {a[4][0] for a in socket.getaddrinfo(p.hostname, 443, type=socket.SOCK_STREAM)}
            if not addresses or not all(ipaddress.ip_address(a).is_global for a in addresses):
                raise Hold("source_address_not_public")
            conn = _PinnedHTTPS(p.hostname, sorted(addresses)[0], timeout=self.timeout)
            path = urlunsplit(("", "", p.path or "/", p.query, ""))
            headers = {"Accept": "application/json", "User-Agent": "gogabridj-source-audit/1.0"}
            saved = self.cookies.get(p.hostname, {})
            if saved:
                headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in saved.items())
            try:
                conn.request("GET", path, headers=headers)
                response = conn.getresponse()
                if response.status in (401, 403, 429):
                    self.blocked_hosts.add(p.hostname)
                body = response.read(self.max_bytes + 1)
                if len(body) > self.max_bytes:
                    raise Hold("source_response_too_large")
                # Preserve only root-path cookies for this exact host. No values
                # enter returned evidence, errors, logs or the operator journal.
                for name, value in response.getheaders():
                    if name.lower() == "set-cookie":
                        cookie = SimpleCookie()
                        cookie.load(value)
                        for key, item in cookie.items():
                            domain = item["domain"].lstrip(".").lower()
                            if item["path"] == "/" and domain in ("", p.hostname):
                                self.cookies.setdefault(p.hostname, {})[key] = item.coded_value
                return {"status": response.status, "body": body,
                        "content_type": response.getheader("Content-Type", "")}
            finally:
                conn.close()
        except Hold:
            raise
        except (OSError, ValueError, CookieError, http.client.HTTPException):
            raise Hold("source_transport_failed") from None


def _document(response):
    if response.get("status") != 200:
        raise Hold("source_http_unverified")
    if "json" not in response.get("content_type", "").lower():
        raise Hold("source_json_required")
    try:
        doc = json.loads(response["body"])
    except (ValueError, TypeError):
        raise Hold("source_invalid_json") from None
    if not isinstance(doc, dict):
        raise Hold("source_invalid_json")
    return doc


def observe_shopify(mapping, session, *, now=None):
    if mapping.get("family") != "direct":
        raise Hold("source_reader_not_connected")
    url = source_url(mapping["url"])
    p = urlsplit(url)
    match = re.fullmatch(r"(.*)/products/([^/]+)/?", p.path)
    if not match:
        raise Hold("source_not_shopify_product_path")
    prefix, handle = match.groups()
    # Explicitly reject collections/.. and arbitrary paths in a locale prefix.
    if prefix and not re.fullmatch(r"/[a-z]{2}(?:-[A-Za-z]{2})?", prefix):
        raise Hold("shopify_locale_path_unverified")
    root = urlunsplit((p.scheme, p.netloc, prefix + "/", "", ""))
    # Read currency before and after the product to reject market/cookie drift.
    cart_before = _document(session.get(root + "cart.js"))
    product = _document(session.get(root + "products/" + handle + ".js"))
    cart_after = _document(session.get(root + "cart.js"))
    if cart_before.get("currency") != cart_after.get("currency"):
        raise Hold("shopify_currency_changed_during_read")
    observed = int(time.time()) if now is None else now
    evidence = "shopify_ajax_sha256:" + fingerprint({"product": product, "currency": cart_after.get("currency")})
    # A JSON endpoint 404 does not establish that the original product vanished.
    # No stop instruction is synthesized here; confirmed page evidence is separate.
    return shopify_quote(url, product, cart_after,
                         variant_id=mapping.get("source_variant_id", ""),
                         now=observed, evidence=evidence)
