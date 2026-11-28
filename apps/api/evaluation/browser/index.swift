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
        let script = "window.__rpLoadingSeen=false;new MutationObserver(()=>{if(document.body?.innerText.includes('Loading'))window.__rpLoadingSeen=true}).observe(document,{subtree:true,childList:true,characterData:true});window.__rpErrors=0;window.__rpConsoleErrors=0;const ce=console.error;console.error=function(...x){window.__rpConsoleErrors++;return ce.apply(console,x)};window.__rpFailedFetch=[];window.__rpPosts=[];window.addEventListener('error',()=>window.__rpErrors++);const old=window.fetch;window.fetch=async(...a)=>{try{const r=await old(...a);if(!r.ok)window.__rpFailedFetch.push({status:r.status,path:new URL(r.url).pathname});if((a[1]?.method||'GET').toUpperCase()==='POST')window.__rpPosts.push({status:r.status,path:new URL(r.url).pathname});return r}catch(e){window.__rpFailedFetch.push({status:0,path:new URL(a[0],location.href).pathname,kind:e.name});throw e}};"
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
        const wait=async(f,label)=>{for(let i=0;i<100;i++){const x=f();if(x)return x;await new Promise(r=>setTimeout(r,150));}throw Error('timeout '+label)};
        const history=()=>document.querySelector('section[aria-label="Investigation history"]');
        const select=await wait(()=>history()?.querySelector('select'),'history filter');
        await wait(()=>history()?.querySelector('button[aria-label^="Open investigation for issue 2,"]'),'initial history');
        select.value='failed';select.dispatchEvent(new Event('change',{bubbles:true}));
        await wait(()=>history().innerText.includes('No investigations found for this selection.'),'filtered empty state');
        select.value='completed';select.dispatchEvent(new Event('change',{bubbles:true}));
        await wait(()=>history()?.querySelector('button[aria-label^="Open investigation for issue 2,"]'),'completed filter');
        const input=document.querySelector('input[placeholder="e.g. 1"]');Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,'0');input.dispatchEvent(new Event('input',{bubbles:true}));
        [...document.querySelectorAll('button')].find(b=>b.textContent.trim()==='Load issue').click();
        await wait(()=>document.body.innerText.includes('Enter a valid GitHub issue number'),'invalid issue error');
        await wait(()=>document.body.innerText.includes('e14828d146dcc8debd0509628d1d74abed04b9ac'),'published index');
        const indexVisible=document.body.innerText.includes('Indexed files');
        const csrf=await fetch('/api/auth/logout',{method:'POST'});if(csrf.status!==403)throw Error('missing CSRF returned '+csrf.status);
        return JSON.stringify({filteredEmpty:true,completedFilter:true,indexVisible,loadingSeen:window.__rpLoadingSeen,invalidIssueError:true,missingCsrf:csrf.status,consoleErrors:window.__rpConsoleErrors,pageErrors:window.__rpErrors,viewport:[innerWidth,innerHeight]});
        """#
        webView.callAsyncJavaScript(js,arguments:["stage":stage],in:nil,in:.page) { result in
            switch result {
            case .success(let value):
                print("BROWSER_STAGE_\(self.stage)=\(value ?? "nil")")
                if self.stage == -1 { self.stage=1; webView.reload() }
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
