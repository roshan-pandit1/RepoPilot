import AppKit
import WebKit

final class Probe: NSObject, WKNavigationDelegate {
    var view: WKWebView!
    var window: NSWindow!
    var stage = 0
    var done = false
    let job = ProcessInfo.processInfo.environment["RP_SYNTHETIC_JOB"] ?? ""

    func start() {
        guard UUID(uuidString: job) != nil else { print("INVALID_JOB"); exit(1) }
        NSApplication.shared.setActivationPolicy(.regular)
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 390, height: 812),
                          styleMask: [.titled], backing: .buffered, defer: false)
        view = WKWebView(frame: NSRect(x: 0, y: 0, width: 390, height: 812), configuration: config)
        window.contentView = view
        window.makeKeyAndOrderFront(nil)
        view.navigationDelegate = self
        view.load(URLRequest(url: URL(string: "http://localhost:13000/")!))
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        if url.host == "github.com" && stage == 1 {
            guard let state = URLComponents(url: url, resolvingAgainstBaseURL: false)?
                .queryItems?.first(where: { $0.name == "state" })?.value else {
                decisionHandler(.cancel); exit(1)
            }
            decisionHandler(.cancel)
            var callback = URLComponents(string: "http://localhost:13000/api/auth/callback")!
            callback.queryItems = [URLQueryItem(name: "state", value: state),
                                   URLQueryItem(name: "code", value: "phase1f-code-b")]
            stage = 2
            DispatchQueue.main.async { webView.load(URLRequest(url: callback.url!)) }
            return
        }
        decisionHandler(["localhost", "127.0.0.1"].contains(url.host ?? "") ? .allow : .cancel)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard webView.url?.path == "/" else { return }
        if stage == 0 {
            let js = "return (await fetch('/api/investigations/902/jobs/' + job)).status;"
            webView.callAsyncJavaScript(js, arguments: ["job": job], in: nil, in: .page) { result in
                guard case .success(let value) = result, (value as? Int) == 401 else {
                    print("UNAUTHENTICATED_DENIAL_FAILED=\(result)"); exit(1)
                }
                print("UNAUTHENTICATED_STATUS=401")
                self.stage = 1
                webView.load(URLRequest(url: URL(string: "http://localhost:13000/api/auth/start")!))
            }
        } else if stage == 2 {
            stage = 3
            let js = #"""
            const suffixes = ['', '/evidence', '/report', '/code-intelligence'];
            const statuses = [];
            for (const suffix of suffixes) {
              const response = await fetch('/api/investigations/902/jobs/' + job + suffix);
              const text = await response.text();
              if (![403, 404].includes(response.status) || text.includes('calculate_total'))
                throw Error('cross-tenant data was not denied');
              statuses.push(response.status);
            }
            return JSON.stringify(statuses);
            """#
            webView.callAsyncJavaScript(js, arguments: ["job": job], in: nil, in: .page) { result in
                guard case .success(let value) = result else { print("TENANT_DENIAL_FAILED"); exit(1) }
                print("TENANT_B_STATUSES=\(value)")
                self.done = true
                NSApp.terminate(nil)
            }
        }
    }
}

let probe = Probe()
DispatchQueue.main.async { probe.start() }
DispatchQueue.main.asyncAfter(deadline: .now() + 90) { if !probe.done { print("TIMEOUT"); exit(1) } }
NSApplication.shared.run()
