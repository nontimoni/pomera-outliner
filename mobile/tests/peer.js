// Synthetic headless peer used by loopback.py. zipfile substitutes for Android SAF.
const fs=require('node:fs'),path=require('node:path'),cp=require('node:child_process');
if(!globalThis.crypto)globalThis.crypto=require('node:crypto').webcrypto;
require('../src/model.js');require('../src/exchange.js');
const [root,state,edit,append]=process.argv.slice(2), M=Manuscript;
function zip(script,filename,data){
  return cp.execFileSync('python3',['-c','import sys,zipfile,json\np=sys.argv[1]\n'+script,filename],
    {encoding:'utf8',input:data,maxBuffer:32*1024*1024});
}
async function run(){
  const file=path.join(state,'peer.json');
  const data=fs.existsSync(file)?JSON.parse(fs.readFileSync(file,'utf8')):
    {device:{name:'Android',id:M.uid()},docs:{}};
  if(edit){
    const doc=data.docs[edit].local.doc;
    doc.nodes[doc.selected_id].text+=append;
  }
  const ids=fs.readdirSync(root).filter(x=>/^[0-9a-f]{32}$/.test(x));
  for(const id of ids){
    const dir=path.join(root,id), pack=rev=>path.join(dir,rev+'.pmsync');
    const revs=fs.readdirSync(dir).filter(f=>f.endsWith('.pmsync')).map(f=>f.slice(0,-7));
    const result=await Exchange.reconcile({id,revs,device:data.device,...data.docs[id],
      read:rev=>JSON.parse(zip('with zipfile.ZipFile(p) as z:\n print(json.dumps(dict(manifest=z.read("manifest.json").decode(),payload=z.read("payload/document.json").decode())))',pack(rev))),
      write:(rev,packet)=>zip('d=json.load(sys.stdin)\nwith zipfile.ZipFile(p,"x",zipfile.ZIP_DEFLATED) as z:\n z.writestr("manifest.json",d["manifest"]);z.writestr("payload/document.json",d["payload"])',pack(rev),JSON.stringify(packet)),
      commit:(link,doc)=>{data.docs[id]={link,local:doc?{id:link.local,doc:doc.doc,title:doc.title}:data.docs[id].local}}
    });
    if(!result.skipped)data.docs[id].conflicts=result.conflicts.length;
  }
  fs.writeFileSync(file,JSON.stringify(data));
  console.log(JSON.stringify(Object.entries(data.docs).map(([id,{local,conflicts}])=>
    ({id,title:local.title,kind:local.doc.kind,text:local.doc.nodes[local.doc.selected_id].text,conflicts}))));
}
run().catch(e=>{console.error(e);process.exitCode=1});
