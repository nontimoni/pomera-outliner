"""Two separate Android editor data stores with a shared in-memory SAF mock.
Use python3 -B tests/sync_browser.py build/assets/index.html [/path/to/chromium].
"""
from pathlib import Path
from playwright.sync_api import expect, sync_playwright
import json
import sys
import time

bridge = """
window.storage={hold:false,revoked:false,held:[],calls:[]};
window.AndroidSync={call(s){
  const q=JSON.parse(s);
  storage.calls.push(q.op);
  (async()=>{
    const response=storage.revoked?{ok:false,error:'アクセス権がありません'}:await provider(q);
    const send=()=>window.syncResponse(q.id,response);
    if(storage.hold===q.op)storage.held.push(send);else send();
  })();
}};
"""
def until(condition, page, delay=6):
    end=time.monotonic()+delay
    while time.monotonic()<end:
        if condition():return
        page.wait_for_timeout(45)
    raise AssertionError(page.evaluate('[AutoSync.subtitle(),modalKey,storage.calls.slice(-10)]'))

def test(browser,url):
    root='content://com.android.externalstorage.documents/tree/primary%3APomera'
    files, grants, errors, calls = {}, {}, [], []
    def provider(key,q):
        op=q['op']
        calls.append((key,op))
        if op=='choose':grants[key]=root
        if op=='disconnect':grants[key]=''
        if op in ('choose','status','disconnect'):
            return dict(ok=True,folder=grants.get(key,''),name='Pomera')
        assert q['folder']==root==grants[key]
        if op=='list':
            return dict(ok=True,files={i:list(reversed(r)) for i,r in files.items()})
        doc,rev=q['doc'],q['rev']
        if op=='read':return dict(ok=True,**files[doc][rev])
        assert op=='write' and rev not in files.setdefault(doc,{})
        files[doc][rev]=dict(manifest=q['manifest'],payload=q['payload'])
        return dict(ok=True)
    def new(key):
        p=browser.new_page(viewport={'width':394,'height':805},has_touch=True,is_mobile=True,offline=True,locale='ja-JP')
        p.set_default_timeout(5500)
        p.on('pageerror',lambda e:errors.append(repr(e)))
        p.expose_function('provider',lambda q:provider(key,q))
        p.add_init_script(bridge)
        p.goto(url)
        expect(p.locator('#empty')).to_be_visible()
        return p
    a,b=new('A'),new('B')
    def press(p,name):
        p.locator('#sheetBody').get_by_role('button',name=name,exact=True).tap()
    def close(p):
        if p.locator('#modal').is_visible():p.tap('#close')
    def start(p,all_docs):
        p.tap('#syncButton');press(p,'共有フォルダーを選ぶ')
        expect(p.locator('#sheetBody .primary')).to_have_text('すべての原稿で開始')
        assert not [(k,o) for k,o in calls if k==('A' if p is a else 'B') and o=='write']
        press(p,'すべての原稿で開始' if all_docs else '対象を選んで開始')
        expect(p.locator('#syncLabel')).to_have_text('自動同期')
        close(p)
    def check(p):return p.evaluate('async()=>await AutoSync.run()')
    def home(p):
        p.tap('#homeButton')
        expect(p.locator('#home')).to_be_visible()
    def text(p):return p.locator('#bodyText').input_value()
    def waittext(p,v):expect(p.locator('#bodyText')).to_have_value(v)
    def edit(p,v):p.locator('#bodyText').fill(v)
    def revisions():return sum(map(len,files.values()))
    a.tap('#createV');edit(a,'原稿。');home(a)
    b.tap('#createH');edit(b,'非公開の下書き');home(b)
    assert not files
    start(a,True)
    until(lambda:revisions()==1,a)
    start(b,False)
    expect(b.locator('.fileRow')).to_have_count(2)
    b.get_by_role('button',name='無題の原稿',exact=True).first.tap()
    waittext(b,'原稿。')
    assert b.locator('#bodyText').evaluate('e=>e.classList.contains("vertical")')
    edit(b,'端末Bで修正')
    until(lambda:revisions()==2,b)
    assert '非公開の下書き' not in json.dumps(files,ensure_ascii=False)
    # A genuine periodic sync, without manually triggering a scan.
    until(lambda:a.evaluate('async()=>Manuscript.toText((await Vault.get(entries[0].id)).doc)')=='端末Bで修正',a,20)
    a.locator('.file').first.tap();waittext(a,'端末Bで修正')
    assert revisions()==2
    print('PASS explicit activation, selective sharing, automatic publication and polling',flush=True)
    edit(b,'更新到着');until(lambda:revisions()==3,b)
    a.evaluate('()=>{window.receiver=Vault.receive;Vault.receive=()=>Promise.reject(new Error("quota"))}')
    assert not check(a)
    waittext(a,'端末Bで修正')
    assert a.evaluate('async()=>Manuscript.toText((await Vault.get(record.id)).doc)')=='端末Bで修正'
    a.evaluate('()=>{Vault.receive=window.receiver}')
    a.evaluate("""()=>{paper.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));}""")
    assert check(a)
    waittext(a,'端末Bで修正')
    a.evaluate("""()=>{paper.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}));}""")
    until(lambda:text(a)=='更新到着',a)
    # An edit made during an outstanding native SAF read must survive.
    edit(b,'こちらはB');until(lambda:revisions()==4,b)
    a.evaluate("()=>{storage.hold='read';void AutoSync.run()}")
    until(lambda:a.evaluate('storage.held.length>0'),a)
    edit(a,'こちらはA')
    a.evaluate("()=>{storage.hold=false;storage.held.splice(0).forEach(fn=>fn())}")
    until(lambda:revisions()==5,a)
    waittext(a,'こちらはA')
    expect(a.locator('#syncNotice')).to_be_visible()
    assert check(b)
    waittext(b,'こちらはB')
    print('PASS IME deferral, mid-read edits and divergent versions',flush=True)
    a.tap('#syncNotice')
    a.locator('#conflictList button').tap()
    versions=a.locator('#sheetBody button').count()-1
    assert versions==2
    for i in range(versions):
        a.locator('#sheetBody button').nth(i).tap()
        expect(a.locator('.syncSample')).to_be_visible()
        if a.locator('.syncSample').inner_text()=='こちらはB':break
        press(a,'ほかの版を見る')
    else:raise AssertionError('Missing other version')
    press(a,'比較用コピーを保存')
    expect(a.locator('#toast')).to_contain_text('原稿一覧に保存')
    press(a,'この版を採用する')
    press(a,'採用して同期')
    waittext(a,'こちらはB')
    until(lambda:revisions()==6,a)
    close(a)
    assert check(b) and check(a)
    assert revisions()==6 and len(files)==1
    assert len(json.loads(list(next(iter(files.values())).values())[-1]['manifest'])['parents'])==2
    print('PASS mobile conflict preview, private comparison copy, resolution and no echo',flush=True)
    a.reload()
    waittext(a,'こちらはB')
    a.evaluate('storage.revoked=true')
    edit(a,'オフラインの続き')
    expect(a.locator('#syncNotice')).to_be_visible()
    assert revisions()==6
    a.reload()
    waittext(a,'オフラインの続き')
    until(lambda:revisions()==7,a)
    b.evaluate('mobileResume()')
    until(lambda:text(b)=='オフラインの続き',b)
    print('PASS lost permission, local autosave, restart and resume catch-up',flush=True)
    home(b)
    b.tap('#syncButton')
    press(b,'同期を一時停止')
    expect(b.locator('#syncLabel')).to_have_text('停止中')
    close(b)
    edit(a,'停止中の変更')
    until(lambda:revisions()==8,a)
    b.reload()
    expect(b.locator('#syncLabel')).to_have_text('停止中')
    assert not check(b)
    b.tap('#syncButton');press(b,'自動同期を再開');close(b)
    b.wait_for_timeout(350)
    b.locator('.file').first.tap();waittext(b,'停止中の変更')
    home(b)
    b.locator('.fileRow').first.locator('.icon').tap()
    press(b,'ごみ箱に移動')
    expect(b.locator('.fileRow')).to_have_count(1)
    assert check(b)
    expect(b.locator('.fileRow')).to_have_count(1)
    b.tap('#settings');press(b,'ごみ箱');b.locator('.fileRow').first.tap()
    press(b,'完全に削除');press(b,'完全に削除')
    expect(b.locator('.fileRow')).to_have_count(0)
    b.tap('#trashBack');assert check(b)
    expect(b.locator('.fileRow')).to_have_count(1)
    assert revisions()==8
    b.locator('.fileRow .icon').tap();press(b,'この原稿も同期する')
    until(lambda:revisions()==9,b)
    assert len(files)==2
    b.tap('#syncButton');press(b,'接続を解除');press(b,'接続を解除')
    until(lambda:not grants['B'],b)
    close(b);b.reload()
    expect(b.locator('#syncLabel')).to_have_text('同期')
    assert not check(b)
    assert not errors,errors
    print('PASS pause/resume, local-only deletion, selective enrollment and disconnect',flush=True)
    a.close();b.close()
if __name__=='__main__':
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=sys.argv[2] if len(sys.argv)>2 else '/tmp/chromium',
                                  args=['--disable-background-networking'])
        try:test(browser,Path(sys.argv[1]).resolve(strict=True).as_uri())
        finally:browser.close()
