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
        assert request.headers.get("x-bulk-scope") == owner
        calls.append((request.method, request.url))
        if state == "denied":
            route.fulfill(status=403)
            return
        if state == "unauthorized":
            route.fulfill(status=401)
            return
        if state == "incomplete_running":
            route.fulfill(json={"ok": True, "state": "running", "total": 1, "item_ids": [], "markets": ["coupang:a"]})
            return
        if state == "server_error":
            route.fulfill(status=500)
            return
        if state == "mixed_running_error":
            if request.url.endswith("a" * 32):
                route.fulfill(json={"ok": True, "total": 1, "state": "running", "item_ids": ["1"],
                                    "markets": ["coupang:a"], "items": [{"id": "1", "title": "진행 상품",
                                    "state": "waiting", "lines": [{"market": "coupang:a", "state": "waiting"}]}]})
            else:
                route.fulfill(status=500)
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
        box = page.locator("#bulkUploadResult")
        check = box.get_by_text("결과만 다시 조회", exact=True)
        for state in ("unauthorized", "server_error", "denied"):
            check.click()
            box.get_by_text("새 탭에서 다시 로그인").wait_for()
            assert box.locator("a").get_attribute("href") == "/auth/login"
            assert not box.locator("li").count()
            assert page.is_disabled("#bulkUploadConfirm")
            page.evaluate("runBulkUpload()")
        state = "running"
        check.click()
        box.get_by_text("작업 상품", exact=False).first.wait_for()
        assert not box.locator("a[href='/auth/login']").count()
        assert len(submissions) == 1 and len(calls) == 4
        calls.clear()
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
        page.get_by_text("같은 계정으로 다시 로그인", exact=False).wait_for()
        assert page.is_visible("#bulkResumeLogin")
        assert page.get_attribute("#bulkResumeLogin", "href") == "/auth/login"
        assert page.get_attribute("#bulkResumeLogin", "target") == "_blank"
        assert page.get_attribute("#bulkResumeLogin", "rel") == "noopener noreferrer"
        assert page.is_hidden("#bulkResumeForceClose")
        assert page.is_hidden("#bulkResumeClose")
        assert not page.inner_text("#bulkResumeRows")
        assert page.is_hidden("#bulkResumeTools")
        assert page.input_value("#bulkResumeSearch") == ""
        assert page.input_value("#bulkResumeFilter") == "all"
        state = "done"
        page.click("#bulkResumeRead")
        page.wait_for_selector("#bulkResumeClose")
        assert page.is_hidden("#bulkResumeLogin")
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
        page.evaluate("""() => {
          sessionStorage.setItem('kgp.bulk.v1.seller-b', JSON.stringify(['c'.repeat(32)]));
          sessionStorage.setItem('kgp.bulk.v1.seller-a', JSON.stringify({jobs:['a'.repeat(32),'b'.repeat(32)], selected:8}));
        }""")
        page.reload()
        page.click("#bulkResumeRead")
        page.wait_for_selector("#bulkResumeClose")
        assert "선택 8개 · 접수 확인 2개 · 확인 필요 2" in page.inner_text("#bulkResumeStatus")
        assert page.is_visible("#bulkResumeGap")
        assert page.locator("#bulkResumeRows li").count() == 2
        # 불완전한 running 응답은 연속으로 와도 강제 닫기를 절대 열지 않는다.
        state = "incomplete_running"
        for _ in range(2):
            page.click("#bulkResumeRead")
            page.get_by_text("처리 중인 작업 2건 · 조회 실패 작업 2건", exact=False).wait_for()
            assert page.is_hidden("#bulkResumeClose")
            assert page.is_hidden("#bulkResumeForceClose")
        # 반복 조회 실패 시 1회는 재조회 유도, 2회 연속 실패 시 확인 후 닫기만 노출한다.
        state = "server_error"
        page.click("#bulkResumeRead")
        page.get_by_text("조회 실패 작업 2건", exact=False).wait_for()
        assert page.is_hidden("#bulkResumeClose")
        assert page.is_hidden("#bulkResumeForceClose")
        assert page.is_hidden("#bulkResumeForceNote")
        # 연속 실패 도중 401 권한 만료가 오면 재로그인 안내가 뜨고 실패 횟수가 초기화된다.
        state = "unauthorized"
        page.click("#bulkResumeRead")
        page.get_by_text("같은 계정으로 다시 로그인", exact=False).wait_for()
        assert page.is_visible("#bulkResumeLogin")
        assert page.is_hidden("#bulkResumeForceClose")
        # 처리 중인 작업이 하나라도 남아 있으면 강제 닫기를 열지 않는다.
        state = "mixed_running_error"
        page.click("#bulkResumeRead")
        page.get_by_text("처리 중인 작업 1건 · 조회 실패 작업 1건", exact=False).wait_for()
        assert page.is_hidden("#bulkResumeClose")
        assert page.is_hidden("#bulkResumeForceClose")
        # 다시 연속 실패(1회 -> 2회)
        state = "server_error"
        page.click("#bulkResumeRead")
        page.get_by_text("조회 실패 작업 2건", exact=False).wait_for()
        assert page.is_hidden("#bulkResumeForceClose")
        page.click("#bulkResumeRead")
        page.wait_for_selector("#bulkResumeForceClose")
        assert page.is_visible("#bulkResumeForceNote")
        assert page.is_hidden("#bulkResumeClose")
        # pcConfirm 미정의/예외 시에도 기록과 잠금이 유지된다.
        page.evaluate("window.savedConfirm = window.pcConfirm; window.pcConfirm = undefined;")
        page.click("#bulkResumeForceClose")
        assert page.is_visible("#bulkResume") and page.evaluate("sessionStorage.getItem('kgp.bulk.v1.seller-a') !== null")
        page.evaluate("() => { window.pcConfirm = async () => { throw new Error('boom'); }; }")
        page.click("#bulkResumeForceClose")
        assert page.is_visible("#bulkResume") and page.evaluate("sessionStorage.getItem('kgp.bulk.v1.seller-a') !== null")
        # 확인창 대기 중 중복 클릭은 1회만 호출되고, 취소하면 기록과 잠금을 유지한다.
        page.evaluate("""() => {
          window.confirmCalls = 0;
          window.pcConfirm = (msg) => {
            window.confirmCalls++;
            window.forceMsg = msg;
            return new Promise(r => setTimeout(() => r(false), 50));
          };
        }""")
        page.evaluate("""() => {
          document.getElementById('bulkResumeForceClose').click();
          document.getElementById('bulkResumeForceClose').click();
        }""")
        page.wait_for_function("!document.getElementById('bulkResumeForceClose').disabled")
        assert page.evaluate("window.confirmCalls") == 1
        assert "조회 실패 작업 2건" in page.evaluate("window.forceMsg")
        assert "접수 내역과 선택 수도 일치하지 않습니다" in page.evaluate("window.forceMsg")
        assert "자동 재전송은 하지 않습니다" in page.evaluate("window.forceMsg")
        assert page.is_visible("#bulkResume") and page.evaluate("sessionStorage.getItem('kgp.bulk.v1.seller-a') !== null")
        # 정상 조회로 복구되면 강제 닫기 상태가 초기화된다.
        state = "done"
        page.click("#bulkResumeRead")
        page.wait_for_selector("#bulkResumeClose")
        assert page.is_hidden("#bulkResumeForceClose")
        assert page.is_hidden("#bulkResumeForceNote")
        # 다시 단일 실패해도 즉시 열리지 않고 2회 연속 실패 때만 열린다.
        state = "server_error"
        page.click("#bulkResumeRead")
        page.get_by_text("조회 실패 작업 2건", exact=False).wait_for()
        assert page.is_hidden("#bulkResumeForceClose")
        page.click("#bulkResumeRead")
        page.wait_for_selector("#bulkResumeForceClose")
        page.evaluate("window.pcConfirm = async () => true")
        page.click("#bulkResumeForceClose")
        assert page.is_hidden("#bulkResume")
        assert page.evaluate("window.kgpBulkResume.blocked()") is False
        assert page.evaluate("sessionStorage.getItem('kgp.bulk.v1.seller-a')") is None
        assert page.evaluate("sessionStorage.getItem('kgp.bulk.v1.seller-b') !== null")
        assert len(submissions) == 1 and all(method == "GET" for method, _ in calls)
        browser.close()
