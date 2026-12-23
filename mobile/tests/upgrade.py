"""Open the previous APK editor, then the new one under the same local origin."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from playwright.sync_api import sync_playwright, expect

def inspect(old,new,exe):
    with TemporaryDirectory() as d,sync_playwright() as pw:
        page=Path(d)/'index.html'
        def install(path):
            with ZipFile(path) as z:page.write_bytes(z.read('assets/index.html'))
        install(old)
        browser=pw.chromium.launch(executable_path=exe,args=['--disable-background-networking'])
        try:
            p=browser.new_page(viewport={'width':360,'height':720},has_touch=True,is_mobile=True,offline=True)
            errors=[]
            p.on('pageerror',lambda x:errors.append(str(x)))
            p.goto(page.as_uri())
            expect(p.locator('#empty')).to_be_visible()
            p.tap('#createV')
            s='更新前に書いた原稿🌿'
            p.locator('#bodyText').fill(s)
            expect(p.locator('#saveState')).to_have_text('保存済み')
            p.evaluate('()=>{paper.setSelectionRange(3,3);mobilePause()}')
            expect(p.locator('#saveState')).to_have_text('保存済み')
            identity=p.evaluate('[record.id,record.doc.selected_id]')
            install(new)
            p.add_init_script("""window.ops=[];window.AndroidSync={call(raw){
                const {id,op}=JSON.parse(raw);ops.push(op);
                setTimeout(()=>syncResponse(id,{ok:true,folder:'previous-picker',name:'未承認'}),10)
            }}""")
            p.reload()
            expect(p.locator('#bodyText')).to_have_value(s)
            assert p.evaluate('[record.id,record.doc.selected_id]')==identity
            assert p.evaluate('paper.selectionStart')==3
            assert p.locator('#bodyText').evaluate('e=>e.classList.contains("vertical")')
            assert not p.evaluate('async()=>!!(await Vault.syncConfig())')
            p.locator('#bodyText').fill(s+'追記')
            # No explicit flush or waiting for the background autosave timer.
            p.reload()
            expect(p.locator('#bodyText')).to_have_value(s+'追記')
            p.tap('#homeButton')
            expect(p.locator('#syncLabel')).to_have_text('同期')
            p.wait_for_timeout(2400)
            assert p.evaluate('ops')==['status']
            assert not errors,errors
            print('PASS v1 → v2 database, active vertical document, IDs, immediate reload and no implicit enrollment')
        finally:browser.close()
if __name__=='__main__':
    inspect(sys.argv[1],sys.argv[2],sys.argv[3] if len(sys.argv)>3 else '/tmp/chromium')
