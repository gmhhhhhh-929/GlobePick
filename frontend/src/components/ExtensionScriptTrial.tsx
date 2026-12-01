import { useState } from 'react';
import type { WorkspaceRequest } from './BuyerWorkspace';
type Script = {id:string;description:string;examples:{input:Record<string,unknown>}[]};
export default function ExtensionScriptTrial({request,id,revision,component,scripts,busy}:{request:WorkspaceRequest;id:string;revision:number;component:string;scripts:Script[];busy:boolean}) {
  const [selected,setSelected]=useState(scripts[0]?.id??''),[input,setInput]=useState(JSON.stringify(scripts[0]?.examples[0]?.input??{},null,2));
  const [working,setWorking]=useState(false),[result,setResult]=useState(''),[error,setError]=useState('');
  return <section className="extension-connection"><h3>隔离试用脚本</h3><select aria-label="组件脚本" value={selected} onChange={e=>{setSelected(e.target.value);setInput(JSON.stringify(scripts.find(s=>s.id===e.target.value)?.examples[0]?.input??{},null,2));}}>{scripts.map(s=><option key={s.id} value={s.id}>{s.id} · {s.description}</option>)}</select><textarea aria-label="组件脚本输入" rows={3} value={input} onChange={e=>setInput(e.target.value)}/><button disabled={working||busy} onClick={async()=>{setWorking(true);setError('');try{const data=await request(`/extensions/${id}/try-script`,'POST',{expected_revision:revision,component,script_id:selected,input:JSON.parse(input)});setResult(JSON.stringify(data,null,2));}catch(e){setError(e instanceof Error?e.message:'执行失败');}finally{setWorking(false);}}}>{working?'执行中…':'在沙箱中试用'}</button>{error&&<p role="alert" className="extensions-error">{error}</p>}{result&&<pre>{result}</pre>}</section>;
}
