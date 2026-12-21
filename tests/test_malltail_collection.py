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
        window.calls.push(url);
        const value = window.pages[url];
        const html = Array.isArray(value) ? value.shift() : value;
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


def scan(reader, waiting=WAIT, domestic=DOM, more=None):
    return reader.evaluate("""pages => {
    window.calls = []; window.pages = pages; window.waitingDone = false;
    return new Promise(resolve => readLists('readLists',{id:'test'},resolve));
    }""", {
        "https://post.malltail.com/orders/index/USdelcomp": waiting,
        "https://post.malltail.com/orders/index/KRdeliver/AL/A": domestic,
        **(more or {}),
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
    second = BASE + "USdelcomp" + FILTERS + "2"
    pages = {
        BASE + "USdelcomp": batch(0, 10, 11, second).replace(">2</a>", ">다음</a>"),
        second: batch(10, 11, 11),
        BASE + "KRdeliver/AL/A": batch(11, 12, 1, stage="국내배송중"),
    }
    script.write_text(
        "const fixtures = " + json.dumps(pages) + ";\n"
        "globalThis.fetch = async url => new Response(fixtures[url]);\n"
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
        page.get_by_text("출고완료 · 항공 선적 대기 11건").wait_for(timeout=5000)
        assert "국내배송중 · 송장 대조 필요 1건" in page.locator("body").inner_text()
        assert worker.evaluate("async () => (await chrome.alarms.get('scan')).periodInMinutes") == 30
        page.get_by_role("button", name="다시 조회").click()
        page.get_by_text("G00000000010").wait_for(timeout=5000)
        assert page.locator("#changes").is_hidden()
        check_domestic_marks(page, worker)


def check_domestic_marks(page, worker):
    ref = "G00000000011"
    old = "G00000000012"
    # Seed the prior session snapshot. The offscreen page still exercises the real parser.
    def seed(previous):
        worker.evaluate("snapshot => chrome.storage.session.set({snapshot})", previous)

    def refresh():
        return page.evaluate("() => chrome.runtime.sendMessage('refresh')")

    seed({"time": 0, "pending": True, "domestic": [old], "fresh": [old]})
    page.get_by_text("조회가 끝나지 않았습니다.", exact=False).wait_for(timeout=5000)
    assert old not in page.locator("body").inner_text()
    assert page.locator("#changes").is_hidden()
    seed({"time": 1, "waiting": [], "domestic": [old], "fresh": []})
    assert refresh()["fresh"] == [ref]
    page.locator("mark").wait_for(timeout=5000)
    assert ref in page.locator("mark").inner_text()
    assert old not in page.locator("body").inner_text()
    assert refresh()["fresh"] == [ref]
    assert not page.evaluate("() => chrome.runtime.sendMessage({type:'clearMarks', time:1})")
    assert page.locator("mark").is_visible()
    page.get_by_role("button", name="새 표시 지우기").click()
    page.locator("mark").wait_for(state="hidden", timeout=5000)
    assert ref in page.locator("#results").inner_text()
    assert refresh()["fresh"] == []
    seed({"time": 2, "error": "login"})
    assert refresh()["fresh"] == []
    page.get_by_text("비교할 이전 기록이 없어", exact=False).wait_for(timeout=5000)
    assert page.locator("#changes").is_hidden()
    seed({"time": 3, "waiting": [], "domestic": [old, ref], "fresh": [old]})
    assert refresh()["fresh"] == []
    seed({"time": 4, "waiting": [ref], "domestic": [], "fresh": []})
    assert refresh()["fresh"] == [ref]
    assert worker.evaluate("() => chrome.action.getBadgeText({})") == "1"
    assert worker.evaluate("() => chrome.action.getBadgeBackgroundColor({})") == [23, 84, 177, 255]
    # A refresh already in flight must win over an older popup.
    latest, cleared = page.evaluate("""async () => {
        const {snapshot} = await chrome.storage.session.get('snapshot');
        return Promise.all([chrome.runtime.sendMessage('refresh'),
            chrome.runtime.sendMessage({type:'clearMarks', time:snapshot.time})]);
    }""")
    assert not cleared
    assert latest["fresh"] == [ref]

BASE = "https://post.malltail.com/orders/index/"
FILTERS = "?search_type=&date_gb=&new_keyword=&date_from=&date_to=&search_kind=&page="


def batch(start, end, total=24, next_url="", stage="출고완료"):
    rows = "".join(ROW.replace("G26010100001", f"G{i:011}").replace("출고완료", stage)
                   for i in range(start, end))
    if next_url:
        rows += f'<a href="{next_url}">{start // 10 + 2}</a>'
    return listing(stage, total, rows)


@pytest.mark.parametrize("domestic", [True, False])
def test_three_pages(reader, domestic):
    path = "KRdeliver/AL/A" if domestic else "USdelcomp/AL/A"
    label = "국내배송중" if domestic else "출고완료"
    second, third = (BASE + path + FILTERS + str(i) for i in (2, 3))
    first = batch(0, 10, next_url=second, stage=label)
    more = {second: batch(10, 20, next_url=FILTERS + "3", stage=label),
            third: batch(20, 24, stage=label)}
    result = scan(reader, listing("출고완료", 0, EMPTY) if domestic else first,
                  first if domestic else DOM, more)
    refs = [f"G{i:011}" for i in range(24)]
    assert result == {"waiting": [] if domestic else refs, "domestic": refs if domestic else []}
    calls = reader.evaluate("window.calls")
    waiting_url, domestic_url = BASE + "USdelcomp", BASE + "KRdeliver/AL/A"
    if domestic:
        assert calls == [waiting_url] + [domestic_url, second, third] * 2
    else:
        assert calls == [waiting_url, second, third] * 2 + [domestic_url]


@pytest.mark.parametrize("link", ["", "https://example.org/?page=2", "?page=3",
                                  "?token=hidden&page=2", BASE + "KRdeliver/AL/A?page=2"])
def test_never_follow_unexpected_link(reader, link):
    assert scan(reader, batch(0, 10, next_url=link)) == {"error": "partial"}
    assert reader.evaluate("window.calls") == [BASE + "USdelcomp"]


@pytest.mark.parametrize("html,error", [
    (batch(9, 19), "changed"), (batch(10, 20, 23), "changed"),
    (batch(10, 18), "partial"), ("로그인", "login"), ("", "network"),
])
def test_second_page_failure_discards_whole_scan(reader, html, error):
    url = BASE + "USdelcomp?page=2"
    assert scan(reader, batch(0, 10, next_url=url), more={url: html}) == {"error": error}


def test_limit_does_not_publish_partial_list(reader):
    base = BASE + "USdelcomp?page="
    pages = {base + str(i + 1): batch(i * 10, i * 10 + 10, 201, base + str(i + 2))
             for i in range(20)}
    assert scan(reader, pages[base + "1"], more=pages) == {"error": "partial"}
    assert len(reader.evaluate("window.calls")) == 20

@pytest.mark.parametrize("label", ["›", "»", '<img alt="다음">'])
def test_twenty_pages_with_next_group(reader, label):
    base = BASE + "USdelcomp?page="
    pages = {base + str(i + 1): batch(i * 10, i * 10 + 10, 200,
                                      base + str(i + 2) if i < 19 else "")
             for i in range(20)}
    pages[base + "10"] = pages[base + "10"].replace(">11</a>", f">{label}</a>")
    result = scan(reader, pages[base + "1"], more=pages)
    assert result == {"waiting": [f"G{i:011}" for i in range(200)], "domestic": []}
    assert len(reader.evaluate("window.calls")) == 41


def test_same_total_replacement_between_pages(reader):
    second = BASE + "USdelcomp?page=2"
    first = [batch(0, 10, 20, second), batch(1, 11, 20, second)]
    # Before page two, ref 0 disappears and ref 20 arrives. Neither pass has duplicates.
    assert scan(reader, first, more={second: batch(11, 21, 20)}) == {"error": "changed"}


def test_second_pass_later_page_changes(reader):
    second = BASE + "USdelcomp?page=2"
    later = [batch(10, 20, 20), batch(11, 21, 20)]
    assert scan(reader, batch(0, 10, 20, second), more={second: later}) == {"error": "changed"}


def test_worker_restart_during_scan():
    """Discard the JS context mid-read and restart with the offscreen document still open."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("Node unavailable")
    run = subprocess.run([node, "-e", """
const vm = require('node:vm');
const assert = require('node:assert/strict');
const code = require('node:fs').readFileSync('worker.js', 'utf8');
let snapshot = {domestic:['a','b','c'], fresh:['a','c'], waiting:['d'], time:1};
const hook = {addListener() {}};
let open = false;
const events = [];
const offscreen = {
  async createDocument() {
    assert.equal(open, false);
    events.push('create');
    open = true;
  },
  async closeDocument() {
    assert.equal(open, true);
    events.push('close');
    open = false;
  }
};
function startWorker(sendMessage) {
  const chrome = {
    runtime:{
      sendMessage(message) {
        assert.equal(open, true);
        events.push(message);
        return sendMessage(message);
      },
      getContexts:async()=>open ? [{contextType:'OFFSCREEN_DOCUMENT'}] : [],
      onInstalled:hook, onStartup:hook, onMessage:hook
    },
    alarms:{onAlarm:hook}, offscreen,
    action:{setBadgeText:async()=>{}, setBadgeBackgroundColor:async()=>{}},
    storage:{session:{get:async()=>({snapshot:structuredClone(snapshot)}),
      set:async data=>{snapshot=structuredClone(data.snapshot)}, remove:async()=>{snapshot=undefined}}}
  };
  return vm.runInNewContext(code + '\\n;({refresh,clearMarks})', {chrome});
}
(async () => {
  await new Promise(reached => {
    startWorker(() => {reached(); return new Promise(()=>{});}).refresh().catch(err=>{throw err});
  });
  assert.equal(open, true);
  assert.equal(snapshot?.pending,true);
  assert.equal(snapshot.waiting,undefined);
  const restarted = startWorker(async()=>({domestic:['a','b','d'],waiting:[]}));
  assert.equal(await restarted.clearMarks(snapshot.time),false);
  await restarted.refresh();
  assert.deepEqual(events, ['create','readLists','close','create','readLists','close']);
  assert.equal(open, false);
  assert.deepEqual(snapshot.fresh,['a','d']);
  assert.equal(snapshot.pending,undefined);
  await startWorker(async()=>({error:'login'})).refresh();
  assert.equal(snapshot.domestic,undefined);
  await restarted.refresh();
  assert.deepEqual(snapshot.fresh,[]);
  console.log('recovered');
})().catch(err=>{console.error(err);process.exitCode=1});
"""], cwd=EXT, check=True, timeout=10, stdout=subprocess.PIPE)
    assert run.stdout.strip() == b"recovered"
