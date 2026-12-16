// kgp-pocard.js — 주문 카드 모드 (오너 브리프 2026-12-16 21:14 · 4)
//
// 하는 일: 고가브릿지 「결제 카드」 화면(/seller/po/…)에서 받은 값을 가게 결제 폼·배대지 신청서에 채우고,
//          결제 직전 화면의 상품·옵션·수량·합계를 카드와 견줘 다르면 알린다.
// 하지 않는 일: 결제·주문·제출 버튼을 누르지 않는다. 카드 번호·보안코드 칸은 건드리지 않는다.
// 규칙: 사이트별 분기 없음 — 칸은 autocomplete 속성과 라벨·이름으로만 알아본다(몰테일 신청서도 같은 길).
//       받은 값은 이 브라우저 안(chrome.storage.local)에만 30분 두고 지운다. 서버로 보내지 않는다.
(function (root) {
  "use strict";

  var KEY = "kgp_po_card";
  var TTL_MS = 30 * 60 * 1000;
  var DEFAULT_APP = "https://kohganepercentiii.com";

  // ── 칸 알아보기 ────────────────────────────────────────────────────────────────
  var AC = {
    "given-name": "first_name", "family-name": "last_name", "name": "full_name", "organization": "company",
    "address-line1": "address1", "street-address": "address1", "address-line2": "address2",
    "address-level2": "city", "address-level1": "province", "postal-code": "zip",
    "country": "country", "country-name": "country", "tel": "phone", "tel-national": "phone", "email": "email"
  };
  // 절대 안 건드리는 칸: 카드·비밀번호·쿠폰·검색
  var NEVER_AC = /^cc-|one-time-code|password|username/;
  var NEVER_LABEL = /card|카드|cvv|cvc|security\s*code|보안\s*코드|expir|유효\s*기간|비밀\s*번호|password|coupon|discount|gift|쿠폰|할인|promo|search|검색|newsletter/i;
  var NEVER_TYPE = { hidden: 1, password: 1, submit: 1, button: 1, checkbox: 1, radio: 1, file: 1, image: 1, reset: 1, search: 1 };
  // 라벨·이름 휴리스틱 — 위에서부터(좁은 것 먼저)
  var LABEL = [
    ["pccc", /개인\s*통관|통관\s*(고유)?\s*부호|통관\s*번호|customs\s*(id|code|clearance|number)|pccc|personal\s*customs/i],
    ["email", /e-?mail|이메일|메일\s*주소/i],
    ["first_name", /first\s*name|given\s*name|firstname/i],
    ["last_name", /last\s*name|family\s*name|surname|lastname/i],
    ["full_name", /full\s*name|받는\s*(분|사람)|받으시는\s*분|수령인|수취인|recipient|성명|^\s*이름|^\s*name\s*\*?\s*$/i],
    ["company", /company|organi[sz]ation|회사/i],
    ["address2", /address\s*(line)?\s*2|apartment|apt\b|suite|unit\b|상세\s*주소|나머지\s*주소/i],
    ["zip", /zip|postal|post\s*code|postcode|우편\s*번호/i],
    ["city", /city|town|suburb|도시|시\s*\/\s*군\s*\/\s*구/i],
    ["province", /state|province|region|prefecture|county|주\s*\/\s*도|시\s*\/\s*도/i],
    ["country", /country|국가|나라/i],
    ["phone", /phone|mobile|\btel\b|연락처|전화|휴대폰|핸드폰/i],
    ["address1", /address|street|주소/i]
  ];
  var COUNTRY = {
    KR: ["KR", "KOR", "South Korea", "Korea, Republic of", "Korea (South)", "Republic of Korea", "Korea", "대한민국", "한국"],
    US: ["US", "USA", "United States", "United States of America", "미국"],
    JP: ["JP", "JPN", "Japan", "일본"]
  };

  function norm(s) { return String(s == null ? "" : s).replace(/\s+/g, " ").trim(); }
  function low(s) { return norm(s).toLowerCase(); }

  function labelText(el, doc) {
    var parts = [];
    try {
      if (el.id) {
        var l = doc.querySelector('label[for="' + String(el.id).replace(/"/g, '\\"') + '"]');
        if (l) { parts.push(l.textContent); }
      }
      var wrap = el.closest ? el.closest("label") : null;
      if (wrap) { parts.push(wrap.textContent); }
      var lb = el.getAttribute("aria-labelledby");
      if (lb) {
        lb.split(/\s+/).forEach(function (id) { var n = doc.getElementById(id); if (n) { parts.push(n.textContent); } });
      }
    } catch (e) { /* 라벨을 못 읽어도 이름·id 로 본다 */ }
    parts.push(el.getAttribute("aria-label"), el.getAttribute("placeholder"), el.getAttribute("title"));
    var human = norm(parts.filter(Boolean).join(" "));
    // name·id 는 기계 이름이라 낱말로 풀어 본다: billing_address_1 · checkout[shipping_address][first_name]
    var mech = norm([el.getAttribute("name"), el.id].filter(Boolean).join(" ").replace(/[\[\]_\-.]+/g, " ")
      .replace(/([a-z])([A-Z])/g, "$1 $2").replace(/address\s*(\d)/i, "address $1"));
    return { human: human, mech: mech };
  }

  // 이 칸이 무엇인지: {kind, why} 또는 null(모름·안 건드림)
  function classify(el, doc) {
    var tag = (el.tagName || "").toLowerCase();
    if (tag !== "input" && tag !== "select" && tag !== "textarea") { return null; }
    var type = (el.getAttribute("type") || "text").toLowerCase();
    if (NEVER_TYPE[type]) { return null; }
    if (el.disabled || el.readOnly) { return null; }
    var ac = low(el.getAttribute("autocomplete"));
    var tokens = ac.split(" ").filter(function (t) { return t && t !== "shipping" && t !== "billing" && t.indexOf("section-") !== 0; });
    var last = tokens.length ? tokens[tokens.length - 1] : "";
    if (NEVER_AC.test(last)) { return null; }
    var lt = labelText(el, doc);
    if (NEVER_LABEL.test(lt.human) || NEVER_LABEL.test(lt.mech)) { return null; }
    if (AC[last]) { return { kind: AC[last], why: "autocomplete" }; }
    if (type === "email") { return { kind: "email", why: "type" }; }
    var i;
    for (i = 0; i < LABEL.length; i++) { if (lt.human && LABEL[i][1].test(lt.human)) { return { kind: LABEL[i][0], why: "label" }; } }
    for (i = 0; i < LABEL.length; i++) { if (lt.mech && LABEL[i][1].test(lt.mech)) { return { kind: LABEL[i][0], why: "name" }; } }
    if (type === "tel") { return { kind: "phone", why: "type" }; }
    return null;
  }

  function visible(el) {
    try {
      if (el.getClientRects && !el.getClientRects().length) { return false; }
      var cs = el.ownerDocument.defaultView.getComputedStyle(el);
      return cs.visibility !== "hidden" && cs.display !== "none";
    } catch (e) { return true; }
  }

  function setValue(el, v) {
    var win = el.ownerDocument.defaultView;
    var tag = el.tagName.toLowerCase();
    if (tag === "select") {
      var want = [String(v)];
      Object.keys(COUNTRY).forEach(function (k) {
        if (COUNTRY[k].some(function (a) { return low(a) === low(v); })) { want = COUNTRY[k]; }
      });
      var opts = Array.prototype.slice.call(el.options || []);
      var hit = null;
      want.some(function (w) {
        hit = opts.filter(function (o) { return low(o.value) === low(w) || low(o.textContent) === low(w); })[0] || null;
        return !!hit;
      });
      if (!hit) { return false; }
      if (el.value === hit.value) { return "same"; }
      el.value = hit.value;
    } else {
      if (el.value === String(v)) { return "same"; }
      var proto = tag === "textarea" ? win.HTMLTextAreaElement.prototype : win.HTMLInputElement.prototype;
      var d = Object.getOwnPropertyDescriptor(proto, "value");
      if (d && d.set) { d.set.call(el, String(v)); } else { el.value = String(v); }   // 프레임워크 폼도 값이 바뀐 줄 알게
    }
    el.dispatchEvent(new win.Event("input", { bubbles: true }));
    el.dispatchEvent(new win.Event("change", { bubbles: true }));
    return true;
  }

  // 카드 → 채울 값. mode: "shop"(가게 결제 폼) | "form"(배대지 신청서 — 받는 분)
  function valuesFor(card, mode) {
    var s = card.ship || {}, c = card.consignee || {}, v = {};
    if (mode === "form") {
      v = { full_name: c.name, phone: c.phone, zip: c.zip, address1: c.address1, address2: c.address2 };
    } else {
      v = {
        first_name: s.first_name, last_name: s.last_name, full_name: norm([s.first_name, s.last_name].filter(Boolean).join(" ")),
        company: s.company, address1: s.address1, address2: s.address2, city: s.city, province: s.province,
        zip: s.zip, country: s.country, phone: s.phone, email: card.email
      };
    }
    v.pccc = card.pccc;                                     // 통관부호 — 주문자 명의(카드에 적힌 그대로)
    Object.keys(v).forEach(function (k) { if (!norm(v[k])) { delete v[k]; } });
    return v;
  }

  // 채우기 — 누르는 것은 하나도 없다. 돌려주는 것: {filled:[kind], same:[kind], missing:[kind], nomatch:[kind]}
  function fill(doc, values) {
    var out = { filled: [], same: [], missing: [], nomatch: [] }, seen = {};
    var els = Array.prototype.slice.call(doc.querySelectorAll("input, select, textarea"));
    els.forEach(function (el) {
      var c = classify(el, doc);
      if (!c || !visible(el) || values[c.kind] == null) { return; }
      // 같은 종류 칸이 둘이면(배송지·청구지) 둘 다 채운다 — 청구지 「배송지와 같음」은 손대지 않는다(체크박스는 안 건드림)
      var r = setValue(el, values[c.kind]);
      seen[c.kind] = seen[c.kind] || r;
      if (r === true && out.filled.indexOf(c.kind) < 0) { out.filled.push(c.kind); }
      if (r === "same" && out.same.indexOf(c.kind) < 0 && out.filled.indexOf(c.kind) < 0) { out.same.push(c.kind); }
      if (r === false && out.nomatch.indexOf(c.kind) < 0) { out.nomatch.push(c.kind); }
    });
    // full_name 칸이 없고 성·이름 칸이 있으면 full_name 은 빠진 게 아니다(반대도 같다)
    var nameOk = seen.full_name || (seen.first_name && seen.last_name) || seen.first_name;
    Object.keys(values).forEach(function (k) {
      if (seen[k]) { return; }
      if ((k === "full_name" || k === "first_name" || k === "last_name") && nameOk) { return; }
      out.missing.push(k);
    });
    return out;
  }

  // ── 결제 직전 대조 ─────────────────────────────────────────────────────────────
  function pageText(doc) {
    var b = doc.body;
    return norm(b ? (b.innerText || b.textContent || "") : "");
  }
  function tokens(s) {
    return low(s).split(/[^0-9a-z가-힣]+/).filter(function (t) { return t.length >= 2; });
  }
  function amount(s) {
    var m = String(s || "").replace(/\s/g, "").match(/\d[\d.,]*/);
    if (!m) { return null; }
    var t = m[0].replace(/[.,]$/, "");
    var c = t.lastIndexOf(","), d = t.lastIndexOf(".");
    if (c >= 0 && d >= 0) { t = c > d ? t.replace(/\./g, "").replace(",", ".") : t.replace(/,/g, ""); }
    else if (c >= 0) { t = /,\d{3}$/.test(t) || (t.match(/,/g) || []).length > 1 ? t.replace(/,/g, "") : t.replace(",", "."); }
    else if (d >= 0 && (/\.\d{3}$/.test(t) && (t.match(/\./g) || []).length > 1)) { t = t.replace(/\./g, ""); }
    var n = parseFloat(t);
    return isFinite(n) ? n : null;
  }
  var TOTAL_RE = /(?:order\s*total|grand\s*total|total\s*(?:due|to\s*pay|amount)?|amount\s*due|합계|총\s*(?:결제|주문|상품)?\s*금액|최종\s*결제\s*금액|결제\s*(?:예정\s*)?금액)/i;
  var NOT_TOTAL_RE = /sub\s*total|subtotal|소계|상품\s*금액\s*합계|tax|shipping|배송비|세금|할인/i;

  function findTotal(doc) {
    var best = null;
    var els = Array.prototype.slice.call(doc.querySelectorAll("tr, li, dl, div, p, section, footer, tfoot, span, strong"));
    els.forEach(function (el) {
      var t = norm(el.textContent);
      if (t.length > 90 || !TOTAL_RE.test(t) || NOT_TOTAL_RE.test(t) || !visible(el)) { return; }
      var after = t.slice(t.search(TOTAL_RE)).replace(TOTAL_RE, "");
      var n = amount(after);
      if (n != null && (best == null || t.length < best.len)) { best = { value: n, len: t.length, text: t }; }
    });
    return best;
  }
  function findQty(doc) {
    var found = [];
    Array.prototype.slice.call(doc.querySelectorAll("input, select")).forEach(function (el) {
      var k = low([el.getAttribute("name"), el.id, el.getAttribute("aria-label")].filter(Boolean).join(" "));
      if (/quantity|qty|수량/.test(k) && /^\d+$/.test(norm(el.value)) && visible(el)) { found.push(parseInt(el.value, 10)); }
    });
    var t = pageText(doc), re = /(?:quantity|qty|수량)\s*[:：]?\s*(\d{1,3})\b/gi, m;
    while ((m = re.exec(t))) { found.push(parseInt(m[1], 10)); }
    return found;
  }
  function findCards(doc) {
    var t = pageText(doc), re = /(?:[•*·●∙]{2,}\s*|x{4,}\s*|ending\s*(?:in|with)\s*|끝\s*자리\s*)(\d{4})\b/gi, m, out = [];
    while ((m = re.exec(t))) { if (out.indexOf(m[1]) < 0) { out.push(m[1]); } }
    return out;
  }

  // 돌려주는 것: [{key, state: "ok"|"warn"|"unknown", card, page, msg}]
  function check(doc, card) {
    var ck = card.check || {}, text = low(pageText(doc)), rows = [];
    var nt = tokens(ck.name);
    if (nt.length) {
      var hit = nt.filter(function (t) { return text.indexOf(t) >= 0; }).length;
      rows.push({ key: "상품", card: ck.name, page: hit + "/" + nt.length + " 낱말",
        state: hit / nt.length >= 0.6 ? "ok" : "warn",
        msg: hit / nt.length >= 0.6 ? "" : "화면에서 카드의 상품 이름을 찾지 못했어요" });
    }
    var ot = tokens(ck.option);
    if (ot.length) {
      var oh = ot.filter(function (t) { return text.indexOf(t) >= 0; }).length;
      rows.push({ key: "옵션", card: ck.option, page: oh + "/" + ot.length + " 낱말",
        state: oh === ot.length ? "ok" : "warn", msg: oh === ot.length ? "" : "화면에 카드의 옵션이 다 보이지 않아요" });
    }
    var want = parseInt(ck.qty, 10) || 0, qs = findQty(doc);
    if (want) {
      rows.push(!qs.length ? { key: "수량", card: String(want), page: "", state: "unknown", msg: "화면에서 수량을 못 찾았어요 — 눈으로 확인" }
        : qs.indexOf(want) >= 0 && qs.every(function (q) { return q === want; })
          ? { key: "수량", card: String(want), page: String(want), state: "ok", msg: "" }
          : { key: "수량", card: String(want), page: qs.join(" · "), state: "warn", msg: "수량이 카드와 달라요" });
    }
    var ct = amount(ck.total), pt = findTotal(doc);
    if (ct != null) {
      if (!pt) { rows.push({ key: "합계", card: ck.total + " " + (ck.currency || ""), page: "", state: "unknown", msg: "화면에서 합계를 못 찾았어요 — 눈으로 확인" }); }
      else {
        var diff = pt.value - ct, tol = Math.max(0.5, ct * 0.01);
        rows.push({ key: "합계", card: ck.total + " " + (ck.currency || ""), page: String(pt.value),
          state: Math.abs(diff) <= tol ? "ok" : "warn",
          msg: Math.abs(diff) <= tol ? "" : (diff > 0 ? "화면 합계가 카드보다 커요" : "화면 합계가 카드보다 작아요") });
      }
    }
    var l4 = String(ck.card_last4 || "0603"), cards = findCards(doc);
    rows.push(cards.indexOf(l4) >= 0 ? { key: "카드", card: "끝자리 " + l4, page: "끝자리 " + l4, state: "ok", msg: "" }
      : cards.length ? { key: "카드", card: "끝자리 " + l4, page: "끝자리 " + cards.join(" · "), state: "warn", msg: "다른 카드가 골라져 있는 것 같아요" }
        : { key: "카드", card: "끝자리 " + l4, page: "", state: "unknown", msg: "화면에서 카드 끝자리를 못 찾았어요(결제 틀 안이면 안 보입니다)" });
    return rows;
  }

  // 통관부호 명의 = 주문자. 가게 폼의 이름 칸이 명의와 다르면 알린다.
  function pcccNote(doc, card) {
    if (!norm(card.pccc)) { return null; }
    var owner = norm(card.pccc_name).replace(/\s/g, "");
    if (!owner) { return { state: "unknown", msg: "통관부호 명의가 카드에 없어요 — 주문자 이름과 같은지 확인" }; }
    var names = [];
    Array.prototype.slice.call(doc.querySelectorAll("input")).forEach(function (el) {
      var c = classify(el, doc);
      if (c && c.kind === "full_name" && norm(el.value)) { names.push(norm(el.value).replace(/\s/g, "")); }
    });
    if (!names.length) { return { state: "unknown", msg: "통관부호는 주문자(" + card.pccc_name + ") 명의예요" }; }
    return names.indexOf(owner) >= 0 ? { state: "ok", msg: "통관부호 명의와 받는 분 이름이 같아요" }
      : { state: "warn", msg: "받는 분 이름이 통관부호 명의(" + card.pccc_name + ")와 달라요" };
  }

  function hostMatches(host, dom) {
    function core(h) {                                      // 앞머리(www·checkout…)는 떼되, 떼고도 점이 남을 때만
      var x = low(h), y = x.replace(/^(www|checkout|shop|store|secure|pay)\./, "");
      return y.indexOf(".") >= 0 ? y : x;
    }
    var a = core(host), b = core(dom);
    return !!a && !!b && (a === b || a.slice(-(b.length + 1)) === "." + b || b.slice(-(a.length + 1)) === "." + a);
  }

  // ── 받기(고가브릿지 화면) · 보여주기(가게·신청서 화면) ──────────────────────────
  function store() { return root.chrome && root.chrome.storage && root.chrome.storage.local; }
  function load(cb) {
    var st = store();
    if (!st) { cb(null); return; }
    st.get([KEY], function (o) {
      var rec = o && o[KEY];
      if (!rec || !rec.card || !rec.at || Date.now() - rec.at > TTL_MS) {
        if (rec) { st.remove([KEY], function () {}); }       // 30분이 지난 값은 지운다
        cb(null); return;
      }
      cb(rec);
    });
  }
  function appOrigin(cb) {
    var c = root.chrome;
    if (!c || !c.storage) { cb(DEFAULT_APP); return; }
    var done = function (o) { try { cb(new URL((o && o.serverUrl) || DEFAULT_APP).origin); } catch (e) { cb(DEFAULT_APP); } };
    if (c.storage.sync) { c.storage.sync.get(["serverUrl"], function (o) { if (o && o.serverUrl) { done(o); } else { c.storage.local.get(["serverUrl"], done); } }); }
    else { c.storage.local.get(["serverUrl"], done); }
  }

  function receive(win) {
    win.addEventListener("kgp-po-card", function () {
      var el = win.document.getElementById("kgp-po-card"), card = null;
      try { card = JSON.parse(el ? el.textContent : ""); } catch (e) { card = null; }
      if (!card || typeof card.dom !== "string" || !card.check || !store()) { return; }
      store().set((function () { var o = {}; o[KEY] = { card: card, at: Date.now() }; return o; })(), function () {
        win.dispatchEvent(new win.CustomEvent("kgp-po-card-ack"));
      });
    });
  }

  var KIND_KO = { first_name: "이름", last_name: "성", full_name: "받는 분", company: "회사", address1: "주소", address2: "상세주소",
    city: "도시", province: "주/도", zip: "우편번호", country: "나라", phone: "전화", email: "이메일", pccc: "통관부호" };
  function names(list) { return list.map(function (k) { return KIND_KO[k] || k; }).join(" · "); }

  function panel(win, rec) {
    var doc = win.document, card = rec.card;
    if (doc.getElementById("kgp-po-host")) { return; }
    var onShop = hostMatches(win.location.hostname, card.dom);
    var host = doc.createElement("div");
    host.id = "kgp-po-host";
    host.style.cssText = "all:initial;position:fixed;top:12px;right:12px;z-index:2147483647;";
    var sh = host.attachShadow({ mode: "open" });
    sh.innerHTML = "<style>" +
      ".b{font:600 13px/1.2 -apple-system,'Pretendard',sans-serif;background:#1A1714;color:#F5EFE3;border:1px solid #C9A24B;border-radius:999px;padding:10px 14px;cursor:pointer}" +
      ".p{font:13px/1.45 -apple-system,'Pretendard',sans-serif;background:#FBF8F1;color:#1A1714;border:1px solid #E6DECB;border-radius:14px;box-shadow:0 8px 30px rgba(26,23,20,.18);width:300px;max-width:86vw;padding:14px}" +
      ".h{font:700 14px/1.3 'Noto Serif KR',serif;margin:0 0 2px}.s{color:#8A8275;font-size:12px;margin:0 0 10px}" +
      ".r{display:flex;justify-content:space-between;gap:8px;padding:5px 0;border-top:1px solid #E6DECB}.k{color:#8A8275;white-space:nowrap}" +
      ".ok{color:#119A8E}.warn{color:#B4541A;font-weight:700}.unknown{color:#8A8275}" +
      ".m{font-size:12px;margin:2px 0 0}.a{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}" +
      "button.x{font:600 12px/1 -apple-system,'Pretendard',sans-serif;border-radius:999px;padding:9px 12px;min-height:36px;cursor:pointer;border:1px solid #1A1714;background:#1A1714;color:#F5EFE3}" +
      "button.g{background:transparent;color:#1A1714;border-color:#E6DECB}.n{font-size:12px;color:#3A352E;margin-top:10px;border-top:1px solid #E6DECB;padding-top:8px}" +
      "</style><button class='b' part='badge'>주문 카드</button><div class='p' hidden></div>";
    var badge = sh.querySelector(".b"), box = sh.querySelector(".p");
    var last = "";

    function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
    function render() {
      var rows = check(doc, card), pn = pcccNote(doc, card);
      var word = { ok: "맞음", warn: "다름", unknown: "확인 못 함" };
      var html = "<p class='h'>주문 카드" + (card.ref ? " · " + esc(card.ref) : "") + "</p>" +
        "<p class='s'>" + esc(card.dom) + (card.route === "fwd" ? " · 배대지 경유" : " · 한국 직배송") + "</p>";
      if (!onShop) { html += "<p class='m warn'>이 화면 주소가 카드의 가게와 달라요 — 맞는 화면인지 확인하세요.</p>"; }
      rows.forEach(function (r) {
        html += "<div class='r'><span class='k'>" + esc(r.key) + " · " + esc(r.card) + "</span><span class='" + r.state + "'>" + word[r.state] +
          (r.page && r.state === "warn" ? " (" + esc(r.page) + ")" : "") + "</span></div>" + (r.msg ? "<p class='m " + r.state + "'>" + esc(r.msg) + "</p>" : "");
      });
      if (pn) { html += "<p class='m " + pn.state + "'>" + esc(pn.msg) + "</p>"; }
      html += "<div class='a'><button class='x' data-do='shop'>배송지 채우기</button>" +
        (card.consignee && Object.keys(card.consignee).length ? "<button class='x g' data-do='form'>신청서 채우기(받는 분)</button>" : "") +
        "<button class='x g' data-do='again'>다시 견주기</button><button class='x g' data-do='close'>카드 지우기</button></div>" +
        (last ? "<p class='m'>" + esc(last) + "</p>" : "") +
        "<p class='n'>결제 버튼은 직접 누르세요 — 확장은 누르지 않습니다. 카드 번호 칸도 건드리지 않습니다.</p>";
      box.innerHTML = html;
    }
    function act(what) {
      if (what === "close") { if (store()) { store().remove([KEY], function () {}); } host.remove(); return; }
      if (what === "shop" || what === "form") {
        var r = fill(doc, valuesFor(card, what));
        last = (r.filled.length ? "채움: " + names(r.filled) : "새로 채운 칸 없음") +
          (r.same.length ? " / 이미 같음: " + names(r.same) : "") +
          (r.nomatch.length ? " / 고를 값 없음: " + names(r.nomatch) : "") +
          (r.missing.length ? " / 칸을 못 찾음: " + names(r.missing) + " — 고가브릿지 화면에서 복사해 주세요" : "");
      }
      render();
    }
    badge.addEventListener("click", function () { box.hidden = !box.hidden; if (!box.hidden) { render(); } });
    box.addEventListener("click", function (e) {
      var b = e.target && e.target.closest ? e.target.closest("button[data-do]") : null;
      if (b) { act(b.getAttribute("data-do")); }
    });
    (doc.documentElement || doc.body).appendChild(host);
    if (onShop) { box.hidden = false; render(); }             // 가게 화면이면 펼쳐서, 다른 화면이면 배지로만
    return host;
  }

  function boot(win) {
    if (!win || !win.document || win.top !== win) { return; }  // 틀(iframe) 안에서는 돌지 않는다
    if (!/^https?:$/.test(win.location.protocol)) { return; }
    appOrigin(function (origin) {
      if (win.location.origin === origin) {
        if (/^\/seller\/po\//.test(win.location.pathname)) { receive(win); }
        return;                                                // 고가브릿지 화면에는 패널을 띄우지 않는다
      }
      load(function (rec) { if (rec) { panel(win, rec); } });
    });
  }

  root.KGP_PO = { classify: classify, fill: fill, valuesFor: valuesFor, check: check, pcccNote: pcccNote, amount: amount,
    hostMatches: hostMatches, findTotal: findTotal, boot: boot, KEY: KEY, TTL_MS: TTL_MS };
  if (root.chrome && root.chrome.storage && root.document) { boot(root); }
})(typeof globalThis !== "undefined" ? globalThis : this);
