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
        let script = "window.__rpProgress=[];new MutationObserver(()=>{const t=document.querySelector('#code-search')?.innerText||'';for(const x of ['Starting…','Queued','Indexing'])if(t.includes(x)&&!window.__rpProgress.includes(x))window.__rpProgress.push(x)}).observe(document,{subtree:true,childList:true,characterData:true});window.__rpErrors=0;window.__rpFailedFetch=[];window.__rpPosts=[];window.addEventListener('error',()=>window.__rpErrors++);const old=window.fetch;window.fetch=async(...a)=>{try{const r=await old(...a);if(!r.ok)window.__rpFailedFetch.push({status:r.status,path:new URL(r.url).pathname});if((a[1]?.method||'GET').toUpperCase()==='POST')window.__rpPosts.push({status:r.status,path:new URL(r.url).pathname});return r}catch(e){window.__rpFailedFetch.push({status:0,path:new URL(a[0],location.href).pathname,kind:e.name});throw e}};"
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
        const button=name=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===name);
        const expected='fixture-user/fixture-repository';
        await wait(()=>document.querySelector('#github-account summary'),'signed-in account');
        if(stage===0){
          const current=await fetch('/api/dashboard',{cache:'no-store'});if(!current.ok)throw Error('repository history unavailable');
          if((await current.json()).some(x=>x.id==='902'))throw Error('repository already connected; refusing duplicate index setup');
          const summary=await wait(()=>document.querySelector('#github-account summary'),'account');summary.click();
          (await wait(()=>button('Find installations'),'find installations')).click();
          (await wait(()=>button('Verify fixture-user'),'verify installation')).click();
          const row=await wait(()=>[...document.querySelectorAll('li')].find(x=>x.innerText.includes(expected)),'available repository');
          const connect=[...row.querySelectorAll('button')].find(x=>x.textContent.trim()==='Connect');if(!connect)throw Error('connect absent');connect.click();
          await wait(()=>row.innerText.includes('Connected'),'repository connected',150);
        }
        const toggle=await wait(()=>{const b=document.querySelector('button[aria-label="Open repository list"]');return b&&!b.disabled&&b},'repo selector enabled');toggle.click();
        (await wait(()=>[...document.querySelectorAll('[role="option"]')].find(x=>x.innerText.includes(expected)),'repo option')).click();
        await wait(()=>document.querySelector('#code-search')?.innerText.includes(expected),'selected repo');
        if(stage===0){
          const start=await wait(()=>{const b=button('Index repository');return b&&!b.disabled&&b},'index action');start.click();
          await wait(()=>document.querySelector('#code-search')?.innerText.includes('e14828d146dcc8debd0509628d1d74abed04b9ac'),'index completed',250);
          const posts=window.__rpPosts.filter(x=>x.path==='/api/code/902/index');if(posts.length!==1||posts[0].status!==202)throw Error('unexpected index submission count');
        }else await wait(()=>document.querySelector('#code-search')?.innerText.includes('e14828d146dcc8debd0509628d1d74abed04b9ac'),'persisted index',150);
        return JSON.stringify({stage,repository:expected,indexed:true,progress:window.__rpProgress,posts:window.__rpPosts,viewport:[innerWidth,innerHeight],errors:window.__rpErrors,failedFetch:window.__rpFailedFetch});
        """#
        webView.callAsyncJavaScript(js,arguments:["stage":stage],in:nil,in:.page) { result in
            switch result {
            case .success(let value):
                print("BROWSER_STAGE_\(self.stage)=\(value ?? "nil")")
                if self.stage == 0 { self.stage=1; webView.reload() }
                else {
                    webView.takeSnapshot(with:nil) { image, _ in
                        if let data=image?.tiffRepresentation, let bitmap=NSBitmapImageRep(data:data), let png=bitmap.representation(using:.png,properties:[:]) {
                            let target=URL(fileURLWithPath:ProcessInfo.processInfo.environment["RP_BROWSER_SCREENSHOT"] ?? (NSTemporaryDirectory() + "repopilot-index.png"))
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
