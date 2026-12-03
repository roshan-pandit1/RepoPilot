// Isolated synthetic browser qualification. OAuth redirection is intercepted;
// no request is sent to GitHub. The synthetic commit is not a Git object.
import AppKit
import WebKit

final class Probe: NSObject, WKNavigationDelegate {
    var view: WKWebView!
    var window: NSWindow!
    var started = false
    var completed = false
    var stage = 0
    let origin = ProcessInfo.processInfo.environment["RP_PHASE4A2_WEB_ORIGIN"]!
    let expectError = ["error-response", "malformed-response"].contains(
        ProcessInfo.processInfo.environment["RP_PHASE4A2_CONTROLLED_SCENARIO"] ?? "success")

    func start() {
        NSApplication.shared.setActivationPolicy(.regular)
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        let script = "window.__rpErrors=0;window.__rpPosts=[];window.addEventListener('error',()=>window.__rpErrors++);const f=window.fetch;window.fetch=async(...a)=>{const r=await f(...a);if((a[1]?.method||'GET').toUpperCase()==='POST'){let body=null;try{body=await r.clone().json()}catch{}window.__rpPosts.push({status:r.status,path:new URL(r.url).pathname,body})};return r};"
        config.userContentController.addUserScript(WKUserScript(source: script, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 390, height: 812), styleMask: [.titled], backing: .buffered, defer: false)
        view = WKWebView(frame: NSRect(x: 0, y: 0, width: 390, height: 812), configuration: config)
        window.contentView = view
        window.makeKeyAndOrderFront(nil)
        view.navigationDelegate = self
        view.load(URLRequest(url: URL(string: origin + "/api/auth/start")!))
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        if url.host == "github.com", !started {
            started = true
            guard let state = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first(where: { $0.name == "state" })?.value else { decisionHandler(.cancel); exit(1) }
            decisionHandler(.cancel)
            var callback = URLComponents(string: origin + "/api/auth/callback")!
            callback.queryItems = [URLQueryItem(name: "state", value: state), URLQueryItem(name: "code", value: "phase1f-code-a")]
            DispatchQueue.main.async { webView.load(URLRequest(url: callback.url!)) }
            return
        }
        guard url.host == "127.0.0.1" || url.host == "localhost" else { decisionHandler(.cancel); return }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard started, webView.url?.path == "/" else { return }
        let js = #"""
        const wait=async(f,label,limit=300)=>{for(let i=0;i<limit;i++){const v=f();if(v)return v;await new Promise(r=>setTimeout(r,200));}throw Error('timeout '+label)};
        const button=name=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===name);
        const expected='synthetic/report-fixture';
        await wait(()=>document.querySelector('#github-account summary'),'account');
        if(stage===0){
          document.querySelector('#github-account summary').click();
          (await wait(()=>button('Find installations'),'installations')).click();
          (await wait(()=>button('Verify fixture-user'),'installation')).click();
          const row=await wait(()=>[...document.querySelectorAll('li')].find(x=>x.innerText.includes(expected)),'available repository');
          const connect=[...row.querySelectorAll('button')].find(x=>x.textContent.trim()==='Connect');if(!connect)throw Error('connect absent');connect.click();
          await wait(()=>row.innerText.includes('Connected'),'connected');
        }
        const toggle=await wait(()=>{const x=document.querySelector('button[aria-label="Open repository list"]');return x&&!x.disabled&&x},'repository list');toggle.click();
        (await wait(()=>[...document.querySelectorAll('[role="option"]')].find(x=>x.innerText.includes(expected)),'repository option')).click();
        await wait(()=>document.querySelector('#code-search')?.innerText.includes(expected),'repository selected');
        if(stage===0){
          (await wait(()=>{const b=button('Index repository');return b&&!b.disabled&&b},'index')).click();
          await wait(()=>document.querySelector('#code-search')?.innerText.includes('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'),'index complete',450);
          const input=await wait(()=>document.querySelector('input[placeholder="e.g. 1"]'),'issue input');
          Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,'5');input.dispatchEvent(new Event('input',{bubbles:true}));
          (await wait(()=>button('Load issue'),'load issue')).click();
          await wait(()=>document.querySelector('section[aria-label="Issue context"]'),'issue');
          (await wait(()=>{const b=button('Investigate issue');return b&&!b.disabled&&b},'investigate')).click();
          await wait(()=>document.querySelector('section[aria-label="Retrieved code evidence"]'),'evidence',450);
          (await wait(()=>{const b=button('Prepare held request');return b&&!b.disabled&&b},'prepare held')).click();
          await wait(()=>document.querySelector('section[aria-label="Report status"]')?.innerText.includes('awaiting approval'),'held report',450);
          await wait(()=>document.querySelector('[aria-label="Controlled request review"]')?.innerText.includes('Approval must be recorded separately'),'request review');
          (await wait(()=>{const b=button('Release approved controlled request');return b&&!b.disabled&&b},'release control')).click();
          await wait(()=>[...document.querySelectorAll('[role="alert"]')].some(e=>e.innerText.includes('Approval is not available')),'unapproved release',100);
          const p=window.__rpPosts;
          if(p.filter(x=>x.path==='/api/code/902/index'&&x.status===202).length!==1)throw Error('index submissions');
          if(p.filter(x=>x.path==='/api/investigations/902/issues/5'&&x.status===202).length!==1)throw Error('investigation submissions');
        }else{
          const open=await wait(()=>document.querySelector('button[aria-label^="Open investigation for issue 5,"]'),'history');open.click();
          if(stage===1){
            await wait(()=>document.querySelector('section[aria-label="Report status"]')?.innerText.includes('awaiting approval'),'held report',450);
            (await wait(()=>{const b=button('Review held request');return b&&!b.disabled&&b},'review held')).click();
            await wait(()=>document.querySelector('[aria-label="Controlled request review"]'),'request review');
            await new Promise(r=>setTimeout(r,5000));
            (await wait(()=>{const b=button('Release approved controlled request');return b&&!b.disabled&&b},'release approved')).click();
            await wait(()=>document.querySelector('section[aria-label="Investigation report"]'),'completed report',450);
          } else await wait(()=>document.querySelector('section[aria-label="Investigation report"]'),'reopened report',450);
        }
        const text=document.body.innerText;
        if(stage!==0&&(!text.includes('src/tasks.py')||!text.includes('process_sync')))throw Error('evidence mismatch');
        if(expectError){if(!text.includes('The report response was invalid.')||text.includes('CONTROLLED TEST RESPONSE'))throw Error('provider error display missing')}
        else if(stage===2&&(!text.includes('CONTROLLED TEST RESPONSE')||!text.includes('no model inference')))throw Error('controlled label missing');
        return JSON.stringify({stage,evidence:true,controlled:!expectError,providerError:expectError,errors:window.__rpErrors,posts:window.__rpPosts.map(({status,path})=>({status,path})),viewport:[innerWidth,innerHeight]});
        """#
        webView.callAsyncJavaScript(js, arguments: ["stage": stage, "expectError": expectError], in: nil, in: .page) { result in
            switch result {
            case .success(let value):
                print("BROWSER_STAGE_\(self.stage)=\(value ?? "nil")")
                if self.stage == 0, let marker = ProcessInfo.processInfo.environment["RP_PHASE4A5_UI_READY"] {
                    try? Data("ready".utf8).write(to: URL(fileURLWithPath: marker))
                }
                if self.stage < 2 { self.stage += 1; webView.reload() }
                else { self.completed = true; print("BROWSER_SUCCEEDED"); NSApp.terminate(nil) }
            case .failure(let error):
                print("BROWSER_FAILURE=\((error as NSError).userInfo["WKJavaScriptExceptionMessage"] ?? "javascript error")")
                exit(1)
            }
        }
    }
}

let probe = Probe()
DispatchQueue.main.async { probe.start() }
DispatchQueue.main.asyncAfter(deadline: .now() + 240) { if !probe.completed { print("BROWSER_TIMEOUT"); exit(1) } }
NSApplication.shared.run()
