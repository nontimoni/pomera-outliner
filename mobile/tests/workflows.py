"""Touch, persistence, and recovery workflows in a fresh offline Chromium profile."""
from pathlib import Path
from playwright.sync_api import expect, sync_playwright
from browser import BRIDGE, export
import sys
import json

def check(page):
    tap = page.tap
    loc = page.locator
    body = loc('#bodyText')
    def choose(name):
        loc('#sheetBody').get_by_role('button',name=name, exact=True).tap()
    def back():
        assert page.evaluate('mobileBack()')
        page.wait_for_timeout(120)
    def select(a,b):
        body.evaluate('(el,p)=>el.setSelectionRange(...p)',[a,b])
    expect(loc('#empty')).to_be_visible()
    assert page.evaluate("""async()=>{await document.fonts.ready;return [...document.fonts].some(f=>f.family=="Biz"&&f.status=="loaded")}""")
    tap('#createV')
    tap('#name')
    title = '小説 <計画> "壱"'
    loc('#sheetBody input').fill(title)
    choose('名前を保存')
    expect(loc('#title')).to_have_text(title)
    body.fill("冒頭です。\n途中です。\n最後です。")
    tap('#type')
    choose('夜')
    choose('広め')
    choose('表示')
    choose('執筆に戻る')
    select(0,2)
    loc('#keys button').nth(1).tap()
    expect(body).to_have_value("「冒頭」です。\n途中です。\n最後です。")
    tap('#undo')
    expect(body).to_have_value("冒頭です。\n途中です。\n最後です。")
    select(0,0)
    loc('#keys button').first.tap()
    assert body.input_value().startswith("　冒頭")
    before=body.input_value()
    select(2,6)
    tap('#direction')
    assert body.evaluate("el=>[el.selectionStart,el.selectionEnd]")==[2,6]
    tap('#focus')
    expect(loc('#homeButton')).to_be_hidden()
    back()
    expect(loc('#homeButton')).to_be_visible()
    tap('#findButton')
    loc('#query').fill('です。')
    expect(loc('#hits')).to_have_text('1/3')
    tap('#nextHit')
    expect(loc('#hits')).to_have_text('2/3')
    back()
    assert body.input_value()==before
    print('PASS custom keys, selection, direction, focus, search, system back')
    back()
    expect(loc('#documents .fileRow')).to_have_count(1)
    tap('.fileRow .icon')
    choose('複製')
    expect(loc('#documents .fileRow')).to_have_count(2)
    loc('.fileRow .icon').first.tap()
    choose('ごみ箱に移動')
    expect(loc('#documents .fileRow')).to_have_count(1)
    tap('#settings')
    choose('ごみ箱')
    tap('.fileRow .file')
    choose('一覧に戻す')
    expect(loc('#documents .fileRow')).to_have_count(0)
    back()
    expect(loc('#documents .fileRow')).to_have_count(2)
    loc('.fileRow .file').first.tap()
    expect(body).to_have_value(before)
    back()
    page.evaluate("nativeOpened('bad.json','{bad}')")
    expect(loc('#editor')).to_be_hidden()
    expect(loc('#documents .fileRow')).to_have_count(2)
    print('PASS duplicate, trash, restore, reject broken JSON')
    tap('#createO')
    body.fill('親')
    def command(name):
        tap('#nodeMenu')
        choose(name)
    command('次の項目を追加')
    body.fill('弟')
    command('階層を下げる')
    command('メモを編集')
    body.fill('説明')
    command('本文に戻る')
    doc=json.loads(export(page,'json'))
    child=doc['nodes'][doc['selected_id']]
    assert child['parent']==doc['roots'][0] and child['note']=='説明' and child['text']=='弟'
    command('階層を上げる')
    command('上に移動')
    assert export(page,'txt')=='弟\n\t※ 説明\n親'
    command('項目を削除')
    choose('削除')
    expect(body).to_have_value('親')
    tap('#undo')
    expect(body).to_have_value('弟')
    assert export(page,'txt')=='弟\n\t※ 説明\n親'
    tap('#redo')
    assert export(page,'txt')=='親'
    back()
    print('PASS structural edits, notes and undo after deletion')
    tap('#createV')
    data='　夏の海、雲と波の話。\n\n'*2000
    expect(body).to_be_visible()
    page.evaluate("""text => {
        const dt=new DataTransfer();dt.setData("text/plain",text);
        document.querySelector("#bodyText").dispatchEvent(new ClipboardEvent("paste",{clipboardData:dt,cancelable:true}));
    }""",data)
    assert body.input_value()==data
    for _ in range(8):
        tap('#direction')
    page.evaluate('mobilePause()')
    expect(loc('#saveState')).to_have_text('保存済み')
    page.reload()
    expect(body).to_be_visible()
    assert body.input_value()==data and export(page,'txt')==data
    print('PASS multi-page Japanese manuscript and saved state after reload')
    page.evaluate("()=>{window._originalPut=Vault.put;Vault.put=()=>Promise.reject(new Error('quota'))}")
    body.fill('失敗しても残る本文')
    back()
    expect(loc('#warning')).to_be_visible()
    assert export(page,'txt')=='失敗しても残る本文'
    page.evaluate("()=>{Vault.put=window._originalPut}")
    back()
    expect(loc('#editor')).to_be_hidden()
    print('PASS storage failure warning protects unsaved manuscript and allows export')

if __name__=='__main__':
    with sync_playwright() as p:
        b=p.chromium.launch(executable_path=sys.argv[2] if len(sys.argv)>2 else '/tmp/chromium')
        try:
            page=b.new_page(viewport={'width':360,'height':760},is_mobile=True,has_touch=True,locale='ja-JP',offline=True)
            page.set_default_timeout(4500)
            errors=[]
            page.on('pageerror',lambda e:errors.append(str(e)))
            page.add_init_script(BRIDGE)
            page.goto(Path(sys.argv[1]).resolve().as_uri())
            check(page)
            assert not errors,errors
        finally:
            b.close()
