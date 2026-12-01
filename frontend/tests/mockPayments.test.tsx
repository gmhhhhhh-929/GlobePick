// @vitest-environment jsdom
import {act} from "react";
import {createRoot} from "react-dom/client";
import {expect,it,vi} from "vitest";
import MyOrders from "../src/components/MyOrders";

const order={order_id:"CENTRAL-1",status:"CONFIRMED",version:1,currency:"CNY",total_amount_major:84,shipping_address:"合成地址",created_at:"2026-10-27T00:00:00Z",cancel_reason:null,lines:[],payment_status:"UNPAID",fulfillment_status:"UNFULFILLED",can_pay:true,can_cancel:true};
const payment=(status="REQUIRES_CONFIRMATION")=>({payment_id:"PAY-1",order_id:order.order_id,buyer_id:"synthetic-buyer",provider:"MOCK",is_mock:true,status,amount_minor:8400,currency:"CNY",attempt_count:status==="REQUIRES_CONFIRMATION"?0:1,created_at:"2026-10-27T00:00:00Z",updated_at:"2026-10-27T00:00:00Z"});
const paid={...order,payment_status:"PAID",can_pay:false,can_cancel:false,payment_is_mock:true,payment_provider:"MOCK"};
async function mount(request:any){
 (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;
 const host=document.createElement("div");document.body.append(host);const root=createRoot(host);
 await act(async()=>root.render(<MyOrders sessionId="session-1" request={request} confirmations={[]} busy={false} error={null} onPrepare={async()=>true} onResolve={async()=>true} onRefresh={async()=>{}}/>));
 return {host,button:(label:string)=>[...(host.querySelector(".mock-payment-panel")??host).querySelectorAll("button")].find(button=>button.textContent===label),close:async()=>{await act(async()=>root.unmount());host.remove();}};
}

it("仅人工确认模拟付款，金额取服务端且重复点击不会重复提交",async()=>{
 let current=order,finish!:(reply:any)=>void;
 const request=vi.fn(async(path:string,method="GET",body?:Record<string,unknown>):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[current],total:1};
  if(path===`/orders/${order.order_id}/payments`)return method==="POST"?{payment:payment(),order:current,confirmation_required:true}:{payments:[]};
  if(path==="/payments/PAY-1/confirm")return await new Promise(resolve=>{finish=resolve;});
  throw new Error("意外请求");
 });
 const ui=await mount(request);
 try{
  expect(ui.button("模拟付款")).toBeDefined();
  expect(request.mock.calls.every(call=>call[1]!=="POST")).toBe(true);
  await act(async()=>ui.button("模拟付款")!.click());
  expect(ui.host.textContent).toContain("不会产生真实扣款");expect(ui.host.textContent).toContain("84.00");
  expect(ui.host.querySelectorAll("input")).toHaveLength(0);
  await act(async()=>{ui.button("确认模拟付款")!.click();ui.button("确认模拟付款")?.click();});
  const confirms=request.mock.calls.filter(call=>call[0]==="/payments/PAY-1/confirm");
  expect(confirms).toHaveLength(1);expect(confirms[0][2]).toEqual({session_id:"session-1",request_id:expect.any(String)});
  current=paid;await act(async()=>finish({payment:payment("SUCCEEDED"),order:paid}));
  expect(ui.host.textContent).toContain("模拟付款已完成");
  await act(async()=>ui.button("完成")!.click());
  expect(ui.host.textContent).toContain("已支付");expect(ui.host.textContent).toContain("模拟");
  expect(ui.button("取消订单")).toBeUndefined();expect(ui.button("模拟付款")).toBeUndefined();
 }finally{await ui.close();}
});

it("明确失败可人工重试，复用付款单但使用新的确认请求标识",async()=>{
 let count=0;
 const request=vi.fn(async(path:string,method="GET",body?:Record<string,unknown>):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[order],total:1};
  if(path===`/orders/${order.order_id}/payments`)return method==="POST"?{payment:payment(),order,confirmation_required:true}:{payments:[]};
  if(path==="/payments/PAY-1/confirm")return ++count===1?{payment:{...payment("FAILED"),failure_message:"模拟支付未成功"},order}:{payment:payment("SUCCEEDED"),order:paid};
  throw new Error("意外请求");
 });
 const ui=await mount(request);
 try{
  expect(ui.button("模拟付款")).toBeDefined();await act(async()=>ui.button("模拟付款")!.click());
  await act(async()=>ui.button("确认模拟付款")!.click());
  expect(ui.host.textContent).toContain("模拟支付未成功");
  await act(async()=>ui.button("重试模拟付款")!.click());
  const calls=request.mock.calls.filter(call=>call[0]==="/payments/PAY-1/confirm");expect(calls).toHaveLength(2);
  expect(calls[0][2]!.request_id).not.toBe(calls[1][2]!.request_id);
  expect(ui.host.textContent).toContain("模拟付款已完成");
 }finally{await ui.close();}
});

