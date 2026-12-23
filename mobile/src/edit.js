// IME owns the actual textarea throughout composition. Only change its value
// on an explicit history or item operation, never during entry or reflow.
let undoList=[],redoList=[],group=null,beforeInput=null;
function breakGroup(){group=null;beforeInput=null}
function historyButtons(){
  $('undo').disabled=undoList.length===0;$('redo').disabled=redoList.length===0;
}
function remember(entry){
  undoList.push(entry);redoList=[];
  if(undoList.length>100)undoList.shift();
  let size=0;
  for(let i=undoList.length-1;i>=0;i--){
    size+=undoList[i].size;
    if(size>6000000&&i<undoList.length-1){undoList.splice(0,i+1);break}
  }
  historyButtons();
}
function restore(source,destination){
  if(!record||!source.length||composing)return;
  breakGroup();const item=source.pop(),d=doc();
  let p=item.pos;
  if(item.tree){
    const current=JSON.stringify(d);
    const old=JSON.parse(item.tree);old.appearance=d.appearance;
    caret();destination.push({tree:current,size:current.length,note:editingNote,pos:record.pos});
    record.doc=old;
  }else{
    const current=d.nodes[item.id][item.key];
    destination.push({...item,value:current,size:current.length,pos:item.inverse,inverse:item.pos});
    d.selected_id=item.id;node()[item.key]=item.value;
  }
  editingNote=item.note;stopFind();resetPaper(p,document.activeElement===paper);revealSelection();dirty();
}
bind('undo',()=>restore(undoList,redoList));bind('redo',()=>restore(redoList,undoList));
paper.addEventListener('compositionstart',()=>{composing=true;breakGroup()});
paper.addEventListener('compositionend',()=>{composing=false;readBody();breakGroup()});
paper.addEventListener('beforeinput',e=>{
  if(e.inputType==='historyUndo'||e.inputType==='historyRedo'){
    if(e.cancelable){e.preventDefault();$(e.inputType==='historyUndo'?'undo':'redo').click()}
    return;
  }
  beforeInput={a:paper.selectionStart,b:paper.selectionEnd,type:e.inputType};
});
function readBody(e){
  if(!record)return;
  const current=node()[field()], value=paper.value;
  if(current===value)return;
  const input=beforeInput||{a:0,b:0,type:''};
  const ime=composing||e?.isComposing;
  const time=performance.now(), canJoin=group && group===undoList[undoList.length-1]&&
    (ime || (group.type===input.type && input.a===input.b && input.b===group.inverse.b &&
    ['insertText','deleteContentBackward','deleteContentForward'].includes(input.type)&&time-group.time<700));
  if(!canJoin) {
    group={id:doc().selected_id,key:field(),value:current,pos:input,type:input.type,note:editingNote,size:current.length};
    remember(group);
  }
  group.inverse={a:paper.selectionStart,b:paper.selectionEnd};group.time=time;beforeInput=null;
  node()[field()]=value;dirty();queueStats();
  if(!$('searchBar').hidden)stopFind();
}
paper.addEventListener('input',readBody);
paper.addEventListener('pointerdown',()=>{if(!composing)breakGroup()});
for(const b of document.querySelectorAll('.bottom button,#focus,#unfocus')){
  b.addEventListener('mousedown',e=>{if(document.activeElement===paper&&!composing)e.preventDefault()});
}
function ordered(){
  const d=doc(),ids=[];
  const work=d.roots.map(id=>[id,0]).reverse();
  while(work.length){
    const [id,level]=work.pop();ids.push({id,level});
    const kids=d.nodes[id].children;
    if(!d.nodes[id].collapsed)for(let i=kids.length-1;i>=0;i--)work.push([kids[i],level+1]);
  }
  return ids;
}
function relatives(n){return n.parent===null?doc().roots:doc().nodes[n.parent].children}
function updateOutline(){
  const ids=ordered(),at=ids.findIndex(v=>v.id===doc().selected_id);
  $('crumb').textContent=(editingNote?'メモ':'項目')+'  '+(at+1)+' / '+ids.length+(node().completed?'　完了':'');
  $('prevNode').disabled=at<=0;$('nextNode').disabled=at+1>=ids.length;
}
function selectNode(id,note=false,focus=true){
  closeSheet();stopFind();breakGroup();
  doc().selected_id=id;editingNote=note;resetPaper(null,focus);dirty(false);
}
function adjacent(delta){
  const ids=ordered(),at=ids.findIndex(v=>v.id===doc().selected_id);
  if(ids[at+delta])selectNode(ids[at+delta].id,false,document.activeElement===paper);
}
bind('prevNode',()=>adjacent(-1));bind('nextNode',()=>adjacent(1));
function treeMenu(){
  sheet('tree','項目一覧');
  const d=doc(), ids=ordered();
  let selected;
  for(const {id,level} of ids){
    const n=d.nodes[id],line=element('div','nodeRow'+(id===d.selected_id?' selected':''));
    line.style.paddingLeft=Math.min(level,8)*15+'px';
    const toggle=button('icon',n.collapsed?'展開':'折りたたむ',()=>{
      const top=panel.scrollTop;
      n.collapsed=!n.collapsed;dirty();
      if(n.collapsed){
        let path=node();
        while(path.parent!==null){
          if(path.parent===id){selectNode(id,false,false);break}
          path=d.nodes[path.parent];
        }
      }
      updateOutline();treeMenu();panel.scrollTop=top;
    },n.children.length?(n.collapsed?'next':'down'):'dot');
    toggle.disabled=!n.children.length;
    const label=button('nodeLabel'+(n.completed?' done':''),'',()=>selectNode(id));
    label.textContent=(level>8?'… ':'')+(n.text.trim().split('\n',1)[0]||'空の項目');
    line.append(toggle,label);
    if(n.note)line.append(button('icon','メモを開く',()=>selectNode(id,true),'note'));
    panel.append(line);
    if(id===d.selected_id)selected=line;
  }
  if(selected)panel.scrollTop=Math.max(0,selected.offsetTop-panel.clientHeight/2);
}
bind('tree',treeMenu);
function structural(change,focus=true){
  caret();const r=record,prior=JSON.stringify(doc());
  const old={tree:prior,size:prior.length,note:editingNote,pos:r.pos};
  const target=change(doc(),node());
  remember(old);selectNode(target,false,focus);dirty();
}
function addItem(child){
  structural((d,n)=>{
    const fresh=M.newNode();d.nodes[fresh.id]=fresh;
    if(child){n.collapsed=false;fresh.parent=n.id;n.children.push(fresh.id)}
    else{const list=relatives(n);fresh.parent=n.parent;list.splice(list.indexOf(n.id)+1,0,fresh.id)}
    return fresh.id;
  });
}
function indentItem(out){
  const n=node(), siblings=relatives(n),i=siblings.indexOf(n.id);
  if(out?n.parent===null:i<1)return;
  structural(d=>{
    siblings.splice(i,1);
    if(out){
      const parent=d.nodes[n.parent],line=relatives(parent);
      n.parent=parent.parent;line.splice(line.indexOf(parent.id)+1,0,n.id);
    }else{
      if(d.root_level_origins)delete d.root_level_origins[n.id];
      n.parent=siblings[i-1];const p=d.nodes[n.parent];p.collapsed=false;p.children.push(n.id);
    }
    return n.id;
  });
}
function moveItem(delta){
  structural((d,n)=>{
    const ids=relatives(n),i=ids.indexOf(n.id);
    ids.splice(i,1);ids.splice(i+delta,0,n.id);return n.id;
  });
}
function removeItem(){
  confirmBox('項目を削除','この項目と配下のすべての子項目を削除します。','削除',()=>structural((d,n)=>{
    const siblings=relatives(n),i=siblings.indexOf(n.id),remaining=[n.id];
    siblings.splice(i,1);
    while(remaining.length){
      const id=remaining.pop();
      for(const c of d.nodes[id].children)remaining.push(c);
      delete d.nodes[id];if(d.root_level_origins)delete d.root_level_origins[id];
      if(d.focus_id===id)d.focus_id=null;
    }
    return siblings[i]||siblings[i-1]||n.parent;
  },false));
}
function nodeMenu(){
  const n=node(),siblings=relatives(n),at=siblings.indexOf(n.id);
  sheet('items','項目の編集');
  action('plus','次の項目を追加',()=>addItem(false));
  action('child','子項目を追加',()=>addItem(true));
  action('note',editingNote?'本文に戻る':'メモを編集',()=>selectNode(n.id,!editingNote));
  action('check',n.completed?'完了を解除':'完了にする',()=>{
    n.completed=!n.completed;updateOutline();dirty();closeSheet();
  });
  separator();
  action('indent','階層を下げる',()=>indentItem(false)).disabled=at<1;
  action('outdent','階層を上げる',()=>indentItem(true)).disabled=n.parent===null;
  action('up','上に移動',()=>moveItem(-1)).disabled=at<1;
  action('down','下に移動',()=>moveItem(1)).disabled=at===siblings.length-1;
  action('trash','項目を削除',removeItem,'',true).disabled=n.parent===null&&siblings.length===1;
}
bind('nodeMenu',nodeMenu);

