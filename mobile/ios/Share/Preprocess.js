// 감독 12-05 밤 2: 사파리에서 공유할 때 **지금 보고 있는 화면**에서 값·통화·제목·대표 사진·JSON-LD 를 읽어 공유 확장에 넘긴다.
// 서버가 그 주소를 다시 받으면 값이 없는 화면(배송지·확인 화면)이 올 수 있다 — 사용자가 본 값이 먼저다. 못 읽으면 빈칸(지어내지 않음).
// 읽는 것은 이 다섯 칸뿐 · 쿠키·입력 칸·본문 전체는 넘기지 않는다. 테스트: tests/test_owner1205n_share_page.py (실제 아마존 화면 5개).
var KGPreprocess = function () {};
KGPreprocess.prototype = {
  read: function (doc) {
    var out = { url: String(doc.URL || ''), title: '', price: '', currency: '', image: '', jsonld: '' };
    function txt(el) { return el ? String(el.textContent || '').replace(/\s+/g, ' ').trim() : ''; }
    function attr(sel, name) { var el = doc.querySelector(sel); return el ? String(el.getAttribute(name) || '').trim() : ''; }
    function hasNum(s) { return /\d/.test(s || ''); }
    try {
      // 제목: 상품 제목 칸 → og:title → 문서 제목
      out.title = (txt(doc.querySelector('#productTitle')) || txt(doc.querySelector('#title')) || attr('meta[property="og:title"]', 'content') || String(doc.title || '')).slice(0, 300);
      // 값 ① 아마존 값 칸(폰·데스크톱) — 「지금 내는 값」 칸만(줄 그은 정가·할부·묶음 값 칸은 안 본다)
      var boxes = ['#corePrice_mobile_feature_div', '#corePrice_mobile', '#corePriceDisplay_mobile_feature_div', '#corePrice_feature_div',
                   '#corePriceDisplay_desktop_feature_div', '#apex_mobile_feature_div', '#apex_desktop', '#unifiedPrice_feature_div', '#newAccordionRow_0'];
      for (var i = 0; i < boxes.length && !out.price; i++) {
        var box = doc.querySelector(boxes[i]);
        if (!box) continue;
        var cands = box.querySelectorAll('.priceToPay .a-offscreen, .apexPriceToPay .a-offscreen, .a-price:not(.a-text-price) .a-offscreen');
        for (var j = 0; j < cands.length && !out.price; j++) { var t = txt(cands[j]); if (hasNum(t)) out.price = t; }
        if (!out.price) {
          var w = box.querySelector('.priceToPay, .apexPriceToPay, .a-price:not(.a-text-price)');
          var whole = w ? txt(w.querySelector('.a-price-whole')) : '', frac = w ? txt(w.querySelector('.a-price-fraction')) : '', sym = w ? txt(w.querySelector('.a-price-symbol')) : '';
          if (hasNum(whole)) out.price = sym + whole.replace(/[.,]$/, '') + (hasNum(frac) ? '.' + frac : '');
        }
      }
      // 값 ② 표준 표기(메타·microdata) — 어느 가게든
      if (!out.price) out.price = attr('meta[property="product:price:amount"]', 'content') || attr('meta[property="og:price:amount"]', 'content') ||
                                  attr('[itemprop="price"]', 'content') || txt(doc.querySelector('[itemprop="price"]'));
      out.currency = (attr('meta[property="product:price:currency"]', 'content') || attr('meta[property="og:price:currency"]', 'content') ||
                      attr('[itemprop="priceCurrency"]', 'content')).toUpperCase().slice(0, 3);
      out.price = String(out.price || '').slice(0, 40);
      // 대표 사진
      out.image = attr('meta[property="og:image"]', 'content') || attr('#landingImage', 'data-old-hires') || attr('#landingImage', 'src') || attr('#main-image', 'src');
      if (out.image.indexOf('http') !== 0) out.image = '';
      // JSON-LD(상품 값이 여기 있는 가게가 많다) — 12만 자까지
      var lds = doc.querySelectorAll('script[type="application/ld+json"]'), parts = [], n = 0;
      for (var k = 0; k < lds.length && n < 120000; k++) { var s = String(lds[k].textContent || '').trim(); if (s) { parts.push(s); n += s.length; } }
      out.jsonld = parts.join('\u001e').slice(0, 120000);
    } catch (e) { out.err = String(e).slice(0, 120); }
    return out;
  },
  run: function (args) { args.completionFunction(this.read(document)); }
};
var ExtensionPreprocessingJS = new KGPreprocess();
