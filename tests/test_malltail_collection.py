"""Exercise the extension with inert HTML and no network access."""
import json
from pathlib import Path

import pytest

EXT = Path(__file__).resolve().parents[1] / "extensions" / "malltail-collector"


def test_permissions():
    manifest = json.loads((EXT / "manifest.json").read_text(encoding="utf8"))
    assert manifest["host_permissions"] == ["https://post.malltail.com/*"]
    assert set(manifest["permissions"]) == {"alarms", "storage", "offscreen"}
    assert "content_scripts" not in manifest


@pytest.fixture(scope="module")
def browser_api():
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        yield pw


@pytest.fixture(scope="module")
def reader(browser_api):
    pw = browser_api
    if not Path(pw.chromium.executable_path).exists() and not list(
        Path(pw.chromium.executable_path).parents[2].glob("chromium_headless_shell-*")
    ):
        pytest.skip("Chromium unavailable")
    browser = pw.chromium.launch(channel="chromium" if Path(pw.chromium.executable_path).exists() else None)
    page = browser.new_page()
    page.route("**/*", lambda route: route.abort())
    page.evaluate("""() => {
      window.chrome = {runtime:{id:'test',onMessage:{addListener:fn=>window.readLists=fn}}};
      window.fetch = async (url, opts) => {
        if (opts.credentials !== 'include' || opts.redirect !== 'manual' ||
            opts.method || opts.body || opts.cache !== 'no-store') throw Error();
        if (url.includes('KRdeliver') && !window.waitingDone) throw Error();
        const html = window.pages[url];
        if (!html) throw Error();
        return {ok:true, text:async () => {
          await Promise.resolve();
          window.waitingDone = true;
          return html;
        }};
      };
    }""")
    for name in ("parser.js", "read.js"):
        page.add_script_tag(content=(EXT / name).read_text(encoding="utf8"))
    yield page
    browser.close()


def listing(stage, count, rows):
    return f"""<a>로그아웃</a><h2>{stage} 단계는</h2>
    구매하신 총 {count}건의 구매 내역입니다.
    <script>상세보기</script><select><option>출고완료</option></select>
    <dt>배송신청번호 / 작성일 상품정보/옵션 배송방법 신청분류 진행상태</dt>
    {rows}"""


ROW = "<dd>G26010100001<span>2026.01.01</span>상세보기 비공개 출고완료 배송조회</dd>"
EMPTY = "조건에 해당하는 값이 없습니다."
WAIT = listing("출고완료", 1, ROW)
DOM = listing("국내배송중", 0, EMPTY)


def scan(reader, waiting=WAIT, domestic=DOM):
    return reader.evaluate("""pages => {
    window.pages = pages; window.waitingDone = false;
    return new Promise(resolve => readLists('readLists',{id:'test'},resolve));
    }""", {
    "https://post.malltail.com/orders/index/USdelcomp": waiting,
    "https://post.malltail.com/orders/index/KRdeliver/AL/A": domestic,
    })


def test_stages_and_minimization(reader):
    assert scan(reader) == {"waiting": ["G26010100001"], "domestic": []}
    domestic = listing("국내배송중", 1, ROW.replace("출고완료", "국내배송중"))
    assert scan(reader, WAIT, domestic) == {"error": "changed"}
    assert scan(reader, listing("출고완료", 0, EMPTY), domestic) == {
        "waiting": [], "domestic": ["G26010100001"]
    }


@pytest.mark.parametrize("waiting,error", [
    (WAIT.replace("G260", "KG260"), "partial"), ("로그인", "login"), ("", "network"), (listing("출고완료", 2, ROW), "partial"),
    (listing("출고완료", 2, ROW * 2), "partial"), (listing("출고완료", 0, ""), "partial"),
    (listing("출고완료", 1, ROW.replace("출고완료", "입고")), "layout"),
    (WAIT.replace("비공개 출고완료", "비공개 입고") + "<footer>출고완료</footer>", "layout"),
    (WAIT.replace("배송신청번호", "기타"), "layout"),
])
def test_incomplete_never_returns_counts(reader, waiting, error):
    assert scan(reader, waiting) == {"error": error}


def test_installed_extension(tmp_path, browser_api):
    import shutil

    folder = shutil.copytree(EXT, tmp_path / "extension")
    script = folder / "read.js"
    script.write_text(
        "globalThis.fetch = async url => new Response(url.endsWith('USdelcomp') ? "
        + json.dumps(WAIT) + " : " + json.dumps(DOM) + ");\n"
        + script.read_text(encoding="utf8"), encoding="utf8",
    )
    pw = browser_api
    if not Path(pw.chromium.executable_path).exists():
        pytest.skip("Full Chrome for Testing required")
    with pw.chromium.launch_persistent_context(
        str(tmp_path / "profile"), channel="chromium", headless=True,
        args=[f"--disable-extensions-except={folder}", f"--load-extension={folder}"],
    ) as context:
        worker = (context.service_workers or [context.wait_for_event("serviceworker", timeout=8000)])[0]
        page = context.new_page()
        page.goto(worker.url.replace("worker.js", "popup.html"))
        page.get_by_text("출고완료 · 항공 선적 대기 1건").wait_for(timeout=5000)
        assert "국내배송중 · 송장 대조 필요 0건" in page.locator("body").inner_text()
        assert worker.evaluate("async () => (await chrome.alarms.get('scan')).periodInMinutes") == 30
        page.get_by_role("button").click()
        page.get_by_text("G26010100001").wait_for(timeout=5000)
