// 공유 → 고가브릿지. 타오바오 复制链接 글·사파리 주소·쿠팡 링크를 그대로 서버(/seller/collect/share)에 넘긴다.
// 해석은 서버가 한다. 로그인은 본앱이 키체인 공유 그룹에 남긴 세션(쿠키/개인 토큰)을 쓴다.
import UIKit
import UniformTypeIdentifiers

final class ShareViewController: UIViewController {
    private let card = UIView(), thumb = UIImageView(), titleL = UILabel(), subL = UILabel(), spin = UIActivityIndicatorView(style: .medium)
    private let openB = UIButton(type: .system), closeB = UIButton(type: .system)
    private var openPath = "/seller/collect"

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = UIColor.black.withAlphaComponent(0.35)
        layout()
        guard Vault.loggedIn else { return show("고가브릿지 앱에서 먼저 로그인해 주세요", sub: "로그인한 뒤 다시 공유하면 바로 담깁니다.", ok: false) }
        collect { [weak self] text, url, title, page in self?.send(text: text, url: url, title: title, page: page) }
    }

    private func layout() {
        card.backgroundColor = UIColor(red: 0x1a / 255.0, green: 0x17 / 255.0, blue: 0x14 / 255.0, alpha: 1)
        card.layer.cornerRadius = 18; card.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(card)
        thumb.contentMode = .scaleAspectFill; thumb.clipsToBounds = true; thumb.layer.cornerRadius = 10
        thumb.backgroundColor = UIColor(white: 1, alpha: 0.06); thumb.translatesAutoresizingMaskIntoConstraints = false
        titleL.font = .systemFont(ofSize: 17, weight: .semibold); titleL.textColor = UIColor(red: 0.96, green: 0.94, blue: 0.89, alpha: 1); titleL.numberOfLines = 0   // 오너 11-25: 잘리지 않게(두 줄 말줄임 금지)
        titleL.text = "담는 중…"
        subL.font = .systemFont(ofSize: 13); subL.textColor = UIColor(white: 1, alpha: 0.7); subL.numberOfLines = 0
        openB.setTitle("앱에서 보기", for: .normal); openB.titleLabel?.font = .systemFont(ofSize: 16, weight: .bold)
        openB.tintColor = UIColor(red: 0.79, green: 0.64, blue: 0.29, alpha: 1); openB.isHidden = true
        openB.addTarget(self, action: #selector(openApp), for: .touchUpInside)
        closeB.setTitle("닫기", for: .normal); closeB.tintColor = UIColor(white: 1, alpha: 0.7)
        closeB.addTarget(self, action: #selector(done), for: .touchUpInside)
        spin.color = .white; spin.startAnimating()
        let text = UIStackView(arrangedSubviews: [titleL, subL]); text.axis = .vertical; text.spacing = 4
        let row = UIStackView(arrangedSubviews: [thumb, text, spin]); row.spacing = 12; row.alignment = .center
        let btns = UIStackView(arrangedSubviews: [closeB, openB]); btns.distribution = .fillEqually
        let col = UIStackView(arrangedSubviews: [row, btns]); col.axis = .vertical; col.spacing = 16
        col.translatesAutoresizingMaskIntoConstraints = false
        card.addSubview(col)
        // 카드 전체를 눌러도 그 상품 화면으로
        card.addGestureRecognizer(UITapGestureRecognizer(target: self, action: #selector(openApp)))
        NSLayoutConstraint.activate([
            card.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 16),
            card.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -16),
            card.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor, constant: -16),
            col.leadingAnchor.constraint(equalTo: card.leadingAnchor, constant: 16),
            col.trailingAnchor.constraint(equalTo: card.trailingAnchor, constant: -16),
            col.topAnchor.constraint(equalTo: card.topAnchor, constant: 16),
            col.bottomAnchor.constraint(equalTo: card.bottomAnchor, constant: -12),
            thumb.widthAnchor.constraint(equalToConstant: 56), thumb.heightAnchor.constraint(equalToConstant: 56),
        ])
    }

    private func show(_ title: String, sub: String, ok: Bool) {
        DispatchQueue.main.async {
            self.spin.stopAnimating(); self.spin.isHidden = true
            self.titleL.text = title; self.subL.text = sub
            self.openB.isHidden = !ok
            UINotificationFeedbackGenerator().notificationOccurred(ok ? .success : .warning)
        }
    }

    // 받은 것: 글자·URL·제목 (타오바오 复制链接 문장은 글자로 온다) + 사파리 화면에서 읽은 값(Preprocess.js — 값·통화·제목·사진·JSON-LD)
    private func collect(_ done: @escaping (String, String, String, [String: String]) -> Void) {
        var text = "", url = "", title = ""
        var page: [String: String] = [:]
        let lock = NSLock()
        let items = (extensionContext?.inputItems as? [NSExtensionItem]) ?? []
        title = items.first?.attributedContentText?.string ?? ""
        let g = DispatchGroup()
        for it in items {
            for p in it.attachments ?? [] {
                // 감독 12-05 밤 2: 사파리는 Preprocess.js 결과를 property-list 로 준다(다른 앱 공유엔 없다 — 그땐 예전 그대로)
                if p.hasItemConformingToTypeIdentifier(UTType.propertyList.identifier) {
                    g.enter()
                    p.loadItem(forTypeIdentifier: UTType.propertyList.identifier) { v, _ in
                        if let d = v as? NSDictionary, let r = d[NSExtensionJavaScriptPreprocessingResultsKey] as? [String: Any] {
                            lock.lock()
                            for (k, val) in r { if let sv = val as? String, !sv.isEmpty { page[k] = sv } }
                            lock.unlock()
                        }
                        g.leave()
                    }
                }
                if p.hasItemConformingToTypeIdentifier(UTType.url.identifier) {
                    g.enter()
                    p.loadItem(forTypeIdentifier: UTType.url.identifier) { v, _ in
                        if let u = v as? URL, url.isEmpty { url = u.absoluteString }
                        g.leave()
                    }
                } else if p.hasItemConformingToTypeIdentifier(UTType.plainText.identifier) {
                    g.enter()
                    p.loadItem(forTypeIdentifier: UTType.plainText.identifier) { v, _ in
                        if let s = v as? String { text += (text.isEmpty ? "" : "\n") + s }
                        g.leave()
                    }
                }
            }
        }
        g.notify(queue: .main) {
            // 사파리가 주소 첨부를 따로 안 줄 때가 있다 — 화면에서 읽은 주소를 쓴다
            if url.isEmpty, let pu = page["url"], pu.hasPrefix("http") { url = pu }
            if title.isEmpty, let pt = page["title"] { title = pt }
            done(text, url, title, page)
        }
    }

    private func send(text: String, url: String, title: String, page: [String: String]) {
        if text.isEmpty && url.isEmpty { return show("담을 내용이 없어요", sub: "상품 링크나 공유 글을 보내 주세요.", ok: false) }
        let item = ShareItem(text: text, url: url, title: title, ts: Date().timeIntervalSince1970, page: page.isEmpty ? nil : page)
        Collect.post(item) { [weak self] r in
            guard let self = self else { return }
            switch r {
            case .offline:
                // 중국 셀룰러 등으로 끊기면 폰에 보관 → 앱을 열 때 자동으로 다시 보낸다
                var keep = item; keep.page?["jsonld"] = nil      // 보관함(키체인)엔 긴 JSON-LD 를 두지 않는다 — 값·통화·제목·사진만
                guard Outbox.add(keep) else {
                    return self.show("담지 못했어요", sub: "잠시 뒤 다시 공유해 주세요.", ok: false)
                }
                self.show("담아 뒀어요", sub: "연결되면 보낼게요 — 고가브릿지 앱을 열면 자동으로 보냅니다.", ok: false)
                self.autoClose(1.6)
            case .auth:
                self.show("앱에서 먼저 로그인해 주세요", sub: "고가브릿지 앱을 한 번 열어 로그인하면 끝입니다.", ok: false)
            case .fail(let code):
                self.show("담지 못했어요 (\(code))", sub: "잠시 뒤 다시 공유해 주세요.", ok: false)
            case .ok(let data, let final), .rejected(let data, let final):
                // 오너 11-25 15:56 ④: 문구는 **서버가 담긴 그대로** 만든다(headline·sub) — 「수집 목록에 들어갔어요」를
                //   기본값으로 깔지 않는다(실패·빈 초안에도 그 말이 남았다). 주소만 담겼으면 다음 행동 버튼 하나.
                var name = ShareResponse.acceptanceMessage(data), sub = "", img: String?, icon: String?, next: String?
                var good = true
                if let p = Collect.itemPath(data, final) { self.openPath = p }
                if let d = data, let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] {
                    let obj = (j["item"] as? [String: Any]) ?? j
                    if let t = obj["title"] as? String, !t.isEmpty { sub = t }
                    img = (obj["thumb"] ?? obj["thumbnail"] ?? obj["image"]) as? String
                    if (j["ok"] as? Bool) == false { name = (j["error"] as? String) ?? "담지 못했어요"; sub = ""; good = false }
                    if (j["dup"] as? Bool) == true || (j["state"] as? String) == "dup" { name = "이미 담은 상품이에요 ✓" }
                    if let h = j["headline"] as? String, !h.isEmpty { name = h }
                    if let s2 = j["sub"] as? String, !s2.isEmpty { sub = s2 }
                    if let ic = j["source_icon"] as? String, !ic.isEmpty { icon = ic }
                    if let n = j["next_label"] as? String, !n.isEmpty { next = n }
                    if let np = j["next_path"] as? String, !np.isEmpty, next != nil { self.openPath = np }
                }
                self.show(name, sub: sub, ok: good)
                if let n = next { DispatchQueue.main.async { self.openB.setTitle(n, for: .normal) } }
                // 썸네일이 없으면 빈 상자 대신 소싱처 아이콘
                if let s = img ?? icon, let iu = URL(string: s, relativeTo: KG.base) {
                    URLSession.shared.dataTask(with: iu.absoluteURL) { d, _, _ in
                        if let d = d, let im = UIImage(data: d) { DispatchQueue.main.async { self.thumb.image = im } }
                    }.resume()
                } else {
                    DispatchQueue.main.async { self.thumb.image = UIImage(systemName: "shippingbox"); self.thumb.tintColor = UIColor(red: 0.79, green: 0.64, blue: 0.29, alpha: 1); self.thumb.contentMode = .center }
                }
                // 다 담겼으면 1초 뒤 저절로 닫혀 원래 앱으로 — 주소만 담겼으면 다음 행동을 고를 때까지 둔다
                if good && next == nil { self.autoClose(1.1) }
            }
        }
    }

    private func autoClose(_ s: Double) {
        DispatchQueue.main.asyncAfter(deadline: .now() + s) { [weak self] in self?.done() }
    }

    // 본앱의 그 상품 화면으로 (확장에서는 응답 사슬로 openURL 을 찾아 부른다)
    @objc private func openApp() {
        guard !openB.isHidden else { return }
        var c = URLComponents(); c.scheme = KG.scheme; c.host = "open"; c.queryItems = [URLQueryItem(name: "path", value: openPath)]
        if let u = c.url {
            // 확장에선 UIApplication.open 을 직접 못 부른다 → 응답 사슬에서 앱 객체를 찾아 런타임으로 부른다
            let sel = NSSelectorFromString("openURL:options:completionHandler:")
            var r: UIResponder? = self
            while let x = r {
                if x.responds(to: sel), let imp = x.method(for: sel) {
                    typealias OpenFn = @convention(c) (AnyObject, Selector, NSURL, NSDictionary, AnyObject?) -> Void
                    unsafeBitCast(imp, to: OpenFn.self)(x, sel, u as NSURL, NSDictionary(), nil)
                    break
                }
                r = x.next
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { self.done() }
    }
    private var finished = false
    @objc private func done() {
        DispatchQueue.main.async {
            guard !self.finished else { return }
            self.finished = true
            self.extensionContext?.completeRequest(returningItems: nil)
        }
    }
}
