// Wire format: Pomera Outliner SyncEngine v1. A revision is immutable.
// Never infer ordering from file times or choose between concurrent edits.
globalThis.Exchange = (() => {
  'use strict';
  const M=Manuscript, utf8=new TextEncoder(), LIMIT=8*1024*1024;
  const hex=(str,n)=>typeof str==='string' && str.length===n && /^[a-f0-9]+$/.test(str);
  const label=(s,n)=>typeof s==='string' && s.length>0 && [...s].length<=n &&
     !/[\x00-\x1f\x7f]/.test(s);
  function requireValid(v,message='同期データを検証できません。原稿は変更していません。'){
    if(!v)throw Error(message);
  }
  function order(a,b){
    // Python sort_keys uses Unicode scalar order, not UTF-16 order.
    let i=0;
    while(i<a.length && i<b.length){
      const x=a.codePointAt(i), y=b.codePointAt(i);
      if(x!==y)return x-y;
      i+=x>65535?2:1;
    }
    return a.length-b.length;
  }
  function canonical(x,depth=0){
    requireValid(depth<=64);
    if(Array.isArray(x))return '['+x.map(v=>canonical(v,depth+1)).join(',')+']';
    if(x!==null && typeof x==='object')return '{'+Object.keys(x).sort(order)
      .map(k=>canonical(k,depth+1)+':'+canonical(x[k],depth+1)).join(',')+'}';
    requireValid(x===null||typeof x==='boolean'||Number.isSafeInteger(x)||
      (typeof x==='string'&&!/[\ud800-\udfff]/u.test(x)));
    return JSON.stringify(x);
  }
  async function sha(s){
    const bytes=await crypto.subtle.digest('SHA-256',utf8.encode(s));
    return Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,'0')).join('');
  }
  async function semantic(data){
    const d={...data};
    delete d.focus_id;delete d.selected_id;
    return sha(canonical({'document.json':await sha(canonical(d))}));
  }
  async function snapshot(doc){
    // Desktop titles belong to the manifest. Selection and zoom are local.
    const copy={...doc};
    delete copy.title;
    const payload=M.stringify(copy);
    requireValid(utf8.encode(payload).length<=LIMIT,'原稿JSONが8 MiBを超えています。端末内に保持します。');
    return {payload,digest:await semantic(JSON.parse(payload))};
  }
  async function verify(id,rev,packet){
    requireValid(hex(id,32)&&hex(rev,64));
    if(packet.skip===true)return null;
    const {manifest,payload}=packet;
    requireValid(typeof manifest==='string' && typeof payload==='string' &&
      utf8.encode(manifest).length<=2097152 && utf8.encode(payload).length<=LIMIT);
    const h=JSON.parse(manifest);
    requireValid(h && h.version===1 && h.document_id===id && h.kind==='outline' &&
      hex(h.device_id,32) && label(h.device_name,128) && label(h.title,160) &&
      hex(h.digest,64) && typeof h.created==='string' && h.created.length<=64 &&
      /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)$/.test(h.created) &&
      Number.isFinite(Date.parse(h.created)) && Array.isArray(h.parents) &&
      h.parents.length<=10000 && h.parents.every(p=>hex(p,64)&&p!==rev) &&
      new Set(h.parents).size===h.parents.length &&
      h.files && Object.keys(h.files).length===1 && canonical(h)===manifest &&
      await sha(manifest)===rev);
    const f=h.files['document.json'];
    requireValid(f && f.size===utf8.encode(payload).length && await sha(payload)===f.sha256);
    const doc=M.parse(payload);
    requireValid(await semantic(JSON.parse(payload))===h.digest);
    return {meta:{...h,rev},doc};
  }
  async function create(id,device,title,shot,parents){
    requireValid(hex(id,32)&&hex(device.id,32)&&label(device.name,128));
    requireValid(label(title,160),'原稿名を160文字以内にしてください。改行や制御文字は使えません。');
    const {payload,digest}=shot;
    const h={version:1,document_id:id,kind:'outline',title,digest,
      device_id:device.id,device_name:device.name,
      created:new Date().toISOString().replace('Z','000+00:00'),parents:[...new Set(parents)].sort(),
      files:{'document.json':{sha256:await sha(payload),size:utf8.encode(payload).length}}};
    const manifest=canonical(h);
    requireValid(utf8.encode(manifest).length<=2097152);
    const rev=await sha(manifest);
    return {meta:{...h,rev},packet:{manifest,payload}};
  }
  function heads(history){
    const parentIds=new Set();
    for(const m of history.values())for(const p of m.parents){
      requireValid(history.has(p),'以前の版を受信中です。そろい次第、自動で再確認します。');
      parentIds.add(p);
    }
    const result=Array.from(history.values()).filter(m=>!parentIds.has(m.rev))
      .sort((a,b)=>order(a.created,b.created)||order(a.rev,b.rev));
    requireValid(result.length||!history.size);
    return result;
  }
  function ancestor(base,h,history){
    const todo=[h.rev],seen=new Set();
    while(todo.length){
      const r=todo.pop();
      if(r===base)return true;
      if(!seen.has(r)){seen.add(r);for(const p of history.get(r).parents)todo.push(p)}
    }
    return false;
  }
  // 'read' and 'write' deal only in the two raw UTF-8 strings of a package.
  // 'commit' atomically updates the binding and (for a pull) the local copy.
  // 'guard' refuses stale reads, including edits while waiting on the picker.
  async function reconcile({id,revs,device,link,local,read,write,commit,guard=()=>{},
      cache=new Map(),resolve=null}){
    requireValid(hex(id,32) && Array.isArray(revs) && revs.every(r=>hex(r,64)) &&
      new Set(revs).size===revs.length,'同期ファイル名を確認できません。');
    const history=new Map();
    let skipped=false, last=null, pushed=0, pulled=0;
    async function load(rev){
      const p=await verify(id,rev,await read(rev));
      cache.set(id+rev,p?.meta||null);
      last=p;
      return p;
    }
    for(const rev of revs){
      const m=cache.has(id+rev)?cache.get(id+rev):(await load(rev))?.meta;
      if(!m)skipped=true;
      else history.set(rev,m);
    }
    if(skipped){requireValid(!link&&!history.size);return {skipped:true}}
    let tips=heads(history);
    if(link?.base)requireValid(history.has(link.base),
      '前回の同期履歴が見つかりません。同じ共有フォルダーか確認してください。');
    requireValid(!link||link.id===id && local && link.local===local.id);
    const incoming=async m=>{
      const item=last?.meta.rev===m.rev?last:await load(m.rev);
      requireValid(item);
      // Old desktop files can omit optional fields normalized on import.
      const normalized=await snapshot(item.doc);
      return {doc:item.doc,title:m.title,digest:normalized.digest};
    };
    async function apply(m,digest,content){
      guard();
      const next={...link,id,local:link?.local||M.uid(),base:m.rev,digest,title:m.title};
      await commit(next,content);
      link=next;
      if(content)pulled++;
    }
    async function publish(title,shot,parents){
      const {meta,packet}=await create(id,device,title,shot,parents);
      guard();
      await write(meta.rev,packet);
      cache.set(id+meta.rev,meta);
      history.set(meta.rev,meta);
      pushed++;
      return meta;
    }
    if(!link){
      if(!tips.length)return {skipped:true};
      const current=await incoming(tips[0]);
      await apply(tips[0],current.digest,current);
    }else{
      const shot=await snapshot(local.doc);
      if(link.digest!==shot.digest || link.title!==local.title || !link.base){
        const identical=tips.find(m=>m.digest===shot.digest && m.title===local.title);
        const match=identical||await publish(local.title,shot,link.base?[link.base]:[]);
        // An edit during the write is a descendant of the published snapshot.
        // Commit only its binding, never replace the newer local text.
        const next={...link,base:match.rev,digest:shot.digest,title:local.title};
        await commit(next);
        link=next;tips=heads(history);
      }
      if(tips.length===1){
        const tip=tips[0];
        requireValid(ancestor(link.base,tip,history),'受信した履歴がつながらないため、原稿を保持しました。');
        if(tip.rev!==link.base){
          const current=await incoming(tip);
          await apply(tip,current.digest,current);
        }
      }
    }
    if(resolve){
      const chosen=tips.find(t=>t.rev===resolve.rev);
      requireValid(chosen && tips.length>1 &&
        canonical(tips.map(t=>t.rev).sort())===canonical([...resolve.expected].sort()),
        '版が更新されました。もう一度、同時編集の一覧で確認してください。');
      const current=await incoming(chosen);
      const merged=await publish(current.title,await snapshot(current.doc),tips.map(t=>t.rev));
      await apply(merged,current.digest,current);
      tips=[merged];
    }
    return {pushed,pulled,link,conflicts:tips.length>1?tips:[]};
  }
  return Object.freeze({snapshot,create,verify,reconcile,canonical,sha,semantic});
})();
