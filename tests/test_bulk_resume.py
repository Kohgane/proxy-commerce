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
            <input class="row-chk" type="checkbox" value="6" data-title="조명 &lt;b&gt;소형&lt;/b&gt;">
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
        if state == "missing":
            route.fulfill(status=404)
            return
        if state in ("first_batch", "mismatch", "legacy"):
            ids = list("12345")
            results = [{"id": i, "state": "done", "ok": True,
                        "lines": [{"market": "coupang:a", "state": "done"}]} for i in ids]
            selection = {} if state == "legacy" else {
                "selection_ids": list("12345678" if state == "first_batch" else "92345678")}
            route.fulfill(json={**selection, "ok": True, "total": 5, "state": "done", "item_ids": ids,
                                "markets": ["coupang:a"], "http_status": 200,
                                "body": {"ok": True, "results": results}})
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
        assert page.evaluate("Object.values(sessionStorage).map(x=>JSON.parse(x))") == [
            {"jobs": [job_id], "selected": 2}]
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
        assert "선택 2개 · 접수 확인 2개" in page.inner_text("#bulkResumeStatus")
        assert page.is_hidden("#bulkResumeGap")
        page.fill("#bulkResumeSearch", "   ")
        assert page.is_visible("#bulkResumeReset")
        assert page.locator("#bulkResumeRows li:visible").count() == 2
        page.fill("#bulkResumeSearch", "COUPANG:A")
        assert page.locator("#bulkResumeRows li:visible").count() == 1
        page.fill("#bulkResumeSearch", "작업 상품")
        page.select_option("#bulkResumeFilter", "unknown")
        assert "조건에 맞는 상품이 없습니다" in page.inner_text("#bulkResumeCount")
        page.fill("#bulkResumeSearch", "2")
        assert "2개 중 1개" in page.inner_text("#bulkResumeCount")
        assert "확인 필요" in page.inner_text("#bulkResumeRows")
        assert "작업 상품" not in page.inner_text("#bulkResumeRows")
        assert len(calls) == 1 and len(submissions) == 1
        state = "denied"
        page.click("#bulkResumeRead")
        page.get_by_text("로그인과 상품 조회 권한", exact=False).wait_for()
        assert not page.inner_text("#bulkResumeRows")
        assert page.is_hidden("#bulkResumeTools")
        assert page.input_value("#bulkResumeSearch") == ""
        assert page.input_value("#bulkResumeFilter") == "all"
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
        # 8개 선택 후 첫 5개만 요청한 시점에 페이지가 새로고침된다.
        page.evaluate("""() => {
          window.selectedItemIds = () => Array.from({length:8}, (_,i)=>String(i+1));
          window.kgpUploadJob = async body => {window.firstBatch = body; return new Promise(()=>{});};
          runBulkUpload();
        }""")
        assert page.evaluate("firstBatch.item_ids") == ["1", "2", "3", "4", "5"]
        assert page.evaluate("firstBatch.selection_ids") == list("12345678")
        assert page.evaluate("Object.keys(JSON.parse(Object.values(sessionStorage)[0])).sort()") == ["jobs", "selected"]
        state = "missing"
        page.reload()
        page.click("#bulkResumeRead")
        page.wait_for_selector("#bulkResumeClose")
        assert "8개는 접수 여부" in page.inner_text("#bulkResumeGap")
        for state in ("legacy", "mismatch"):
            page.click("#bulkResumeRead")
            page.wait_for_selector("#bulkResumeClose")
            assert "3개는 접수 여부" in page.inner_text("#bulkResumeGap")
            assert page.is_hidden("#bulkResumeMissing")
        state = "first_batch"
        page.click("#bulkResumeRead")
        page.wait_for_selector("#bulkResumeClose")
        assert "선택 8개 · 접수 확인 5개 · 완료 5" in page.inner_text("#bulkResumeStatus")
        assert "3개는 접수 여부" in page.inner_text("#bulkResumeGap")
        page.click("#bulkResumeMissing summary")
        assert page.locator("#bulkResumeMissing li").all_text_contents() == [
            "조명 <b>소형</b> · 상품 ID 6", "상품 ID 7", "상품 ID 8"]
        assert page.locator("#bulkResumeMissing b").count() == 0
        page.fill("#bulkResumeSearch", "3")
        page.select_option("#bulkResumeFilter", "done")
        page.click("#bulkResumeRead")
        page.wait_for_selector("#bulkResumeClose")
        assert "5개 중 1개" in page.inner_text("#bulkResumeCount")
        assert "3개는 접수 여부" in page.inner_text("#bulkResumeGap")
        assert page.locator("#bulkResumeMissing li").count() == 3
        page.click("#bulkResumeReset")
        assert page.locator("#bulkResumeRows li:visible").count() == 5
        assert page.evaluate("document.activeElement.id") == "bulkResumeSearch"
        page.evaluate("window.pcConfirm = async () => false")
        page.click("#bulkResumeClose")
        assert page.is_visible("#bulkResume") and page.evaluate("sessionStorage.length") == 1
        page.evaluate("window.pcConfirm = async () => true")
        page.click("#bulkResumeClose")
        assert page.is_hidden("#bulkResume") and page.evaluate("sessionStorage.length") == 0
        state = "done"
        # 이전 버전은 작업 번호만 남겼다. 중복 상품을 완료로 두 번 세지 않는다.
        page.evaluate("""() => sessionStorage.setItem('kgp.bulk.v1.seller-a',
          JSON.stringify(['a'.repeat(32),'b'.repeat(32)]))""")
        page.reload()
        page.click("#bulkResumeRead")
        page.wait_for_selector("#bulkResumeClose")
        assert "선택 수 기록 없음 · 접수 확인 2개 · 확인 필요 2" in page.inner_text("#bulkResumeStatus")
        assert page.is_hidden("#bulkResumeGap")
        assert page.locator("#bulkResumeRows li").count() == 2
        assert len(submissions) == 1 and all(method == "GET" for method, _ in calls)
        browser.close()
