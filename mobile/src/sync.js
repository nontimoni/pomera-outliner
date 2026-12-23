// The app only sees the selected local SAF tree. Network replication is
// owned by Syncthing. No connection is made before explicit enrollment.
const AutoSync=(()=>{
  'use strict';
  let config=null, chosen=null, active=false, running=null, again=false, nextRun, interval;
  let message='', last='', working=false, lastInput=-1000;
  let device, linked=new Map(), conflicts=new Map(), seen=new Map();
  // Persist only verified headers keyed by immutable IDs, never a second
  // copy of the manuscript. Applying or previewing a version re-reads it.
  const cache=new Map(), fresh=new Set();
  let indexedFolder='';
  const metadata={
    has:key=>cache.has(key),get:key=>cache.get(key),
    set(key,value){
      if(!cache.has(key))fresh.add(key);
      if(value){
        const {rev,parents,digest,created,device_name,device_id,title}=value;
        cache.set(key,{rev,parents,digest,created,device_name,device_id,title});
      }else cache.set(key,null);
    }
  };
  const deferred=Symbol('content changed'), parked=Symbol('session paused');
  let serial=Number.parseInt(Manuscript.uid().slice(0,12),16);
  const requests=new Map();
  window.syncResponse=(id,response)=>{
    const handler=requests.get(id);
    if(handler){requests.delete(id);handler(response)}
  };
  function call(op,args={}){
    return new Promise((resolve,reject)=>{
      if(!window.AndroidSync){reject(Error('この機能はAndroidアプリで利用できます。'));return}
      const id=++serial;
      const timeout=op==='choose'?null:setTimeout(()=>{
        requests.delete(id);reject(Error('共有フォルダーの応答を待っています。自動で再試行します。'));
      },45000);
      requests.set(id,result=>{
        clearTimeout(timeout);
        if(result?.ok||result?.cancelled)resolve(result);
        else reject(Error(result?.error||'共有フォルダーにアクセスできません。'));
      });
      try{window.AndroidSync.call(JSON.stringify({op,id,...args}))}
      catch(e){requests.delete(id);clearTimeout(timeout);reject(e)}
    });
  }
  const enabled=()=>!!(config?.enabled&&config.folder);
  function badge(e){
    if(!enabled()||e.trash)return '';
    const b=linked.get(e.id);
    if(b && conflicts.has(b.id))return '　同時編集';
    return b||config.all&&!e.localOnly?'　同期対象':'　端末内';
  }
  function subtitle(){
    if(message)return message;
    if(!enabled())return config?.folder?'一時停止中':'未設定';
    if(conflicts.size)return '同時編集　'+conflicts.size+'件';
    if(running)return '共有フォルダーを確認中…';
    return last||'次の確認を待っています';
  }
  function render(){
    const caution=!!(message||conflicts.size);
    $('syncLabel').textContent=message?'要確認':conflicts.size?'同時編集':enabled()?'自動同期':config?.folder?'停止中':'同期';
    $('syncButton').classList.toggle('attention',caution);
    show($('syncNotice'),record&&caution);
    $('syncNotice').textContent=message?'同期を確認':'同時編集';
    if(modalKey==='sync'){
      const box=$('syncBox');
      if(box){
        box.classList.toggle('attention',caution);
        box.firstChild.textContent=subtitle();
      }
    }
  }
  function reason(e){
    if(e?.name==='QuotaExceededError')return '端末内の空き容量が足りません。';
    if(e instanceof SyntaxError)return '同期ファイルの形式を確認できません。';
    return e?.message||'同期を完了できません。端末内の原稿は保持しています。';
  }
  function ensure(c){
    if(c!==config||working||!enabled())throw parked;
  }
  function stable(r){
    if(busy)throw deferred;
    if(r && record?.id===r.id && (record.stamp!==r.stamp || composing || revision!==committed ||
      (modalKey && modalKey!=='sync') || performance.now()-lastInput<750))throw deferred;
  }
  async function install(c,prior,link,content){
    // Re-read immediately before replacing. No editor/shelf action can start
    // between this comparison and queuing the atomic IndexedDB transaction.
    const latest=await Vault.get(link.local);
    ensure(c);stable(prior);
    if(prior?(!latest||latest.trash||latest.stamp!==prior.stamp):!!latest)throw deferred;
    const selected=prior?.doc.selected_id;
    let keep=selected && Object.prototype.hasOwnProperty.call(content.doc.nodes,selected);
    if(keep){
      for(let n=content.doc.nodes[selected];n.parent!==null;){
        n=content.doc.nodes[n.parent];if(n.collapsed){keep=false;break}
      }
    }
    const open=record?.id===link.local;
    if(open)caret();
    const previous=open?record:latest;
    const history=open?{undo:undoList,redo:redoList,note:editingNote}:null;
    if(keep)content.doc.selected_id=selected;
    const r={...previous,id:link.local,title:content.title,doc:content.doc,when:Date.now(),pos:keep?previous.pos:null};
    busy=true;
    try{
      const saving=Vault.receive(r,link);
      if(open){
        // Move the live buffer first, synchronously. Keystrokes delivered
        // while IndexedDB commits are saved later and never overwritten.
        record=r;revision++;const mark=revision;
        undoList=[];redoList=[];breakGroup();stopFind();
        editingNote=!!(outline()&&r.pos?.note);
        $('title').textContent=r.title;resetPaper(r.pos,document.activeElement===paper);
        $('saveState').textContent='保存中';
        lastSaved=saving.then(()=>{
          if(record===r&&mark===revision){committed=mark;warn();$('saveState').textContent='保存済み'}
          return true;
        },()=>{
          if(record===r&&mark===revision){
            // The IDB transaction aborted, so both the previous document
            // and its binding are still current. Restore that same buffer.
            record=previous;undoList=history.undo;redoList=history.redo;editingNote=history.note;
            committed=mark;
            $('title').textContent=record.title;resetPaper(record.pos,document.activeElement===paper);
            $('saveState').textContent='保存済み';
            toast('受信した原稿を保存できないため、元の原稿を保持しました。');
          }
          return false;
        });
      }
      await saving;
      if(open)toast('ほかの端末の変更を反映しました');
    }finally{busy=false}
  }
  async function cycle(c,resolution){
    let received=0,published=0,delayed=false;
    const errors=[];
    if(record&&!composing)await flush();
    const status=await call('status');
    ensure(c);
    if(status.folder!==c.folder)throw Error('共有フォルダーが変わりました。設定を確認してください。');
    const folder=c.folder;
    if(indexedFolder!==folder){
      cache.clear();fresh.clear();
      for(const h of await Vault.history(folder))cache.set(h.key,h.meta);
      indexedFolder=folder;
    }
    ensure(c);
    const {files}=await call('list',{folder});
    ensure(c);
    const entriesNow=await Vault.entries(), links=await Vault.links(folder);
    const localMap=new Map(entriesNow.map(e=>[e.id,e]));
    const byId=new Map(links.map(b=>[b.id,b]));
    linked=new Map(links.map(b=>[b.local,b]));
    if(c.all){
      for(const e of entriesNow){
        if(linked.has(e.id)||e.trash||e.localOnly)continue;
        ensure(c);
        const b={folder,id:M.uid(),local:e.id};
        await Vault.saveLink(b);
        byId.set(b.id,b);linked.set(b.local,b);
      }
    }
    const ids=new Set([...Object.keys(files),...byId.keys()]);
    if(resolution&&!ids.has(resolution.id))throw Error('同期履歴が見つかりません。');
    for(const id of ids){
      ensure(c);
      if(resolution && resolution.id!==id)continue;
      const b=byId.get(id), row=b&&localMap.get(b.local), revs=files[id]||[];
      if(b&&(!row||row.trash)){
        conflicts.delete(id);seen.delete(id);
        if(resolution)throw Error('この原稿は一覧から削除されています。');
        continue;
      }
      // Only skip previously verified, unchanged revision sets. The bytes
      // of any version actually applied are always checked again.
      const key=JSON.stringify([row?.stamp,b?.base,revs.slice().sort()]);
      if(!resolution&&seen.get(id)===key)continue;
      try{
        const local=b?await Vault.get(b.local):null;
        if(b&&(!local||local.trash))throw deferred;
        const guard=()=>{ensure(c);stable(local)};
        guard();
        const result=await Exchange.reconcile({
          id,revs,device,link:b,local,cache:metadata,guard,resolve:resolution,
          read:rev=>{ensure(c);return call('read',{folder,doc:id,rev})},
          write:async(rev,packet)=>{
            const current=await Vault.get(b.local);
            guard();
            if(!current||current.trash||local.stamp!==current.stamp)throw deferred;
            await call('write',{folder,doc:id,rev,...packet});
          },
          commit:async(next,content)=>{
            const binding={...next,folder};
            if(content){
              await install(c,local,binding,content);
              received++;
            }else await Vault.saveLink(binding);
            linked.set(binding.local,binding);
          }
        });
        if(!result.skipped){
          published+=result.pushed;
          if(result.conflicts.length)conflicts.set(id,{id,title:result.link.title,heads:result.conflicts});
          else conflicts.delete(id);
        }
        if(!result.pulled&&!result.pushed)seen.set(id,key);
        else seen.delete(id);
      }catch(e){
        if(e===parked)throw e;
        if(e===deferred){delayed=true;if(resolution)errors.push('編集中です。入力を確定してからもう一度お試しください。')}
        else errors.push((row?.title?row.title+'　':'')+reason(e));
      }
    }
    ensure(c);
    if(fresh.size){
      const rows=[...fresh].map(key=>({folder,key,meta:cache.get(key)}));
      try{await Vault.remember(rows)}catch{/* A cache miss simply revalidates the package. */}
      fresh.clear();
    }
    if(received)await refreshShelf();
    else if(!$('home').hidden && (published||conflicts.size))paintShelf();
    const time=new Date().toLocaleTimeString('ja-JP',{hour:'2-digit',minute:'2-digit'});
    last=time+'　'+(received||published?'反映 '+received+'件・書き出し '+published+'件':delayed?'編集中の原稿は後で確認':'フォルダー確認済み');
    message=errors.slice(0,2).join('\n')+(errors.length>2?'\nほか'+(errors.length-2)+'件':'');
    if(delayed&&!resolution&&!composing&&!modalKey)edited(false);
    return !errors.length;
  }
  function run(resolution=null){
    if(!enabled()||working)return Promise.resolve(false);
    if(running){again=true;return running}
    const c=config;
    running=cycle(c,resolution).catch(e=>{
      if(e!==parked&&config===c)message=reason(e);
      if(e===parked)refreshShelf().catch(()=>{});
      return false;
    }).finally(()=>{
      running=null;render();
      if(modalKey==='sync')renderDetails();
      if(again){again=false;edited(false)}
    });
    render();return running;
  }
  function edited(input=true){
    if(input)lastInput=performance.now();
    if(!enabled()||!active)return;
    clearTimeout(nextRun);
    nextRun=setTimeout(()=>{if(active)run()},2100);
  }
  function pause(){
    if(!active)return;
    active=false;clearInterval(interval);clearTimeout(nextRun);
    // Best effort before WebView suspension. Durable local drafts are always
    // reconsidered on resume, even when Android stopped the app immediately.
    if(enabled()&&!composing&&!running&&!working){lastInput=-1000;run()}
  }
  function resume(){
    active=true;clearInterval(interval);
    if(enabled()){
      interval=setInterval(()=>{if(active)run()},15000);
      run();
    }
  }
  async function setup(){
    if(!await ready)return;
    try{
      config=await Vault.syncConfig();
      const id=M.uid();
      device=config?.device||{name:'Android・'+id.slice(0,4).toUpperCase(),id};
      if(config?.folder)linked=new Map((await Vault.links(config.folder)).map(b=>[b.local,b]));
      if(window.AndroidSync){
        try{chosen=await call('status')}
        catch(e){message=reason(e)}
        if(config?.folder&&chosen&&chosen.folder!==config.folder)message='共有フォルダーを選び直してください。';
      }
      render();
      if(!$('home').hidden)paintShelf();
      if(!document.hidden)resume();
    }catch(e){message=reason(e);render()}
  }
  const started=setup();
  window.mobileResume=()=>started.then(resume);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)window.mobileResume()});
  paper.addEventListener('compositionend',()=>edited());
  async function editConfig(fn){
    if(working)return;
    working=true;
    try{
      await started;
      if(running)await running;
      await fn();
    }catch(e){message=reason(e);toast(message,5200)}
    finally{
      working=false;
      if(modalKey==='sync')menu();
      render();
      if(!document.hidden)resume();
    }
  }
  async function saveConfig(next){
    await Vault.configure(next);
    config=next;linked.clear();conflicts.clear();cache.clear();fresh.clear();indexedFolder='';seen.clear();
    last='';message='';
    if(next.folder)linked=new Map((await Vault.links(next.folder)).map(b=>[b.local,b]));
    if(!$('home').hidden)paintShelf();
  }
  function choose(){
    editConfig(async()=>{
      const picked=await call('choose');
      if(picked.cancelled)return;
      chosen=picked;
      if(config?.folder!==chosen.folder)await saveConfig({device,enabled:false});
      message='';
    });
  }
  function activate(all){
    editConfig(async()=>{
      const status=await call('status');
      if(!chosen?.folder||chosen.folder!==status.folder)throw Error('同じ共有フォルダーを選び直してください。');
      await saveConfig({device,folder:status.folder,name:status.name,enabled:true,all});
    });
  }
  function disconnect(){
    sheet('detach','共有フォルダーとの接続を解除');
    help('このアプリからの読み書きを停止します。原稿と共有フォルダー内の履歴は削除しません。端末間の転送を止めるには Syncthing 側でも共有を解除してください。');
    primary('接続を解除',()=>{
      menu();editConfig(async()=>{
        await saveConfig({device,enabled:false});
        chosen=await call('disconnect');
      });
    },true);
    action('back','戻る',menu);
  }
  function itemAction(e){
    if(!enabled()||linked.has(e.id)||(config.all&&!e.localOnly))return;
    action('sync','この原稿も同期する',()=>{
      closeSheet();
      editConfig(async()=>{
        if(!enabled()||linked.has(e.id))return;
        const link={folder:config.folder,id:M.uid(),local:e.id};
        await Vault.saveLink(link);linked.set(e.id,link);
        if(!record)paintShelf();
        toast('同期対象に追加しました');
      });
    },chosen?.name||'共有フォルダーへ追加');
  }
  function guide(){
    sheet('syncHelp','最初の接続');
    help('1　同じWi-Fiで、Macまたはポメラの「Macとポメラの同期…」から同期を開始します。Androidでは別アプリの Syncthing-Fork などを起動します。');
    help('2　両方で相手の端末IDを登録します。Androidで「Pomera Outliner」の共有を承認し、専用の空フォルダーを送受信用に指定します。フォルダーIDは次のとおりです。');
    panel.append(element('code','syncId','pomera-outliner-sync-v1'));
    help('3　このアプリで同じフォルダーを選び、同期する範囲を決めます。転送の進み具合は Syncthing 側で確認できます。');
    help('Android同士でも、両方で同じフォルダーIDを使えば同期できます。自分の信頼できる端末だけを登録してください。');
    action('back','同期設定に戻る',menu);
  }
  function pickedPath(){
    try{
      const path=decodeURIComponent(chosen.folder.split('/tree/')[1]||'');
      if(path.includes(':'))return path.replace(/^primary:/,'内部ストレージ / ');
    }catch{}
    return chosen.name;
  }
  function menu(){
    sheet('sync','端末間の自動同期');
    const box=element('div','syncBox');box.id='syncBox';
    box.append(element('strong','',subtitle()),element('p','',chosen?.folder?
      '共有先　'+pickedPath():'Android、ポメラ、Macで同じ原稿を編集できます。'));
    panel.append(box);render();
    if(working){help('設定を確認中です…');return}
    if(!enabled()){
      if(!chosen?.folder){
        help('転送には別途 Syncthing が必要です。先に端末同士を接続して、原稿専用の共有フォルダーを作ります。');
        action('papers','接続手順を見る',guide,'初回だけ設定してください');
        primary('共有フォルダーを選ぶ',choose);
      }else{
        const same=config?.folder===chosen.folder;
        if(same){
          help(config.all?'再開すると、停止中に作った原稿も共有されます。':'登録済みの原稿を引き続き同期します。');
          primary('自動同期を再開',()=>activate(config.all));
        }
        else{
          help('フォルダーの共有相手に原稿と過去の版が渡ります。相手の端末と共有先を確認してから開始してください。');
          primary('すべての原稿で開始',()=>activate(true));
          help('この端末の既存原稿と今後の新規原稿を自動で追加します。ごみ箱と比較用コピーは除きます。');
          action('check','対象を選んで開始',()=>activate(false),'受信済み・登録済みの原稿を同期。ほかは一覧の「…」から追加');
        }
        action('folder','フォルダーを選び直す',choose);
        action('close','接続を解除',disconnect);
      }
      if(!chosen?.folder&&(message||config?.folder))action('close','接続を解除',disconnect);
      return;
    }
    help('この端末の表示名　'+config.device.name);
    help(config.all?'すべての原稿が対象です。比較用コピーとごみ箱は除きます。':'受信・登録した原稿が対象です。原稿一覧の「…」から追加できます。');
    if(record){
      itemAction(record);
      help('この原稿　'+badge(record).trim());
    }
    const list=element('div');list.id='conflictList';panel.append(list);
    renderDetails();
    action('sync','今すぐ確認',async()=>{
      if(await run()&&modalKey==='sync')toast('共有フォルダーを確認しました');
    },'通常は編集中の保存後と約15秒ごとに自動確認');
    action('papers','接続手順を見る',guide);
    action('tune','同期を一時停止',()=>editConfig(()=>saveConfig({...config,enabled:false})));
    if(message)action('folder','フォルダーを選び直す',choose);
    action('close','接続を解除',disconnect);
    help('端末間の転送状況は Syncthing で確認できます。削除はほかの端末に反映しません。');
  }
  function renderDetails(){
    const box=$('conflictList');if(!box)return;
    box.replaceChildren();
    for(const group of conflicts.values()){
      const b=button('action danger','同時編集　'+group.title,()=>versions(group),'copy');
      const words=element('span','actionWords','同時編集　'+group.title);
      words.append(element('small','',group.heads.length+'つの版を確認'));b.append(words);box.append(b);
    }
  }
  function versionName(m){
    return m.device_name+'　'+new Date(m.created).toLocaleString('ja-JP');
  }
  function versions(group){
    sheet('versions','同時編集の確認');help(group.title+'\n変更が重なりました。採用するまで両方の履歴を保持します。');
    for(const m of group.heads)action('papers',versionName(m),()=>preview(group,m),m.title+'　'+m.rev.slice(0,7));
    action('back','同期設定に戻る',menu);
  }
  async function preview(group,m){
    sheet('preview','版を確認');help('読み込み中…');
    const dialog=panel.firstChild,c=config;
    try{
      const packet=await call('read',{folder:c.folder,doc:group.id,rev:m.rev});
      const {doc:d}=await Exchange.verify(group.id,m.rev,packet);
      ensure(c);
      if(!dialog.isConnected)return;
      panel.replaceChildren();help(versionName(m)+'\n'+m.title);
      action('back','ほかの版を見る',()=>versions(group));
      action('copy','比較用コピーを保存',async()=>{
        try{
          await Vault.put({id:M.uid(),doc:d,title:m.title+'（比較用）',localOnly:true,when:Date.now()});
          await refreshShelf();toast('この端末の原稿一覧に保存しました');
        }catch{toast('比較用コピーを保存できませんでした')}
      },'この端末のみに保存');
      primary('この版を採用する',()=>{
        sheet('resolve','この版を採用しますか');
        help(versionName(m)+'\nこの版を続きの原稿として共有します。ほかの版は履歴に残ります。');
        primary('採用して同期',async()=>{
          sheet('sync','端末間の自動同期');help('同時編集を確認中…');
          if(running)await running;
          const ok=await run({id:group.id,rev:m.rev,expected:group.heads.map(h=>h.rev)});
          if(modalKey==='sync')menu();
          if(ok)toast('採用した版を共有フォルダーに保存しました');
        });
        action('back','戻る',()=>preview(group,m));
      });
      separator();panel.append(element('div','syncSample',M.toText(d)));
    }catch(e){if(dialog.isConnected){panel.replaceChildren();help(reason(e));action('back','戻る',menu)}}
  }
  bind('syncButton',menu);bind('syncNotice',menu);
  return {menu,subtitle,render,edited,pause,run,itemAction,badge};
})();
