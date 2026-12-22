"""새로고침 뒤에는 소유자 검사 GET으로만 이전 일괄 등록을 읽는다."""
from pathlib import Path

import pytest

ROOT = Path("src/seller_console")


def test_resume_is_tab_scoped_and_never_submits():
    pw = pytest.importorskip("playwright.sync_api")
    template = (ROOT / "templates/collect_history.html").read_text(encoding="utf8")
    panel = template[template.index('<aside id="bulkResume"'):].split('</aside>')[0] + '</aside>'
    functions = template[template.index("async function openBulkUploadModal("):].split("</script>")[0]
    script = (ROOT / "static/bulk-resume.js").read_text(encoding="utf8")
    shared = (ROOT / "static/seller.js").read_text(encoding="utf8")
    upload = shared[shared.index("window.kgpUploadJob = async function"):].split("\n};", 1)[0] + "\n};"
    submissions = []
    calls = []
    owner = "seller-a"
    state = "running"

    def handle(route):
        request = route.request
        if request.url == "https://kgp.test/":
            html = panel.replace("{{ bulk_resume_scope }}", owner)
            html += """
            <input class="bulk-market-chk" checked type="checkbox" value="coupang:a">
            <input id="bulkMargin" value="35">
            <button id="bulkRetry"></button><button id="bulkUploadConfirm"></button>
            <div id="bulkUploadProgress" class="d-none"></div><div id="bulkProgressAction"></div>
            <div id="bulkProgressBar"></div><div id="bulkProgressText"></div><div id="bulkUploadResult"></div>
            <script>function pcToast(){} function kgpMarketMessage(x){return x;}
            function selectedItemIds(){return ['1','2']}
            function setButtonLoading(){} async function refreshCollectRows(){}
            """ + upload + "\n"
            html += functions + "\n" + script + "</script>"
            route.fulfill(content_type="text/html; charset=utf-8", body=html)
            return
        if request.method == "POST":
            submissions.append(request.post_data_json)
            route.abort()
            return
        calls.append((request.method, request.url))
        if state == "denied":
            route.fulfill(status=403)
            return
        rows = [{"id": "1", "title": "작업 상품", "state": "done", "ok": True,
                 "lines": [{"market": "coupang:a", "state": "done"}]}]
        route.fulfill(json={"ok": True, "total": 2, "state": state, "item_ids": ["1", "2"],
                            "markets": ["coupang:a"], "items": rows, "http_status": 200,
                            "body": {"ok": True, "results": rows + [
                                {"id": "2", "state": "done", "lines": [{"market": "other", "state": "done"}]}]}})

    with pw.sync_playwright() as p:
        exe = Path("/opt/pw-browsers/chromium")
        browser = p.chromium.launch(executable_path=str(exe) if exe.exists() else None)
        page = browser.new_page()
        page.set_default_timeout(4000)
        page.route("**/*", handle)
        page.goto("https://kgp.test/")
        page.evaluate("runBulkUpload()")
        assert len(submissions) == 1
        job_id = submissions[0]["request_id"]
        assert len(job_id) == 32
        page.locator("#bulkUploadResult").get_by_text("결과만 다시 조회", exact=True).wait_for()
        assert page.evaluate("Object.values(sessionStorage)") == ['["' + job_id + '"]']
        owner = "seller-b"
        page.reload()
        assert page.is_hidden("#bulkResume")
        owner = "seller-a"
        page.reload()
        assert page.is_visible("#bulkResume") and not calls
        page.evaluate("runBulkUpload()")
        page.click("#bulkResumeRead")
        page.wait_for_selector("#bulkResumeRows li")
        assert page.is_hidden("#bulkResumeClose")
        assert "작업 상품" in page.inner_text("#bulkResumeRows")
        state = "denied"
        page.click("#bulkResumeRead")
        page.get_by_text("로그인과 상품 조회 권한", exact=False).wait_for()
        assert not page.inner_text("#bulkResumeRows")
        state = "done"
        page.click("#bulkResumeRead")
        page.wait_for_selector("#bulkResumeClose")
        assert "확인 필요" in page.inner_text("#bulkResumeRows")
        assert "other" not in page.inner_text("#bulkResumeRows")
        page.click("#bulkResumeClose")
        page.reload()
        assert page.is_hidden("#bulkResume") and page.evaluate("sessionStorage.length") == 0
        assert calls == [("GET", "https://kgp.test/seller/collect/upload/job/" + job_id)] * 3
        assert len(submissions) == 1
        browser.close()
