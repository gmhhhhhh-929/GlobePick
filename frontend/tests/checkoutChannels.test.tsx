// @vitest-environment jsdom
import {act} from "react";
import {createRoot} from "react-dom/client";
import {renderToStaticMarkup} from "react-dom/server";
import {expect,it,vi} from "vitest";
import OrderIntentForm from "../src/components/OrderIntentForm";
import ConfirmationCards from "../src/components/ConfirmationCards";
import MyOrders from "../src/components/MyOrders";
import type {ProductCard} from "../src/types";
const channels=[{shop_id:"shop-amazon",platform:"Amazon",shop_name:"合成Amazon店",site:"US"},{shop_id:"shop-shopee",platform:"Shopee",shop_name:"合成Shopee店",site:"SG"}];
const product:ProductCard={product_id:"P1",title:"合成商品",brand:"",category:"旅行",origin_country:"CN",price_major:42,currency:"CNY",highlights:[],ships_to:["CN"],source_platform:"TikTok Shop",skus:[{sku_id:"S1",spec:"来源资料",price_major:42,currency:"CNY",stock:3}],score:1};
async function set(host:HTMLElement,name:string,value:string){const element=host.querySelector<HTMLInputElement|HTMLSelectElement|HTMLTextAreaElement>(`[name="${name}"]`)!;expect(element).toBeTruthy();await act(async()=>{const prototype=element.tagName==="SELECT"?HTMLSelectElement.prototype:element.tagName==="TEXTAREA"?HTMLTextAreaElement.prototype:HTMLInputElement.prototype;Object.getOwnPropertyDescriptor(prototype,"value")!.set!.call(element,value);element.dispatchEvent(new Event(element.tagName==="SELECT"?"change":"input",{bubbles:true}));});}
async function setup(items:any[]=channels,fail=false){
 (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;const host=document.createElement('div');document.body.append(host);const root=createRoot(host),prepare=vi.fn(async()=>true);
 const request=vi.fn(async()=>{if(fail)throw new Error('中央店铺暂不可读');return {items:[{product_id:"P1",sku_id:"S1",available:true,unit_price_minor:4200,currency:"CNY",stock:3,sales_channels:items}]};});
 await act(async()=>root.render(<OrderIntentForm product={product} skuId="S1" busy={false} error={null} request={request} onPrepare={prepare} onClose={()=>{}}/>));
 return {host,prepare,request,submit:async()=>{await act(async()=>host.querySelector('form')!.dispatchEvent(new Event('submit',{bubbles:true,cancelable:true})));},close:async()=>{await act(async()=>root.unmount());host.remove();}};
}
async function address(host:HTMLElement){await set(host,'recipient_name','合成买家');await set(host,'city','上海');await set(host,'address_line','合成测试地址');}

it("多销售店铺必须由买家显式选，不采信商品目录轮转平台标签",async()=>{
 const ui=await setup();try{
  const select=ui.host.querySelector<HTMLSelectElement>('[name="shop_id"]');expect(select).toBeTruthy();expect(select!.value).toBe('');expect(ui.host.textContent).toContain('合成Amazon店');expect(ui.host.textContent).not.toContain('TikTok Shop');
  await address(ui.host);await ui.submit();expect(ui.prepare).not.toHaveBeenCalled();
  await set(ui.host,'shop_id','shop-shopee');await ui.submit();expect(ui.prepare).toHaveBeenCalledTimes(1);expect(ui.prepare.mock.calls[0][0]).toMatchObject({shop_id:'shop-shopee',items:[{product_id:'P1',sku_id:'S1',quantity:1}]});expect(ui.prepare.mock.calls[0][0]).not.toHaveProperty('platform');
 }finally{await ui.close();}
});
it("唯一有效销售店铺可自动选，无有效店铺或读取失败不生成确认",async()=>{
 const unique=await setup([channels[0]]);try{await address(unique.host);await unique.submit();expect(unique.prepare.mock.calls[0]?.[0]).toHaveProperty('shop_id','shop-amazon');}finally{await unique.close();}
 for(const fail of [false,true]){const ui=await setup([],fail);try{expect(ui.host.querySelector<HTMLButtonElement>('[type="submit"]')?.disabled).toBe(true);await address(ui.host);await ui.submit();expect(ui.prepare).not.toHaveBeenCalled();expect(ui.host.textContent).toContain(fail?'中央店铺暂不可读':'暂无可用销售店铺');}finally{await ui.close();}}
});
it("确认卡使用中央冻结的平台店铺快照且说明本地模拟订单",()=>{
 const card:any={confirmation_id:'C1',operation_id:'OP',action:'create',buyer_id:'B',session_id:'S',snapshot_hash:'hash',expires_at:'2099-10-27T00:00:00Z',expired:false,status:'pending',result:null,payload:{items:[{product_id:'P1',sku_id:'S1',title:'合成商品',unit_price_minor:4200,currency:'CNY',quantity:1}],shipping_address:{recipient_name:'合成买家',country:'CN',state:'上海',city:'上海',address_line:'合成测试地址',postal_code:'200000',phone:''},total_amount_minor:4200,currency:'CNY',amount_scope:'merchandise_only',order_kind:'purchase_intent',sales_channel:{...channels[1],revision:3}}};
 const html=renderToStaticMarkup(<ConfirmationCards confirmations={[card]} busy={false} error={null} onResolve={()=>{}} onCancelOrder={()=>{}} onRefresh={()=>{}}/>);
 expect(html).toContain('Shopee');expect(html).toContain('合成Shopee店');expect(html).toContain('本地模拟订单');expect(html).not.toContain('TikTok Shop');
});
it("订单展示实际店铺及服务端发货期限，缺来源历史订单诚实待关联",async()=>{
 (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;const host=document.createElement('div');document.body.append(host);const root=createRoot(host);
 const known={order_id:'KNOWN',status:'CONFIRMED',currency:'CNY',total_amount_major:42,shipping_address:'合成地址',created_at:'2026-10-27T00:00:00Z',cancel_reason:null,lines:[],platform:'Amazon',shop:'合成Amazon店',shop_id:'shop-amazon',site:'US',channel_mode:'LOCAL_MOCK_ORDER',paid_at:'2026-10-27T00:00:00Z',shipping_deadline:'2026-10-28T00:00:00Z',dispatch_within_hours:24};
 try{await act(async()=>root.render(<MyOrders request={async()=>({orders:[known,{...known,order_id:'LEGACY',platform:'',shop:'销售店铺待关联',shop_id:null,shipping_deadline:null}],total:2})} confirmations={[]} busy={false} error={null} onPrepare={async()=>true} onResolve={async()=>true} onRefresh={async()=>{}}/>));expect(host.textContent).toContain('Amazon');expect(host.textContent).toContain('合成Amazon店');expect(host.textContent).toContain('销售店铺待关联');await act(async()=>[...host.querySelectorAll('button')].find(button=>button.textContent==='订单详情')!.click());expect(host.textContent).toContain('发货截止');expect(host.textContent).toContain('24小时内发货');}finally{await act(async()=>root.unmount());host.remove();}
});
