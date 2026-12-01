// @vitest-environment jsdom
import {act} from "react";
import {createRoot} from "react-dom/client";
import {expect,it,vi} from "vitest";
import ProductDetail from "../src/components/ProductDetail";
import type {ProductCard} from "../src/types";

const product:ProductCard={product_id:"P1001",title:"测试商品",brand:"",category:"旅行装备",origin_country:"CN",price_major:999,currency:"CNY",highlights:[],skus:[{sku_id:"P1001-S1",spec:"来源资料",price_major:999,currency:"CNY",stock:999}],score:1,default_sku_id:"P1001-S1"};

it("商品详情重新读取中央报价，准备下单使用刷新后的价格和库存",async()=>{
 (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;
 const host=document.createElement("div");document.body.append(host);const root=createRoot(host);
 const request=vi.fn(async()=>({items:[{product_id:"P1001",sku_id:"P1001-S1",available:true,item_id:"I1",unit_price_minor:4200,currency:"CNY",stock:3,revision:5}]})),prepare=vi.fn();
 try{
  await act(async()=>root.render(<ProductDetail product={product} busy={false} request={request} onClose={()=>{}} onCompare={()=>{}} onAsk={()=>{}} onPrepare={prepare}/>));
  expect(request).toHaveBeenCalledWith("/offers","POST",{items:[{product_id:"P1001",sku_id:"P1001-S1"}]});
  expect(host.textContent).toContain("42.00");expect(host.textContent).not.toContain("999.00");
  expect(host.textContent).toContain("可用 3");
  await act(async()=>[...host.querySelectorAll("button")].find(button=>button.textContent==="准备下单意向")!.click());
  expect(prepare.mock.calls[0][0].skus[0].price_major).toBe(42);
 }finally{await act(async()=>root.unmount());host.remove();}
});

it("中央报价失败时不能用缓存目录库存继续下单",async()=>{
 (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;
 const host=document.createElement("div");document.body.append(host);const root=createRoot(host);
 try{
  await act(async()=>root.render(<ProductDetail product={product} busy={false} request={async()=>{throw new Error("中央报价不可用");}} onClose={()=>{}} onCompare={()=>{}} onAsk={()=>{}} onPrepare={()=>{}}/>));
  const prepare=[...host.querySelectorAll("button")].find(button=>button.textContent==="准备下单意向")!;
  expect(prepare.disabled).toBe(true);expect(host.textContent).toContain("中央报价不可用");
  expect(host.textContent).not.toContain("999.00");
 }finally{await act(async()=>root.unmount());host.remove();}
});

it("中央日元报价仍按统一两位minor显示，与结账金额一致",async()=>{
 (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;const host=document.createElement('div');document.body.append(host);const root=createRoot(host);
 try{
  await act(async()=>root.render(<ProductDetail product={product} busy={false} request={async()=>({items:[{product_id:'P1001',sku_id:'P1001-S1',available:true,item_id:'I1',unit_price_minor:4200,currency:'JPY',stock:3}]})} onClose={()=>{}} onCompare={()=>{}} onAsk={()=>{}} onPrepare={()=>{}}/>));
  expect(host.querySelector('.detail-price')?.textContent).toBe('JP¥42');
 }finally{await act(async()=>root.unmount());host.remove();}
});

it('商品详情通过既有买家认证请求读取同一中央素材，不把图片写入下单商品快照',async()=>{
 (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;const host=document.createElement('div');document.body.append(host);const root=createRoot(host);
 const asset='asset-'+'a'.repeat(64),prepare=vi.fn();
 const request=vi.fn(async(path:string)=>path==='/offers'?{items:[{product_id:'P1001',sku_id:'P1001-S1',available:true,item_id:'I1',unit_price_minor:1900,currency:'USD',stock:3,media_refs:[{asset_id:asset,item_id:'I1',role:'main'}]}]}:{assetId:asset,itemId:'I1',contentType:'image/png',contentBase64:'aW1hZ2U='});
 try{
  await act(async()=>root.render(<ProductDetail product={product} busy={false} request={request} onClose={()=>{}} onCompare={()=>{}} onAsk={()=>{}} onPrepare={prepare}/>));
  expect(request).toHaveBeenCalledWith(`/shared-media/${asset}?item_id=I1`);
  expect(host.querySelector('img[data-asset-id]')?.getAttribute('src')).toBe('data:image/png;base64,aW1hZ2U=');
  expect(host.textContent).toContain('商家商品图片 · 共享素材');
  await act(async()=>[...host.querySelectorAll('button')].find(button=>button.textContent==='准备下单意向')!.click());
  expect(JSON.stringify(prepare.mock.calls[0][0])).not.toContain('base64');
 }finally{await act(async()=>root.unmount());host.remove();}
});

it('中央图片读取失败时明确展示不可用，不冒用目录示意图',async()=>{
 (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;const host=document.createElement('div');document.body.append(host);const root=createRoot(host);
 const request=async(path:string)=>{if(path!=='/offers')throw new Error('已下架');return {items:[{product_id:'P1001',sku_id:'P1001-S1',available:true,item_id:'I1',unit_price_minor:1900,currency:'USD',stock:3,media_refs:[{asset_id:'asset-'+'a'.repeat(64),item_id:'I1',role:'main'}]}]};};
 try{
  await act(async()=>root.render(<ProductDetail product={product} busy={false} request={request} onClose={()=>{}} onCompare={()=>{}} onAsk={()=>{}} onPrepare={()=>{}}/>));
  expect(host.textContent).toContain('商家商品图片暂不可用');expect(host.querySelector('.detail-thumbnail img')).toBeNull();
 }finally{await act(async()=>root.unmount());host.remove();}
});