it("结果未知和处理中只查询原付款单，不自动重复确认付款",async()=>{
 let queries=0;
 const request=vi.fn(async(path:string,method="GET",body?:Record<string,unknown>):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[order],total:1};
  if(path===`/orders/${order.order_id}/payments`)return method==="POST"?{payment:payment(),order,confirmation_required:true}:{payments:[]};
  if(path==="/payments/PAY-1/confirm")throw new Error("连接中断");
  if(path==="/payments/PAY-1")return ++queries===1?{payment:payment("PROCESSING"),order}:{payment:payment("SUCCEEDED"),order:paid};
  throw new Error("意外请求");
 });
 const ui=await mount(request);
 try{
  expect(ui.button("模拟付款")).toBeDefined();await act(async()=>ui.button("模拟付款")!.click());
  await act(async()=>ui.button("确认模拟付款")!.click());
  expect(ui.button("确认模拟付款")).toBeUndefined();
  await act(async()=>ui.button("查询付款结果")!.click());
  expect(ui.host.textContent).toContain("付款处理中");
  await act(async()=>ui.button("查询付款结果")!.click());
  expect(ui.host.textContent).toContain("模拟付款已完成");
  expect(request.mock.calls.filter(call=>call[0]==="/payments/PAY-1/confirm")).toHaveLength(1);
 }finally{await ui.close();}
});

it("处理中can_pay=false关闭或刷新后仍能查询原付款单，不能新建付款或自动确认",async()=>{
 const request=vi.fn(async(path:string,method="GET"):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[{...order,can_pay:false,can_cancel:false,payment_block_code:"PAYMENT_PROCESSING"}],total:1};
  if(path===`/orders/${order.order_id}/payments`)return {payments:[payment("PROCESSING")]};
  if(path==="/payments/PAY-1")return {payment:payment("PROCESSING"),order};
  throw new Error("意外请求");
 });
 const ui=await mount(request);
 try{
  expect(ui.button("查询付款结果")).toBeDefined();await act(async()=>ui.button("查询付款结果")!.click());
  expect(ui.host.textContent).toContain("付款处理中");expect(ui.button("确认模拟付款")).toBeUndefined();
  await act(async()=>ui.button("关闭")!.click());
  expect(ui.button("查询付款结果")).toBeDefined();
  await act(async()=>ui.button("查询付款结果")!.click());
  expect(ui.host.textContent).toContain("付款处理中");
  expect(request.mock.calls.every(call=>call[1]!=="POST")).toBe(true);
 }finally{await ui.close();}
});

it("库存待核对历史订单提示不可付款，加载页面不会自动支付",async()=>{
 const request=vi.fn(async()=>({orders:[{...order,can_pay:false,payment_block_reason:"历史订单库存预留待核对，暂不能付款"}],total:1}));
 const ui=await mount(request);
 try{
  expect(ui.host.textContent).toContain("库存预留待核对");expect(ui.button("模拟付款")).toBeUndefined();expect(request).toHaveBeenCalledTimes(1);
 }finally{await ui.close();}
});

it("已支付订单即使旧取消标记缺失也不提供原取消操作",async()=>{
 const request=vi.fn(async()=>({orders:[{...paid,can_cancel:undefined}],total:1}));
 const ui=await mount(request);
 try{expect(ui.host.textContent).toContain("已支付");expect(ui.button("取消订单")).toBeUndefined();}
 finally{await ui.close();}
});

it("日元付款金额遵循中央统一两位minor合同，不按币种重新解释单位",async()=>{
 const request=vi.fn(async(path:string,method="GET"):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[{...order,currency:"JPY"}],total:1};
  if(path===`/orders/${order.order_id}/payments`)return method==="POST"?{payment:{...payment(),currency:"JPY"},order:{...order,currency:"JPY"},confirmation_required:true}:{payments:[]};
  throw new Error("意外请求");
 });
 const ui=await mount(request);
 try{
  await act(async()=>ui.button("模拟付款")!.click());
  expect(ui.host.querySelector(".mock-payment-amount")?.textContent).toBe("JP¥84");
 }finally{await ui.close();}
});
