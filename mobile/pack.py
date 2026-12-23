"""Assemble the one network-independent asset used inside Android WebView."""
import base64, html
import hashlib
from pathlib import Path

base = Path(__file__).resolve().parent
def read(file):
    return (base / 'src' / file).read_text(encoding='utf-8').strip()

assets = base / 'build/assets'
assets.mkdir(parents=True, exist_ok=True)
js = '\n\n'.join(read(file+'.js') for file in ('model','exchange','icons','store','app','edit','menu','sync'))
assert '</script' not in js.lower()
digest = base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()
font = base64.b64encode((base / 'font/BIZUDMincho-Regular.woff2').read_bytes()).decode('ascii')
font_css = "@font-face{font-family:Biz;src:url('data:font/woff2;base64," + font + "') format('woff2');font-display:swap}"
ofl = html.escape((base / 'font/OFL.txt').read_text(encoding='utf-8'))
page = read('index.html').replace('<!--OFL-->', ofl).replace('/*CSS*/',font_css+read('style.css')).replace('<!--LANDSCAPE-->',read('landscape.svg'))
page = page.replace("script-src 'unsafe-inline'", f"script-src 'sha256-{digest}'")
(assets / 'index.html').write_text(page.replace('/*JS*/', js), encoding='utf-8')