// Optional punctuation shortcuts work on the current selection and preserve
// the IME's focus. Never replace a live composition with a shortcut.
for(const [label,left,right=''] of [['字下げ','　'],['「 」','「','」'],['『 』','『','』'],
  ['……','……'],['――','――'],['、','、'],['。','。']]){
  const key=button(label==='字下げ'?'wide':'',label,()=>{
    if(composing||!record)return;
    const a=paper.selectionStart,b=paper.selectionEnd;
    const middle=right?paper.value.slice(a,b):'';
    const replacement=left+middle+right;
    breakGroup();beforeInput={a,b,type:'shortcut'};
    paper.focus({preventScroll:true});paper.setRangeText(replacement,a,b,'end');
    if(right&&a===b)paper.setSelectionRange(a+left.length,a+left.length);
    readBody();breakGroup();revealSelection();
  });
  key.textContent=label;
  key.addEventListener('mousedown',e=>e.preventDefault());
  $('keys').append(key);
}

// Blink's line-by-line insertion can be very slow for thousands of
// paragraphs. Replace a large *plain-text* paste in one history step.
paper.addEventListener('paste',event=>{
  if(composing||!record||!event.clipboardData)return;
  const s=event.clipboardData.getData('text/plain');
  if(s.length<2048)return;
  const a=paper.selectionStart,b=paper.selectionEnd;
  const clean=s.replace(/\r\n?/g,'\n');
  event.preventDefault();
  breakGroup();beforeInput={a,b,type:'insertFromPaste'};
  paper.setRangeText(clean,a,b,'end');
  readBody();breakGroup();revealSelection();
});
