import AppKit
import WebKit

final class Probe: NSObject, WKNavigationDelegate {
    var view: WKWebView!
    var window: NSWindow!
    var stage = 0
    var started = false
    var done = false
    var blockedExternal = 0
    func start() {
        NSApplication.shared.setActivationPolicy(.regular)
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        let script = "window.__rpErrors=0;window.__rpFailedFetch=[];window.__rpPosts=[];window.addEventListener('error',()=>window.__rpErrors++);const old=window.fetch;window.fetch=async(...a)=>{try{const r=await old(...a);if(!r.ok)window.__rpFailedFetch.push({status:r.status,path:new URL(r.url).pathname});if((a[1]?.method||'GET').toUpperCase()==='POST')window.__rpPosts.push({status:r.status,path:new URL(r.url).pathname});return r}catch(e){window.__rpFailedFetch.push({status:0,path:new URL(a[0],location.href).pathname,kind:e.name});throw e}};"
        config.userContentController.addUserScript(WKUserScript(source: script, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        window = NSWindow(contentRect: NSRect(x:0,y:0,width:390,height:812), styleMask:[.titled], backing:.buffered,defer:false)
        view = WKWebView(frame: NSRect(x:0,y:0,width:390,height:812), configuration:config)
        window.contentView = view
        window.makeKeyAndOrderFront(nil)
        view.navigationDelegate = self
        view.load(URLRequest(url:URL(string:"http://localhost:13000/api/auth/start")!))
    }
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy)->Void) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        print("BROWSER_NAV host=\(url.host ?? "none") path=\(url.path)")
        if url.host == "github.com", !started {
            started = true
            let parts = URLComponents(url:url,resolvingAgainstBaseURL:false)
            guard let state = parts?.queryItems?.first(where:{$0.name == "state"})?.value else { print("BROWSER_AUTH_STATE_MISSING"); decisionHandler(.cancel); exit(1) }
            decisionHandler(.cancel)
            var callback = URLComponents(string:"http://localhost:13000/api/auth/callback")!
            callback.queryItems = [URLQueryItem(name:"state",value:state), URLQueryItem(name:"code",value:"phase1f-code-a")]
            DispatchQueue.main.async { webView.load(URLRequest(url:callback.url!)) }
            return
        }
        guard ["localhost","127.0.0.1"].contains(url.host ?? "") else { blockedExternal += 1; decisionHandler(.cancel); return }
        decisionHandler(.allow)
    }
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        print("BROWSER_FINISH path=\(webView.url?.path ?? "none") started=\(started)")
        guard started, webView.url?.path == "/" else { return }
        let js = #"""
        const wait=async(f,label,limit=180)=>{for(let i=0;i<limit;i++){const v=f();if(v)return v;await new Promise(r=>setTimeout(r,200));}throw Error('timeout '+label);};
        const text=()=>document.body.innerText;
        const button=name=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===name);
        const open=()=>document.querySelector('button[aria-label^="Open investigation for issue 2,"]');
        await wait(()=>document.querySelector('#repository-selector')?.value.includes('fixture-user/fixture-repository'),'repository');
        if(stage===0){
          const h=await fetch('/api/investigations/902/history?limit=20&offset=0',{cache:'no-store'});
          if(!h.ok)throw Error('cannot establish prior history');
          const history=await h.json();if(history.items.some(x=>x.issue_number===2))throw Error('issue 2 already has a job; refusing duplicate');
          const input=await wait(()=>document.querySelector('input[placeholder="e.g. 1"]'),'issue input');
          Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,'2');input.dispatchEvent(new Event('input',{bubbles:true}));
          await wait(()=>button('Load issue'),'load issue');button('Load issue').click();
          await wait(()=>document.querySelector('section[aria-label="Issue context"]'),'issue context');
          const submit=await wait(()=>button('Investigate issue')&&!button('Investigate issue').disabled&&button('Investigate issue'),'submit');submit.click();
          await wait(()=>document.querySelector('section[aria-label="Retrieved code evidence"]'),'evidence',250);
          await wait(()=>button('Generate report'),'report action',100);button('Generate report').click();
          await wait(()=>document.querySelector('section[aria-label="Investigation report"]'),'report',250);
        } else {
          await wait(open,'history for issue 2');open().click();
          await wait(()=>document.querySelector('section[aria-label="Retrieved code evidence"]'),'reopened evidence');
          await wait(()=>document.querySelector('section[aria-label="Investigation report"]'),'reopened report');
        }
        if(!text().includes('src/ledger.py')||!text().includes('calculate_total')||!text().includes('deterministic-v1'))throw Error('evidence or report mismatch');
        const citation=[...document.querySelectorAll('a')].find(a=>a.textContent.includes('View source'));
        if(!citation?.href.includes('/blob/e14828d146dcc8debd0509628d1d74abed04b9ac/src/ledger.py#L1-L2'))throw Error('citation mismatch');
        const analyze=await wait(()=>button('Analyze existing evidence'),'CIE button');analyze.click();
        await wait(()=>text().includes('Uncertainty: high')||text().includes('Insufficient matching evidence'),'CIE result');
        const selector=document.querySelector('section[aria-label="Investigation history"] select');
        if(!selector)throw Error('status filter absent');selector.value='completed';selector.dispatchEvent(new Event('change',{bubbles:true}));
        const copy=button('Copy path');if(!copy)throw Error('copy absent');copy.focus();const focused=document.activeElement===copy;copy.click();
        if(stage===0){const submissions=window.__rpPosts.filter(x=>x.path==='/api/investigations/902/issues/2');
          const reports=window.__rpPosts.filter(x=>/\/api\/investigations\/902\/jobs\/[^/]+\/report$/.test(x.path));
          if(submissions.length!==1||submissions[0].status!==202||reports.length!==1||reports[0].status!==202)throw Error('unexpected POST count');}
        return JSON.stringify({stage,repository:true,evidence:true,report:true,cie:true,citation:true,filter:true,focused,viewport:[innerWidth,innerHeight],posts:window.__rpPosts,errors:window.__rpErrors,failedFetch:window.__rpFailedFetch});
        """#
        webView.callAsyncJavaScript(js,arguments:["stage":stage],in:nil,in:.page) { result in
            switch result {
            case .success(let value):
                print("BROWSER_STAGE_\(self.stage)=\(value ?? "nil")")
                if self.stage == 0 { self.stage=1; webView.reload() }
                else {
                    webView.takeSnapshot(with:nil) { image, _ in
                        if let data=image?.tiffRepresentation, let bitmap=NSBitmapImageRep(data:data), let png=bitmap.representation(using:.png,properties:[:]) {
                            let target=URL(fileURLWithPath:ProcessInfo.processInfo.environment["RP_BROWSER_SCREENSHOT"] ?? (NSTemporaryDirectory() + "repopilot-investigation.png"))
                            do { try png.write(to:target,options:.withoutOverwriting); print("BROWSER_SCREENSHOT_SAVED") } catch { print("BROWSER_SCREENSHOT_FAILED") }
                        } else { print("BROWSER_SCREENSHOT_FAILED") }
                        self.done=true; print("BROWSER_BLOCKED_EXTERNAL=\(self.blockedExternal)"); NSApp.terminate(nil)
                    }
                }
            case .failure(let error): print("BROWSER_FAILURE=\((error as NSError).userInfo["WKJavaScriptExceptionMessage"] ?? "javascript error")"); exit(1)
            }
        }
    }
    func webView(_ webView:WKWebView,didFailProvisionalNavigation navigation:WKNavigation!,withError error:Error){ print("BROWSER_NAVIGATION_FAILED code=\((error as NSError).code) started=\(started)"); if !started {exit(1)} }
}
let probe=Probe()
DispatchQueue.main.async {probe.start()}
DispatchQueue.main.asyncAfter(deadline:.now()+150) {if !probe.done {print("BROWSER_TIMEOUT");exit(1)}}
NSApplication.shared.run()
