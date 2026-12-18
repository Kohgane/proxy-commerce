"""감독 12-10 밤 — 「다시 등록」 첫 1건이 전시 상태 칸이 없어 거부된 것(NotValidEnum)."""


class _Up:
    def __init__(self, ch):
        self.ch, self.sent = ch, []

    def _api_request(self, method, path, data=None):
        if method == "GET":
            return {"originProduct": {"originProductNo": 1, "statusType": "SUSPENSION", "leafCategoryId": "1", "name": "x", "salePrice": 1000},
                    "smartstoreChannelProduct": dict(self.ch)}
        self.sent.append((method, path, data))
        return {"originProductNo": 2, "smartstoreChannelProductNo": 3}


def _send(ch):
    from src.services import ss_reregister as RR
    up = _Up(ch)
    from unittest.mock import patch
    with patch("src.services.ss_relist_guard.check_sale", return_value=None):  # 전시 상태 조립만 검사
        r = RR.clone_register(up, "1", "50000000")
    return r, up.sent[0][2]


def test_new_listing_always_carries_display_status_on():
    for old in ("SUSPENSION", "ON", "WAIT", None):
        ch = {"channelProductNo": 9, "naverShoppingRegistration": True}
        if old:
            ch["channelProductDisplayStatusType"] = old
        r, body = _send(ch)
        assert r["ok"] and r["new_channel_no"] == "3"
        got = body["smartstoreChannelProduct"]
        assert got["channelProductDisplayStatusType"] == "ON"
        assert "channelProductNo" not in got and got["naverShoppingRegistration"] is True


def test_new_listing_is_posted_as_on_sale_in_the_new_leaf():
    _, body = _send({"channelProductNo": 9, "channelProductDisplayStatusType": "SUSPENSION"})
    op = body["originProduct"]
    assert op["statusType"] == "SALE" and op["leafCategoryId"] == "50000000" and "originProductNo" not in op
