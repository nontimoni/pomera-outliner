"""Run python3 tests/browser.py /path/to/extracted/assets/index.html [chromium].

Requires Playwright for Python. Tests the packaged HTML offline in a fresh
Chromium profile. Android's document picker and callbacks are simulated.
"""
import json
from pathlib import Path
import re
import sys

from playwright.sync_api import expect, sync_playwright


BRIDGE = """
window.picker = { opens: 0, saves: [], composition: [] };
window.AndroidFiles = {
  open() { picker.opens++; },
  save(name, text) { picker.saves.push({name, text}); }
};
for (const type of ['compositionstart', 'compositionend']) {
  document.addEventListener(type, event => {
    if (event.target.id === 'bodyText') picker.composition.push(type);
  }, true);
}
"""


def editor_layout(page, width, height, outline=False):
    """Approximate the WebView resize caused by the keyboard or rotation."""
    page.set_viewport_size({"width": width, "height": height})
    page.wait_for_function("""() => {
      const box = document.querySelector('#app').getBoundingClientRect();
      return Math.abs(box.width - innerWidth) < 1 && Math.abs(box.height - innerHeight) < 1;
    }""")
    targets = ["#bodyText", "#homeButton", "#direction", "#undo", "#redo", "#saveButton"]
    if outline:
        targets += ["#tree", "#nodeMenu"]
    for selector in targets:
        rect = page.locator(selector).bounding_box()
        assert rect and rect["height"] >= 40 and rect["width"] >= 40, (selector, rect)
        # Short toolbars can center a 44px button in a 40px row with a border.
        assert rect["x"] >= -2 and rect["x"] + rect["width"] <= width + 2, (selector, rect)
        assert rect["y"] >= -3 and rect["y"] + rect["height"] <= height + 3, (selector, rect)
    expect(page.locator("#warning")).to_be_hidden()


def export(page, ext):
    count = page.evaluate("picker.saves.length")
    page.locator("#saveButton").tap()
    label = {"json": "ポメラ原稿（JSON）", "txt": "テキスト（TXT）"}[ext]
    page.locator("#sheetBody").get_by_role("button", name=label).tap()
    page.wait_for_function("n => picker.saves.length > n", arg=count)
    saved = page.evaluate("picker.saves[picker.saves.length - 1]")
    assert saved["name"].lower().endswith("." + ext), saved["name"]
    page.evaluate("name => window.nativeSaved(name)", saved["name"])
    expect(page.locator("#modal")).to_be_hidden()
    return saved["text"]


def open_copy(page, name, text):
    count = page.evaluate("picker.opens")
    page.locator("#openFile").tap()
    page.wait_for_function("n => picker.opens > n", arg=count)
    page.evaluate("([name, text]) => window.nativeOpened(name, text)", [name, text])
    expect(page.locator("#bodyText")).to_be_visible()


def run(page):
    body = page.locator("#bodyText")
    home = page.locator("#homeButton")
    expect(page.locator("#empty")).to_be_visible()
    page.locator("#createV").tap()
    expect(body).to_have_css("writing-mode", "vertical-rl")
    editor_layout(page, 360, 760)
    body.tap()
    editor_layout(page, 360, 395)
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.imeSetComposition", {
        "text": "にほんご", "selectionStart": 4, "selectionEnd": 4,
    })
    expect(body).to_have_value("にほんご")
    cdp.send("Input.insertText", {"text": "日本語"})
    expect(body).to_have_value("日本語")
    assert page.evaluate("picker.composition") == ["compositionstart", "compositionend"]
    page.locator("#undo").tap()
    expect(body).to_have_value("")
    page.locator("#redo").tap()
    expect(body).to_have_value("日本語")
    for mode in ("horizontal-tb", "vertical-rl"):
        page.locator("#direction").tap()
        expect(body).to_have_css("writing-mode", mode)
        expect(body).to_have_value("日本語")
    editor_layout(page, 760, 360)
    editor_layout(page, 760, 218)
    editor_layout(page, 360, 760)
    print("PASS vertical writing, IME composition, undo/redo, direction and viewport changes")

    expect(page.locator("#saveState")).not_to_have_class(re.compile(r"\bpending\b"))
    page.reload()
    expect(body).to_have_value("日本語")
    expect(body).to_have_css("writing-mode", "vertical-rl")
    raw = export(page, "json")
    doc = json.loads(raw)
    assert doc["kind"] == "plain" and doc["appearance"]["writing_mode"] == "vertical"
    assert doc["nodes"][doc["roots"][0]]["text"] == "日本語"
    assert export(page, "txt") == "日本語"
    home.tap()
    expect(page.locator("#documents .fileRow")).to_have_count(1)
    open_copy(page, "読み込み.json", raw)
    expect(body).to_have_value("日本語")
    expect(body).to_have_css("writing-mode", "vertical-rl")
    home.tap()
    open_copy(page, "横書き.txt", "第一行\r\n第二行🌱\n")
    expect(body).to_have_value("第一行\n第二行🌱\n")
    home.tap()
    print("PASS autosave and reopen, native JSON/TXT exports and imports")

    page.locator("#createH").tap()
    expect(body).to_have_css("writing-mode", "horizontal-tb")
    body.fill("横書きの一行目\n\n二行目。")
    assert export(page, "txt") == "横書きの一行目\n\n二行目。"
    home.tap()
    page.locator("#createO").tap()
    expect(page.locator("#outlineNav")).to_be_visible()
    body.fill("第一章")
    page.locator("#nodeMenu").tap()
    page.locator("#sheetBody").get_by_role("button", name="子項目を追加").tap()
    expect(body).to_have_value("")
    body.fill("章の内容")
    editor_layout(page, 360, 395, outline=True)
    editor_layout(page, 760, 218, outline=True)
    editor_layout(page, 360, 760, outline=True)
    page.locator("#tree").tap()
    labels = page.locator("#sheetBody .nodeLabel")
    expect(labels).to_have_count(2)
    labels.filter(has_text="第一章").tap()
    expect(body).to_have_value("第一章")
    page.locator("#nextNode").tap()
    expect(body).to_have_value("章の内容")
    doc = json.loads(export(page, "json"))
    assert doc.get("kind", "outline") == "outline" and len(doc["roots"]) == 1
    root = doc["nodes"][doc["roots"][0]]
    child = doc["nodes"][root["children"][0]]
    assert root["text"] == "第一章" and child["text"] == "章の内容"
    assert child["parent"] == root["id"]
    home.tap()
    expect(page.locator("#home")).to_be_visible()
    print("PASS horizontal writing, outline creation, tree navigation and parent/child export")


def main():
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    url = Path(sys.argv[1]).resolve(strict=True).as_uri()
    executable = sys.argv[2] if len(sys.argv) == 3 else "/tmp/chromium"
    with sync_playwright() as engine:
        browser = engine.chromium.launch(
            executable_path=executable, headless=True, args=["--disable-background-networking"]
        )
        try:
            page = browser.new_page(viewport={"width": 360, "height": 760}, is_mobile=True,
                                    has_touch=True, offline=True, locale="ja-JP")
            page.set_default_timeout(6000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.add_init_script(BRIDGE)
            page.goto(url)
            run(page)
            assert not errors, errors
            print("PASS no uncaught JavaScript errors")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
