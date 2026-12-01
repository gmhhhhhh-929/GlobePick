// @vitest-environment jsdom
import {act} from "react";
import {createRoot} from "react-dom/client";
import {expect,it,vi} from "vitest";
import MyOrders from "../src/components/MyOrders";
import type {TradeConfirmation} from "../src/types";
it("订单筛选、详情、取消先准备确认单，不能直接扣改账本",async()=>{
 (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;
 const host=document.createElement("div");document.body.append(host);const root=createRoot(host);
 const request=vi.fn(async(path:string)=>({orders:path.includes("CANCELLED")?[]:[{order_id:"GBX-1",status:"CONFIRMED",currency:"CNY",total_amount_major:129,shipping_address:"测试收货地",created_at:"2026-09-09T00:00:00Z",cancel_reason:null,lines:[{sku_id:"s1",title:"背包",quantity:1,unit_price_major:129}]}],total:1}));
 const prepare=vi.fn(async()=>true),resolve=vi.fn(async()=>true);
 const btn=(s:string)=>[...host.querySelectorAll('button')].find(b=>b.textContent===s)!;
 try{
 await act(async()=>root.render(<MyOrders request={request} confirmations={[]} busy={false} error={null} onPrepare={prepare} onResolve={resolve} onRefresh={async()=>{}}/>));
 expect(host.textContent).toContain("GBX-1");
 await act(async()=>btn("订单详情").click());expect(host.textContent).toContain("测试收货地");
 await act(async()=>btn("取消订单").click());
 const input=host.querySelector('input')!;
 await act(async()=>{Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value')!.set!.call(input,'改变计划');input.dispatchEvent(new Event('input',{bubbles:true}));});
 await act(async()=>host.querySelector('form')!.dispatchEvent(new Event('submit',{bubbles:true,cancelable:true})));
 expect(prepare).toHaveBeenCalledWith('GBX-1','改变计划');expect(resolve).not.toHaveBeenCalled();
 await act(async()=>btn("已取消").click());expect(request.mock.calls.at(-1)![0]).toContain('status=CANCELLED');expect(host.textContent).toContain('暂时没有这类订单');
 }finally{await act(async()=>root.unmount());host.remove();}
});

it("取消筛选结果最后一页的唯一订单后，自动回到仍有订单的一页",async()=>{
 (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;
 const host=document.createElement("div");document.body.append(host);const root=createRoot(host);
 let total=11;
 const request=vi.fn(async(path:string)=>{
  const offset=Number(new URL(path,"http://test").searchParams.get("offset"));
  return {total,orders:Array.from({length:Math.max(0,Math.min(10,total-offset))},(_,i)=>({
   order_id:"GBX-"+(offset+i),status:"CONFIRMED",currency:"CNY",total_amount_major:99,
   shipping_address:"测试收货地",created_at:"2026-09-09T00:00:00Z",cancel_reason:null,lines:[]
  }))};
 });
 const confirmation:TradeConfirmation={
  confirmation_id:"c",operation_id:"op",action:"cancel",buyer_id:"test",session_id:"s",
  snapshot_hash:"hash",status:"pending",expired:false,expires_at:new Date(Date.now()+60000).toISOString(),result:null,
  payload:{order_id:"GBX-10",reason:"调整计划",items:[],total_amount_minor:9900,currency:"CNY",
   amount_scope:"merchandise_only",order_kind:"purchase_intent",
   shipping_address:{recipient_name:"测试",country:"CN",state:"",city:"",address_line:"测试地址",postal_code:"",phone:""}}
 };
 const btn=(s:string)=>[...host.querySelectorAll("button")].find(b=>b.textContent===s)!;
 try{
  await act(async()=>root.render(<MyOrders request={request} confirmations={[confirmation]} busy={false} error={null}
   onPrepare={async()=>true} onResolve={async()=>{total=10;return true;}} onRefresh={async()=>{}}/>));
  await act(async()=>btn("已确认").click());
  await act(async()=>btn("下一页").click());
  expect(host.querySelector(".order-card h2")!.textContent).toBe("GBX-10");
  await act(async()=>btn("确认取消意向单").click());
  expect(host.querySelector(".order-card h2")?.textContent).toBe("GBX-0");
  expect(host.querySelectorAll(".order-card")).toHaveLength(10);
  expect(request.mock.calls.at(-1)![0]).toContain("offset=0");
 }finally{await act(async()=>root.unmount());host.remove();}
});

it("中央订单显示同一订单号、付款和包裹回执，已出库不能直接取消",async()=>{
 (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;
 const host=document.createElement("div");document.body.append(host);const root=createRoot(host);
 const request=vi.fn(async()=>({total:1,orders:[{order_id:"CENTRAL-O1",status:"CONFIRMED",currency:"CNY",total_amount_major:42,shipping_address:"测试地址",created_at:"2026-10-27T00:00:00Z",cancel_reason:null,lines:[],payment_status:"PAID",fulfillment_status:"SHIPPED",can_cancel:false,shipments:[{id:"CENTRAL-S1",carrier:"测试物流",tracking_no:"TRACK-123",physical_status:"DISPATCHED",tracking_status:"运输中",dispatched_at:"2026-10-27T01:00:00Z"}]}]}));
 try{
  await act(async()=>root.render(<MyOrders request={request} confirmations={[]} busy={false} error={null} onPrepare={async()=>true} onResolve={async()=>true} onRefresh={async()=>{}}/>));
  expect(host.textContent).toContain("CENTRAL-O1");
  expect(host.textContent).toContain("已支付");
  expect(host.textContent).toContain("已发货");
  expect([...host.querySelectorAll("button")].some(button=>button.textContent==="取消订单")).toBe(false);
  await act(async()=>[...host.querySelectorAll("button")].find(button=>button.textContent==="订单详情")!.click());
  expect(host.textContent).toContain("TRACK-123");expect(host.textContent).toContain("测试物流");
  expect(host.textContent).not.toContain("尚未接入支付和物流");
 }finally{await act(async()=>root.unmount());host.remove();}
});

it("未付款显示中央发货承诺，尚未起算截止时间",async()=>{
 (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;const host=document.createElement('div');document.body.append(host);const root=createRoot(host);
 const order={order_id:'UNPAID-PROMISE',status:'CONFIRMED',currency:'CNY',total_amount_major:42,shipping_address:'合成地址',created_at:'2026-10-28T00:00:00Z',cancel_reason:null,lines:[],payment_status:'UNPAID',dispatch_within_hours:24,shipping_deadline:null};
 try{await act(async()=>root.render(<MyOrders request={async()=>({orders:[order],total:1})} confirmations={[]} busy={false} error={null} onPrepare={async()=>true} onResolve={async()=>true} onRefresh={async()=>{}}/>));await act(async()=>[...host.querySelectorAll('button')].find(button=>button.textContent==='订单详情')!.click());expect(host.textContent).toContain('付款后24小时内发货');expect(host.textContent).not.toContain('发货截止：');expect(host.textContent).not.toContain('付款时间：');}finally{await act(async()=>root.unmount());host.remove();}
});

it("售后数量为0不在订单列表或详情泄漏裸数字",async()=>{
 (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;const host=document.createElement('div');document.body.append(host);const root=createRoot(host);
 const order={order_id:'NO-AFTERSALES',status:'CONFIRMED',currency:'CNY',total_amount_major:42,shipping_address:'合成地址',created_at:'2026-10-28T00:00:00Z',cancel_reason:null,lines:[],payment_status:'UNPAID',aftersales:[],refund_summary:{currency:'CNY',refunded_amount_minor:0,processing_amount_minor:0,requested_amount_minor:0,case_count:0,open_case_count:0,refund_status:'NONE'}};
 try{await act(async()=>root.render(<MyOrders request={async()=>({orders:[order],total:1})} confirmations={[]} busy={false} error={null} onPrepare={async()=>true} onResolve={async()=>true} onRefresh={async()=>{}}/>));await act(async()=>[...host.querySelectorAll('button')].find(button=>button.textContent==='订单详情')!.click());const walker=document.createTreeWalker(host,NodeFilter.SHOW_TEXT);const bare:string[]=[];let node:Node|null;while((node=walker.nextNode()))if(node.textContent?.trim()==='0')bare.push(node.textContent);expect(bare).toEqual([]);expect(host.querySelector('[aria-label="售后与退款详情"]')).toBeNull();}finally{await act(async()=>root.unmount());host.remove();}
});

it.each([{status:'CANCELLED',payment_status:'UNPAID',dispatch_within_hours:24},{status:'CONFIRMED',payment_status:'UNPAID',dispatch_within_hours:undefined}])("已取消或未提供承诺时不补造24小时承诺 %j",async facts=>{
 (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;const host=document.createElement('div');document.body.append(host);const root=createRoot(host);
 const order={order_id:'NO-PROMISE',currency:'CNY',total_amount_major:42,shipping_address:'合成地址',created_at:'2026-10-28T00:00:00Z',cancel_reason:null,lines:[],shipping_deadline:null,...facts};
 try{await act(async()=>root.render(<MyOrders request={async()=>({orders:[order],total:1})} confirmations={[]} busy={false} error={null} onPrepare={async()=>true} onResolve={async()=>true} onRefresh={async()=>{}}/>));await act(async()=>[...host.querySelectorAll('button')].find(button=>button.textContent==='订单详情')!.click());expect(host.textContent).not.toContain('付款后24小时内发货');expect(host.textContent).not.toContain('发货截止：');}finally{await act(async()=>root.unmount());host.remove();}
});
