// Each committed transaction replaces both the manuscript and its shelf entry.
// Links stay private. Keeping the link after local deletion prevents re-import.
const Vault = (() => {
  let db;
  const open = () => new Promise((resolve, reject) => {
    const q = indexedDB.open('pomera-android', 2);
    q.onupgradeneeded = e => {
      if(e.oldVersion<1)for(const key of ['entries','docs'])q.result.createObjectStore(key,{keyPath:'id'});
      if(e.oldVersion<2){
        const links=q.result.createObjectStore('links',{keyPath:['folder','id']});
        links.createIndex('byFolder','folder');
        links.createIndex('byLocal',['folder','local'],{unique:true});
        q.result.createObjectStore('preferences');
        q.result.createObjectStore('history',{keyPath:['folder','key']}).createIndex('byFolder','folder');
      }
    };
    q.onerror = q.onblocked = () => reject(new Error('端末の保存領域を開けません。'));
    q.onsuccess = () => { db=q.result; db.onversionchange=()=>db.close(); resolve(); };
  });
  function transaction(stores, mode, work) {
    return new Promise((resolve,reject) => {
      const t=db.transaction(stores,mode);
      t.onabort=()=>reject(t.error || Error('保存が中断されました。'));
      try {
        const request=work(t);
        t.oncomplete=()=>resolve(request && request.result);
      } catch(error) { t.abort(); reject(error); }
    });
  }
  const modify=work=>transaction(['entries','docs'],'readwrite',work);
  function save(t,r){
    r.stamp=Manuscript.uid();
    const d=r.doc;
    t.objectStore('docs').put(r);
    t.objectStore('entries').put({id:r.id,title:r.title,when:r.when,trash:r.trash||false,
      kind:d.kind,mode:d.appearance.writing_mode,pinned:!!r.pinned,localOnly:!!r.localOnly,stamp:r.stamp});
  }
  return {
    open,
    entries:()=>transaction(['entries'],'readonly', t=>t.objectStore('entries').getAll()),
    get:id=>transaction(['docs'],'readonly', t=>t.objectStore('docs').get(id)),
    put:r=>modify(t=>save(t,r)),
    remove:id=>modify(t=>{for(const store of ['docs','entries']) t.objectStore(store).delete(id);}),
    syncConfig:()=>transaction(['preferences'],'readonly',t=>t.objectStore('preferences').get('sync')),
    configure:c=>transaction(['preferences'],'readwrite',t=>t.objectStore('preferences').put(c,'sync')),
    links:folder=>transaction(['links'],'readonly',t=>t.objectStore('links').index('byFolder').getAll(folder)),
    history:folder=>transaction(['history'],'readonly',t=>t.objectStore('history').index('byFolder').getAll(folder)),
    remember:rows=>transaction(['history'],'readwrite',t=>{
      const history=t.objectStore('history');
      for(const row of rows)history.put(row);
    }),
    saveLink:b=>transaction(['links'],'readwrite',t=>t.objectStore('links').put(b)),
    receive:(r,b)=>transaction(['docs','entries','links'],'readwrite',t=>{
      save(t,r);t.objectStore('links').put(b);
    })
  };
})();
