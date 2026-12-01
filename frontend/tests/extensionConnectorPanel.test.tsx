// @vitest-environment jsdom
import React, {act} from 'react';
import {createRoot} from 'react-dom/client';
import {it,expect,vi} from 'vitest';
import ExtensionConnectorPanel from '../src/components/ExtensionConnectorPanel';

it('授权之后仍保留目录并能打开试用；缺失可选策略元数据时不崩溃',async()=>{
  (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;
  const host=document.createElement('div');document.body.append(host);const root=createRoot(host);
  const binding={revision:1,catalog_hash:'x',status:'connected',credential_configured:false,tools:[{name:'read_wiki_structure',inputSchema:{type:'object'}}],approved:[],permitted_tools:['read_wiki_structure']};
  const request=vi.fn(async(path:string)=>path.endsWith('/authorize')?{...binding,revision:2,approved:['read_wiki_structure'],permitted_tools:undefined}:binding);
  try{
    await act(async()=>root.render(<ExtensionConnectorPanel request={request} id="ext-fixture" revision={1}/>));
    await act(async()=>host.querySelector<HTMLInputElement>('input[type=checkbox]')!.click());
    const button=[...host.querySelectorAll('button')].find(b=>b.textContent==='授权选中的工具')!;
    await act(async()=>button.click());
    expect(host.textContent).toContain('试用已授权工具');
    expect(host.querySelector<HTMLInputElement>('input[type=checkbox]')!.disabled).toBe(true);
    expect(request).toHaveBeenCalledWith('/extensions/ext-fixture/connector/authorize','POST',expect.objectContaining({tools:['read_wiki_structure']}));
  }finally{await act(async()=>root.unmount());host.remove();}
});
