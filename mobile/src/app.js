'use strict';
const $=id=>document.getElementById(id);
const M=Manuscript, paper=$('bodyText'), panel=$('sheetBody');
const bind=(key,fn)=>{$(key).onclick=fn;};
const show=(e,v)=>{e.hidden=!v;};
function element(tag,cls,text) {
  const e=document.createElement(tag);
  if(cls) e.className=cls;
  if(text!=null) e.textContent=text;
  return e;
}
function button(cls,label,fn,glyph){
  const e=element('button',cls);
  if(glyph)e.append(icon(glyph));
  if(label)e.setAttribute('aria-label',label);
  e.onclick=fn;
  return e;
}
let record=null, entries=[], timer, editingNote=false, composing=false, modalKey='', inTrash=false;
let prefs={theme:'paper', family:'serif', spacing:1.94, guides:true};
let lastWrite=-1000, revision=0, committed=0, lastSaved=Promise.resolve(true), saveTimer, countTimer;
let searchAt=-1, lastPopup, busy=false, focusMode=false;
const doc=()=>record.doc, node=()=>doc().nodes[doc().selected_id], outline=()=>doc().kind==='outline';
const field=()=>editingNote?'note':'text', vertical=()=>doc().appearance.writing_mode==='vertical';
function readSetting(k){try{return localStorage.getItem('pm:'+k)}catch{return null}}
function setting(k,v){try{localStorage.setItem('pm:'+k,v)}catch{/* IndexedDB keeps the manuscript itself. */}}
try{prefs={...prefs,...JSON.parse(readSetting('prefs')||'{}')}}catch{}
function theme(){
  document.documentElement.dataset.theme=prefs.theme;
  document.querySelector('meta[name=theme-color]').content=getComputedStyle(document.documentElement).getPropertyValue('--bg').trim();
}
function resize(){
  const v=window.visualViewport;
  if(v&&v.scale!==1)return;
  document.documentElement.style.setProperty('--height',Math.round(v?v.height:innerHeight)+'px');
}
window.addEventListener('resize',resize);
if(window.visualViewport) visualViewport.addEventListener('resize',resize);
theme();resize();
function toast(text,ms=3000){
  clearTimeout(timer);$('toast').textContent=text;show($('toast'),true);
  timer=setTimeout(()=>show($('toast'),false),ms);
}
function sheet(key,title) {
  if($('modal').hidden) lastPopup=document.activeElement;
  document.activeElement?.blur();
  $('sheetTitle').textContent=title;
  panel.replaceChildren();modalKey=key;show($('modal'),true);
  $('home').inert=$('editor').inert=true;
  $('close').focus({preventScroll:true});panel.scrollTop=0;
}
function closeSheet(){
  const old=lastPopup;
  $('home').inert=$('editor').inert=false;show($('modal'),false);
  panel.replaceChildren();lastPopup=null;modalKey='';
  if(old?.isConnected && old.tagName==='BUTTON')old.focus({preventScroll:true});
}
function action(k,label,fn,sub='',danger=false){
  const b=button('action'+(danger?' danger':''),label,fn,k);
  const text=element('span','actionWords');
  text.append(element('span','',label));if(sub)text.append(element('small','',sub));
  b.append(text);panel.append(b);return b;
}
function primary(label,fn,danger=false){
  const b=button('primary'+(danger?' danger':''),label,fn);
  b.textContent=label;panel.append(b);return b;
}
const help=t=>panel.append(element('p','help',t));
const separator=()=>panel.append(element('hr','separator'));
function confirmBox(title,detail,label,yes){
  sheet('confirm',title);help(detail);primary(label,()=>{closeSheet();yes()},true);
  action('close','キャンセル',closeSheet);
}
function rename(title,apply) {
  sheet('rename','原稿名を変更');
  const input=element('input');input.setAttribute('aria-label','原稿名');input.maxLength=120;
  input.value=title;input.enterKeyHint='done';panel.append(input);
  const submit=()=>{const v=input.value.trim();if(!v){toast('原稿名を入力してください');return}
    closeSheet();apply(v);};
  primary('名前を保存',submit);
  input.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing && e.keyCode!==229)submit()};
  input.focus();input.select();
}
bind('close',closeSheet);
$('modal').onclick=e=>{if(e.target===$('modal'))closeSheet()};
function warn(message=''){
  $('warning').textContent=message;show($('warning'),!!message);
}
function caret(){
  if(!record)return;
  record.pos={a:paper.selectionStart,b:paper.selectionEnd,x:paper.scrollLeft,y:paper.scrollTop,note:editingNote};
}
function dirty(edit=true){
  if(!record)return;
  if(edit){record.when=Date.now();AutoSync.edited()}
  revision++;
  $('saveState').textContent='保存中';$('saveState').className='pending';
  // Start the first write of a burst immediately. Coalesce continuous input.
  // A microtask lets structural edits finish before the object is cloned.
  if(!saveTimer){
    const wait=200-(performance.now()-lastWrite);
    if(wait<=0){
      saveTimer=-1;
      Promise.resolve().then(()=>{if(saveTimer===-1)flush()});
    }else saveTimer=setTimeout(flush,wait);
  }
}
function flush(){
  clearTimeout(saveTimer);saveTimer=null;
  if(!record||committed===revision)return lastSaved;
  caret();
  lastWrite=performance.now();
  const r=record,v=revision;
  lastSaved=Vault.put(r).then(()=>{
    if(record===r&&revision===v){
      committed=v;$('saveState').textContent='保存済み';$('saveState').className='';warn();
    }
    return true;
  },()=>{
    if(record===r&&revision===v){
      warn('自動保存できません。閉じる前にファイルへ書き出してください。');
      $('saveState').textContent='未保存';
    }
    return false;
  });
  return lastSaved;
}
window.mobilePause=()=>{
  if(record){dirty(false);flush()}
  AutoSync.pause();
};
window.addEventListener('pagehide',window.mobilePause);
document.addEventListener('visibilitychange',()=>{if(document.hidden)window.mobilePause()});
function fileTitle(n){return (typeof n==='string'?n:'').trim().slice(0,120)||'無題の原稿'}
function modeName(entry){return entry.kind==='outline'?'アウトライン':entry.mode==='vertical'?'縦書き':'横書き'}
function modeIcon(entry){return entry.kind==='outline'?'tree':entry.mode}
function recent(when){
  const t=new Date(when);
  const p=n=>String(n).padStart(2,'0');
  return (t.toDateString()===new Date().toDateString()?'今日':(t.getFullYear()===new Date().getFullYear()?'':t.getFullYear()+'/')+
    (t.getMonth()+1)+'/'+t.getDate())+' '+p(t.getHours())+':'+p(t.getMinutes());
}
function paintShelf(){
  const q=$('filter').value.trim().toLowerCase();
  const found=entries.filter(e=>!!e.trash===inTrash && e.title.toLowerCase().includes(q));
  $('total').textContent=String(found.length);
  $('documents').replaceChildren();
  show($('empty'),!found.length && !q && !inTrash);
  if(!found.length&&(q||inTrash))$('documents').append(element('p','muted',q?'一致する原稿がありません':'ごみ箱は空です'));
  for(const e of found) {
    const line=element('div','fileRow'), k=modeIcon(e);
    const mark=element('span','fileMark '+k);mark.append(icon(k));
    const title=element('span','fileInfo');
    title.append(element('strong','',e.title),element('small','',modeName(e)+'　'+recent(e.when)+AutoSync.badge(e)));
    const file=button('file',e.title,()=>inTrash?fileMenu(e):loadDoc(e.id));
    file.append(mark,title);
    if(e.pinned)file.append(icon('pin'));
    line.append(file,button('icon',e.title+' の操作',()=>fileMenu(e),'more'));
    $('documents').append(line);
  }
}
async function refreshShelf(){
  entries=(await Vault.entries()).sort((a,b)=>Number(b.pinned)-Number(a.pinned)||b.when-a.when);
  paintShelf();
}
function showTrash(v){
  inTrash=v;$('listTitle').textContent=v?'ごみ箱':'原稿一覧';
  $('filter').value='';show($('filterBox'),false);show($('trashBack'),v);
  show($('start'),!v);paintShelf();$('home').scrollTop=0;
}
bind('trashBack',()=>showTrash(false));
bind('filterButton',()=>{
  const open=$('filterBox').hidden;show($('filterBox'),open);
  if(open)$('filter').focus();else{$('filter').value='';paintShelf()}
});
$('filter').oninput=paintShelf;
async function fileEdit(e,change){
  if(busy||record)return;
  busy=true;
  try{
    const r=await Vault.get(e.id);
    change(r);await Vault.put(r);await refreshShelf();AutoSync.edited();
  }catch{toast('原稿の変更を保存できませんでした。')}
  finally{busy=false}
}
function fileMenu(e){
  sheet('file',e.title);
  const edit=f=>{closeSheet();fileEdit(e,f)};
  if(e.trash){
    action('undo','一覧に戻す',()=>edit(r=>r.trash=false));
    action('trash','完全に削除',()=>confirmBox('原稿を完全に削除','「'+e.title+'」を削除します。元に戻せません。','完全に削除',async()=>{
      try{await Vault.remove(e.id);await refreshShelf()}catch{toast('削除できませんでした')}
    }),'',true);
    return;
  }
  action('pencil','名前を変更',()=>rename(e.title,t=>fileEdit(e,r=>r.title=t)));
  AutoSync.itemAction(e);
  action('pin',e.pinned?'固定を解除':'一番上に固定',()=>edit(r=>r.pinned=!r.pinned));
  action('copy','複製',()=>edit(r=>{r.id=M.uid();r.when=Date.now();r.title+=' のコピー';r.pinned=false;r.localOnly=false}));
  action('trash','ごみ箱に移動',()=>edit(r=>r.trash=true),'設定から元に戻せます',true);
}
function newEntry(d,title,focus=true){
  d.appearance.wrap_lines=true;
  enter({id:M.uid(),title,when:Date.now(),doc:d},true,focus);
}
function newDoc(kind,v){
  if(busy||record)return;
  const names=new Set(entries.map(e=>e.title));
  const base=kind==='plain'?'無題の原稿':'無題のアウトライン';
  let n=1,title=base;while(names.has(title))title=base+' '+(++n);
  newEntry(M.create(kind,title,v),title);
}
bind('createV',()=>newDoc('plain',true));bind('createH',()=>newDoc('plain',false));
bind('createO',()=>newDoc('outline',false));
async function loadDoc(id){
  if(busy||record)return;
  busy=true;
  try{
    const saved=await Vault.get(id);
    if(!saved||saved.trash){setting('active','');return}
    enter(saved,false,false);
  }catch{toast('原稿を開けませんでした。ほかの原稿は変更していません。')}
  finally{busy=false}
}
function enter(r,isNew,focus){
  record=r;lastWrite=-1000;revision=committed=0;lastSaved=Promise.resolve(true);
  undoList=[];redoList=[];breakGroup();composing=false;editingNote=!!(outline()&&r.pos?.note);
  closeSheet();show($('home'),false);show($('editor'),true);setFocus(false);warn();
  $('title').textContent=record.title;$('saveState').textContent='保存済み';$('saveState').className='';
  resetPaper(r.pos,focus);
  setting('active',r.id);
  AutoSync.render();
  if(isNew){dirty();flush()}
}
async function home(){
  if(!record||busy)return;
  closeSheet();busy=true;
  try{
    paper.blur();dirty(false);
    if(!await flush())return;
    await refreshShelf();
    closeSheet();stopFind();setFocus(false);setting('active','');
    show($('home'),true);show($('editor'),false);record=null;
    paper.value='';undoList=[];redoList=[];showTrash(false);AutoSync.edited();
  }catch{toast('一覧を開けません。保存状態を確認してください。')}
  finally{busy=false}
}
bind('homeButton',home);
function changeName(){rename(record.title,t=>{record.title=t;$('title').textContent=t;dirty()})}
bind('name',changeName);
function applyStyle(){
  const a=doc().appearance, v=vertical();
  show($('keys'),!!prefs.keys);
  paper.classList.toggle('vertical',v);
  paper.style.fontFamily=prefs.family==='serif'?'var(--serif)':'inherit';
  paper.style.fontSize=Math.round(a.font_size*4/3)+'px';
  paper.style.setProperty('--leading',prefs.spacing);
  paper.style.setProperty('--paper',prefs.guides?'var(--rule)':'transparent');
  paper.wrap=a.wrap_lines===false?'off':'soft';
  $('direction').replaceChildren(icon(a.writing_mode),v?'縦書き':'横書き');
  $('direction').setAttribute('aria-label',v?'横書きに切り替え':'縦書きに切り替え');
  if(v && getComputedStyle(paper).writingMode!=='vertical-rl')toast('縦書きには新しい Android System WebView が必要です。',5500);
}
function letterCount(s){
  let n=0;for(const c of s)if(c!=='\n'&&c!=='\r')n++;return n;
}
function stats(){
  if(!record)return;
  const a=paper.selectionStart,b=paper.selectionEnd;
  const count=letterCount(paper.value);
  $('chars').textContent=(a!==b?'選択 '+letterCount(paper.value.slice(a,b))+'字　':'')+
    (outline()?(editingNote?'メモ ':'この項目 '):'')+count.toLocaleString('ja-JP')+'字';
}
function queueStats(){clearTimeout(countTimer);countTimer=setTimeout(stats,135)}
function resetPaper(pos,focus){
  applyStyle();
  paper.placeholder=editingNote?'この項目のメモ':outline()?'項目の本文':'ここから書き始める';
  const value=node()[field()];
  if(paper.value!==value)paper.value=value;
  show($('outlineNav'),outline());
  if(outline())updateOutline();
  if(focus)paper.focus({preventScroll:true});
  paper.setSelectionRange(pos?.a||0,pos?.b||0);
  paper.scrollTop=pos?.y||0;paper.scrollLeft=pos?.x||0;
  stats();historyButtons();
}
function switchMode(){
  if(!record||composing)return;
  const a=paper.selectionStart,b=paper.selectionEnd;
  doc().appearance.writing_mode=vertical()?'horizontal':'vertical';
  applyStyle();paper.setSelectionRange(a,b);revealSelection();dirty();
}
bind('direction',switchMode);
function setFocus(on){
  focusMode=on;if(on)stopFind();
  $('editor').classList.toggle('focused',on);show($('unfocus'),on);
}
bind('focus',()=>setFocus(true));bind('unfocus',()=>setFocus(false));
function revealSelection(){
  // Scroll the real textarea, never replace it with a drawn preview. Match
  // wrapping at the selected character, including blank lines and tabs.
  const a=paper.selectionStart;
  if(paper.value.length>500000){if(document.activeElement===paper)paper.focus();return}
  const s=getComputedStyle(paper), mirror=element('div'), end=element('span');
  mirror.style.cssText='position:fixed;top:0;left:0;visibility:hidden;overflow:hidden;pointer-events:none;';
  for(const k of ['writingMode','fontFamily','fontSize','fontWeight','letterSpacing','lineHeight',
    'whiteSpace','lineBreak','wordBreak','overflowWrap','tabSize','textOrientation'])mirror.style[k]=s[k];
  mirror.style.width=paper.clientWidth+'px';mirror.style.height=paper.clientHeight+'px';
  mirror.textContent=paper.value.slice(0,a);
  end.textContent=paper.value.slice(a,a+1)||'\u200b';
  mirror.append(end,document.createTextNode(paper.value.slice(a+1,a+160)));
  document.body.append(mirror);
  const r=end.getBoundingClientRect();const w=paper.clientWidth,h=paper.clientHeight;
  if(r.left<paper.scrollLeft||r.right>paper.scrollLeft+w)paper.scrollLeft=r.left-w/2;
  if(r.top<paper.scrollTop||r.bottom>paper.scrollTop+h)paper.scrollTop=r.top-h/2;
  mirror.remove();
}
function stopFind(){show($('searchBar'),false);$('query').value='';searchAt=-1}
function findText(step=0){
  const q=$('query').value;const matches=[];
  if(q){let i=0;while((i=paper.value.indexOf(q,i))>=0){matches.push(i);i+=q.length}}
  const n=matches.length;searchAt=n?(step?(searchAt+step+n)%n:0):-1;
  $('hits').textContent=q?(n?(searchAt+1)+'/'+n:'0件'):'';
  $('nextHit').disabled=$('previousHit').disabled=!n;
  if(!n)return;
  const start=matches[searchAt];paper.setSelectionRange(start,start+q.length);
  revealSelection();queueStats();
}
function startFind(){
  setFocus(false);show($('searchBar'),true);$('query').placeholder=outline()?'この項目を検索':'本文を検索';
  $('query').focus();findText();
}
bind('findButton',startFind);bind('closeFind',()=>{stopFind();paper.focus()});
bind('nextHit',()=>{findText(1);paper.focus()});bind('previousHit',()=>{findText(-1);paper.focus()});
$('query').oninput=()=>findText();
$('query').onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing&&e.keyCode!==229){findText(1);paper.focus()}};
paper.onselect=queueStats;
paper.addEventListener('selectionchange',queueStats);
