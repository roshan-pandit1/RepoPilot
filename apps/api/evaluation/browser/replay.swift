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
        let loss = #"""
        window.__rpReplayKeys=[];window.__rpLostResponse=false;
        const underlying=window.fetch;
        window.fetch=async(...args)=>{const response=await underlying(...args);const method=(args[1]?.method||'GET').toUpperCase();
          const path=new URL(args[0],location.href).pathname;
          if(method==='POST'&&path==='/api/investigations/902/issues/3'){
            window.__rpReplayKeys.push(args[1]?.headers?.['Idempotency-Key']||'');
            if(!window.__rpLostResponse&&response.status===202){window.__rpLostResponse=true;throw new TypeError('simulated lost response after server acceptance');}
          }return response;};
        """#
        config.userContentController.addUserScript(WKUserScript(source: loss, injectionTime: .atDocumentStart, forMainFrameOnly: true))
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
        const wait=async(f,label,limit=250)=>{for(let i=0;i<limit;i++){const v=await f();if(v)return v;await new Promise(r=>setTimeout(r,200));}throw Error('timeout '+label);};
        const text=()=>document.body.innerText;
        const button=name=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===name);
        const history=async()=>{const r=await fetch('/api/investigations/902/history?limit=20&offset=0',{cache:'no-store'});if(!r.ok)throw Error('history unavailable');return (await r.json()).items.filter(x=>x.issue_number===3)};
        await wait(()=>document.querySelector('#repository-selector')?.value.includes('fixture-user/fixture-repository'),'repository');
        if(stage===0){
          if((await history()).length)throw Error('issue 3 already has a job; refusing duplicate');
          const input=await wait(()=>document.querySelector('input[placeholder="e.g. 1"]'),'issue input');
          Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,'3');input.dispatchEvent(new Event('input',{bubbles:true}));
          (await wait(()=>button('Load issue'),'load issue')).click();
          await wait(()=>document.querySelector('section[aria-label="Issue context"]'),'issue context');
          const submit=await wait(()=>button('Investigate issue')&&!button('Investigate issue').disabled&&button('Investigate issue'),'submit');
          submit.click();submit.click();
          await wait(()=>text().includes('Submission may have reached the server.'),'lost response');
          const original=await wait(async()=>{const h=await history();return h.length===1&&h[0].status==='completed'?h[0]:null},'original completed');
          (await wait(()=>button('Load issue'),'reload issue')).click();
          await wait(()=>document.querySelector('section[aria-label="Issue context"]'),'reloaded issue');
          (await wait(()=>button('Investigate issue')&&!button('Investigate issue').disabled&&button('Investigate issue'),'retry')).click();
          await wait(()=>document.querySelector('section[aria-label="Retrieved code evidence"]'),'replayed evidence');
          if((await history()).length!==1)throw Error('replay duplicated investigation');
          (await wait(()=>button('Load issue'),'new issue action')).click();
          await wait(()=>document.querySelector('section[aria-label="Issue context"]'),'new issue context');
          (await wait(()=>button('Investigate issue')&&!button('Investigate issue').disabled&&button('Investigate issue'),'deliberate new submission')).click();
          const jobs=await wait(async()=>{const h=await history();return h.length===2&&h.every(x=>x.status==='completed')?h:null},'intentional reinvestigation');
          if(!jobs.some(x=>x.job_id===original.job_id)||window.__rpReplayKeys.length!==3||!window.__rpReplayKeys[0]||window.__rpReplayKeys[0]!==window.__rpReplayKeys[1]||window.__rpReplayKeys[1]===window.__rpReplayKeys[2])throw Error('request identity mismatch');
          return JSON.stringify({stage,initialJob:original.job_id,jobIds:jobs.map(x=>x.job_id),postCount:window.__rpReplayKeys.length,lostAfterAcceptance:window.__rpLostResponse,sameRetryKey:true,newIntentKey:true,viewport:[innerWidth,innerHeight]});
        }
        const jobs=await wait(async()=>{const h=await history();return h.length===2?h:null},'history after refresh');
        const open=await wait(()=>document.querySelector('button[aria-label^="Open investigation for issue 3,"]'),'open history');open.click();
        await wait(()=>document.querySelector('section[aria-label="Retrieved code evidence"]'),'evidence after refresh');
        return JSON.stringify({stage,historyCount:jobs.length,evidenceAfterRefresh:true,postCount:window.__rpReplayKeys.length,viewport:[innerWidth,innerHeight]});
        """#
        webView.callAsyncJavaScript(js,arguments:["stage":stage],in:nil,in:.page) { result in
            switch result {
            case .success(let value):
                print("BROWSER_STAGE_\(self.stage)=\(value ?? "nil")")
                if self.stage == 0 { self.stage=1; webView.reload() }
                else {
                    webView.takeSnapshot(with:nil) { image, _ in
                        if let data=image?.tiffRepresentation, let bitmap=NSBitmapImageRep(data:data), let png=bitmap.representation(using:.png,properties:[:]) {
                            let target=URL(fileURLWithPath:ProcessInfo.processInfo.environment["RP_BROWSER_SCREENSHOT"] ?? (NSTemporaryDirectory() + "repopilot-replay.png"))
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
DispatchQueue.main.asyncAfter(deadline:.now()+200) {if !probe.done {print("BROWSER_TIMEOUT");exit(1)}}
NSApplication.shared.run()
