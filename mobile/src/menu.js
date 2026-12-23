function control(title){
  const row=element('div','control'),items=element('div','segments');
  row.append(element('span','',title),items);panel.append(row);
  return items;
}
function groupButtons(title,current,options,apply){
  const wrap=control(title);
  for(const [label,v] of options){
    const b=button('','',()=>{
      for(const btn of wrap.children){
        btn.classList.toggle('selected',btn===b);btn.setAttribute('aria-pressed',String(btn===b));
      }
      apply(v);
    });
    b.textContent=label;b.classList.toggle('selected',v===current);b.setAttribute('aria-pressed',String(v===current));
    wrap.append(b);
  }
}
function preferences(k,v){
  prefs[k]=v;theme();setting('prefs',JSON.stringify(prefs));
  if(record)applyStyle();
}
function settings(){
  sheet('settings',record?'文字と表示':'設定');
  if(record){
    const a=doc().appearance;
    const options=control('文字サイズ');
    const name=element('span',''), inc=button('','文字を大きく',()=>resizeFont(1),'plus'),
      dec=button('','文字を小さく',()=>resizeFont(-1),'minus');
    options.append(dec,name,inc);
    function resizeFont(delta){
      a.font_size=Math.max(8,Math.min(72,a.font_size+delta));name.textContent=a.font_size+' pt';
      inc.disabled=a.font_size>=72;dec.disabled=a.font_size<=8;
      if(delta){applyStyle();dirty()}
    }
    resizeFont(0);
    groupButtons('折り返し',a.wrap_lines!==false,[['あり',true],['なし',false]],v=>{
      a.wrap_lines=v;applyStyle();dirty();
    });
    separator();
  }
  groupButtons('用紙',prefs.theme,[['生成り','paper'],['白','white'],['夜','night']],v=>preferences('theme',v));
  groupButtons('書体',prefs.family,[['明朝','serif'],['ゴシック','sans']],v=>preferences('family',v));
  groupButtons('行間',prefs.spacing,[['狭め',1.55],['標準',1.94],['広め',2.35]],v=>preferences('spacing',v));
  groupButtons('罫線',prefs.guides,[['あり',true],['なし',false]],v=>preferences('guides',v));
  groupButtons('執筆用キー',!!prefs.keys,[['表示',true],['隠す',false]],v=>preferences('keys',v));
  separator();
  if(!record){
    action('sync','端末間の自動同期',AutoSync.menu,AutoSync.subtitle());
    action('trash','ごみ箱',()=>{closeSheet();showTrash(true)});
    action('papers','使い方と保存について',instructions);
    action('txt','書体ライセンス',()=>{sheet('font','BIZ UD明朝');help($('license').content.textContent)});
    help('ポメラ原稿　0.7.87-mobile.2');
  }else primary('執筆に戻る',()=>{closeSheet();paper.focus();revealSelection()});
}
function instructions(){
  sheet('help','使い方と保存について');
  help('「縦書き」「横書き」で本文だけの原稿を作れます。画面下の向きのボタンで、書きかけの文章も縦横に切り替えられます。\n\nアウトラインでは「＋」で項目を追加し、上の「項目」を押すと一覧から選べます。メモの編集も「＋」から行えます。\n\n原稿はこの端末内に自動保存されます。原稿一覧の「同期」で、Syncthing を使った端末間の自動同期を設定できます。アプリの削除やデータの消去に備えて、右下の保存ボタンから大切な原稿を書き出してください。\n\n「ファイルを開く」はUTF-8のTXTとポメラの原稿JSONをコピーして読み込みます。元のファイルには書き戻しません。\n\n「あ」から執筆用キーを表示すると、全角空白やかぎ括弧を入力できます。選択した文をかぎ括弧で囲むこともできます。\n\n明朝体はBIZ UD明朝を使用しています。縦書きの直接入力には新しいAndroid System WebViewが必要です。');
}
bind('settings',settings);bind('type',settings);
function more(){
  sheet('more',record.title);
  action('pencil','名前を変更',changeName);
  action('save','ファイルに書き出す',exportsMenu);
  action('sync','端末間の自動同期',AutoSync.menu,AutoSync.subtitle());
  action('search',outline()?'この項目を検索':'本文を検索',()=>{closeSheet();startFind()});
  if(outline())action('tree','項目一覧',treeMenu);
  action('tune','文字と表示',settings);
  action('focus','集中モード',()=>{closeSheet();setFocus(true);paper.focus()});
  action('papers','使い方と保存について',instructions);
  separator();
  action('back','原稿一覧に戻る',home);
}
bind('more',more);
function exportsMenu(){
  sheet('export','ファイルに書き出す');
  action('json','ポメラ原稿（JSON）',()=>download('json'),'向き、階層、メモを含む原稿');
  action('txt','テキスト（TXT）',()=>download('txt'),outline()?'全項目を字下げし、メモも含めて保存':'本文だけを UTF-8 で保存');
  help('現在の原稿はアプリ内に残ります。');
}
bind('saveButton',exportsMenu);
function download(ext){
  closeSheet();flush();
  try{
    const text=ext==='json'?M.stringify({...doc(),title:record.title}):M.toText(doc());
    const name=Array.from(record.title.replace(/[\\/:*?"<>|\x00-\x1f]/g,'_')).slice(0,60).join('')+'.'+ext;
    if(window.AndroidFiles){window.AndroidFiles.save(name,text);return}
    const a=element('a'),blob=new Blob([text],{type:ext==='json'?'application/json':'text/plain;charset=utf-8'});
    a.href=URL.createObjectURL(blob);a.download=name;document.body.append(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(a.href),30000);
  }catch(err){toast('書き出せませんでした。'+err.message,6000)}
}
function importFile(name,text){
  if(record||busy){toast('原稿一覧から開き直してください');return}
  try {
    const title=fileTitle(name.replace(/\.(txt|json)$/i,''));
    const d=/\.json$/i.test(name)?M.parse(text):M.importText(text,title,false);
    enter({id:M.uid(),title:fileTitle(typeof d.title==='string'&&d.title.trim()?d.title:title),when:Date.now(),doc:d},true,false);
    toast('元のファイルを残してコピーを開きました');
  }catch(e){toast(e.message||'読み込めませんでした。',5500)}
}
window.nativeOpened=(name,text)=>ready.then(()=>importFile(name,text));
window.nativeSaved=name=>toast('書き出しました　'+name);
window.nativeError=msg=>toast(msg,5000);
window.nativeCancelled=()=>{};
bind('openFile',()=>{
  if(window.AndroidFiles)window.AndroidFiles.open();
  else{$('pick').value='';$('pick').click()}
});
$('pick').onchange=async()=>{
  const file=$('pick').files[0];
  if(!file)return;
  if(file.size>8388608||!(/\.(txt|json)$/i.test(file.name))){toast('8 MiB以下のTXTまたはJSONを選んでください');return}
  try{
    const text=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
    if(text.includes('\0'))throw new Error();
    importFile(file.name,text);
  }catch{toast('UTF-8の原稿を読み込んでください')}
};
window.mobileBack=()=>{
  if(modalKey){closeSheet();return true}
  if(record){
    if(focusMode)setFocus(false);
    else if(!$('searchBar').hidden)stopFind();
    else home();
    return true;
  }
  if(!$('filterBox').hidden){$('filterButton').click();return true}
  if(inTrash){showTrash(false);return true}
  return false;
};
document.addEventListener('keydown',e=>{
  if(e.isComposing||e.keyCode===229||composing)return;
  if(e.key==='Escape'&&window.mobileBack()){e.preventDefault();return}
  if(modalKey)return;
  const mod=e.ctrlKey||e.metaKey,k=e.key.toLowerCase();
  let fn;
  if(!record){
    if(mod&&k==='o')fn=()=>$('openFile').click();
  }else if(e.target!==$('query')){
    if(mod&&k==='s')fn=exportsMenu;
    else if(mod&&k==='f')fn=startFind;
    else if(mod&&(k==='z'||k==='y'))fn=()=>$(k==='z'&&!e.shiftKey?'undo':'redo').click();
    else if(k==='f4')fn=switchMode;
    else if(k==='f5')fn=()=>{doc().appearance.wrap_lines=doc().appearance.wrap_lines===false;applyStyle();dirty()};
    else if(k==='f3')fn=home;
    else if(k==='enter'&&mod&&outline())fn=()=>addItem(false);
    else if(e.target===paper&&k==='tab'&&!mod&&!e.altKey){
      if(outline())fn=()=>indentItem(e.shiftKey);
      else if(!e.shiftKey)fn=()=>{paper.setRangeText('\t',paper.selectionStart,paper.selectionEnd,'end');readBody()};
    }
  }
  if(fn){e.preventDefault();fn()}
});
const ready=(async()=>{
  try{
    await Vault.open();await refreshShelf();
    const id=readSetting('active');
    if(id&&entries.some(e=>e.id===id&&!e.trash)&&!record)await loadDoc(id);
    return true;
  }catch{
    $('documents').textContent='保存領域を開けません。原稿は閉じる前にファイルへ書き出してください。';
    toast('自動保存を利用できません。',5000);
  }
})();
