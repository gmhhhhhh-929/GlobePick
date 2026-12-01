// @vitest-environment jsdom
import {act} from "react";
import {createRoot} from "react-dom/client";
import {expect,it,vi} from "vitest";
import MyOrders from "../src/components/MyOrders";

const order={order_id:"CENTRAL-AFTER-1",status:"CONFIRMED",version:3,currency:"CNY",total_amount_major:84,shipping_address:"合成地址",created_at:"2026-10-27T00:00:00Z",cancel_reason:null,lines:[],payment_status:"PAID",payment_is_mock:true,can_cancel:false};
const eligibility={order_id:order.order_id,order_revision:3,currency:"CNY",is_mock:true,payment_amount_minor:8400,refunded_amount_minor:0,reserved_amount_minor:0,refundable_amount_minor:8400,can_apply:true,block_reason:null,lines:[{line_id:"line-1",title:"合成杯",unit_price_minor:4200,quantity:2,shipped_quantity:0,cancelled_quantity:0,returned_quantity:0,refundable_amount_minor:8400,reserved_amount_minor:0,max_cancel_quantity:2,max_return_quantity:0,max_refund_quantity:0,units:[{unit_index:0,state:"RESERVED",refundable_amount_minor:4200},{unit_index:1,state:"RESERVED",refundable_amount_minor:4200}]}]};
const sale=(status="REQUESTED",actions=["WITHDRAW"])=>({case_id:"CASE-1",order_id:order.order_id,revision:2,kind:"CANCEL_REFUND",currency:"CNY",amount_minor:4200,provider:"MOCK",is_mock:true,status,lines:[{line_id:"line-1",title:"合成杯",quantity:1,amount_minor:4200}],allowed_actions:actions,reason:"合成售后原因",created_at:"2026-10-27T00:00:00Z"});
async function mount(request:any){
 (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;
 const host=document.createElement("div");document.body.append(host);const root=createRoot(host);
 await act(async()=>root.render(<MyOrders sessionId="session-1" request={request} confirmations={[]} busy={false} error={null} onPrepare={async()=>true} onResolve={async()=>true} onRefresh={async()=>{}}/>));
 return {host,button:(label:string)=>[...host.querySelectorAll("button")].find(button=>button.textContent===label),close:async()=>{await act(async()=>root.unmount());host.remove();}};
}
async function input(host:HTMLElement,label:string,value:string){
 const element=host.querySelector<HTMLInputElement|HTMLTextAreaElement|HTMLSelectElement>(`[aria-label="${label}"]`)!;expect(element).toBeTruthy();
 await act(async()=>{const proto=element.tagName==="TEXTAREA"?HTMLTextAreaElement.prototype:element.tagName==="SELECT"?HTMLSelectElement.prototype:HTMLInputElement.prototype;Object.getOwnPropertyDescriptor(proto,"value")!.set!.call(element,value);element.dispatchEvent(new Event(element.tagName==="SELECT"?"change":"input",{bubbles:true}));});
}
async function submit(host:HTMLElement){await act(async()=>host.querySelector(".aftersale-form")!.dispatchEvent(new Event("submit",{bubbles:true,cancelable:true})));}

it("订单详情内申请按件退款，用中央额度与版本且双击只提交一次",async()=>{
 let cases:any[]=[],finish!:(reply:any)=>void;
 const request=vi.fn(async(path:string,method="GET",body?:any):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[order],total:1};if(path===`/orders/${order.order_id}`)return order;
  if(path.endsWith("/eligibility"))return eligibility;
  if(path===`/orders/${order.order_id}/aftersales`||path.includes("/aftersales?")){if(method==="POST")return await new Promise(resolve=>{finish=resolve;});return {cases,total:cases.length,offset:0,limit:20};}
  throw new Error("意外请求："+path);
 });
 const ui=await mount(request);
 try{
  expect(ui.button("售后与退款")).toBeDefined();await act(async()=>ui.button("售后与退款")!.click());
  expect(ui.host.querySelector('[role="dialog"]')).toBeNull();expect(ui.host.textContent).toContain("可申请额度");expect(ui.host.textContent).toContain("84.00");
  await act(async()=>ui.button("申请售后")!.click());
  await act(async()=>ui.host.querySelector<HTMLInputElement>('[aria-label="选择 合成杯"]')!.click());
  await input(ui.host,"申请金额 合成杯","42");await input(ui.host,"售后原因","暂时不需要了");
  await submit(ui.host);await submit(ui.host);
  const posts=request.mock.calls.filter(call=>call[1]==="POST");expect(posts).toHaveLength(1);
  expect(posts[0][2]).toEqual({request_id:expect.any(String),session_id:"session-1",expected_order_revision:3,kind:"CANCEL_REFUND",lines:[{line_id:"line-1",quantity:1,amount_minor:4200,unit_indices:[0]}],reason:"暂时不需要了"});
  cases=[sale()];await act(async()=>finish({case:cases[0]}));
  expect(ui.host.textContent).toContain("待商家处理");expect(ui.host.textContent).toContain("已支付");expect(ui.host.textContent).toContain("模拟退款");
 }finally{await ui.close();}
});

it("已发货金额补偿允许数量0，不自动计算或批准退款",async()=>{
 const shipped={...eligibility,lines:[{...eligibility.lines[0],max_cancel_quantity:0,max_refund_quantity:2,max_return_quantity:2,shipped_quantity:2}]};
 const request=vi.fn(async(path:string,method="GET",body?:any):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[order],total:1};if(path===`/orders/${order.order_id}`)return order;
  if(path.endsWith("/eligibility"))return shipped;
  if(method==="POST")return {case:{...sale(),kind:"REFUND_ONLY",lines:[{line_id:"line-1",quantity:0,amount_minor:1000}]}};
  return {cases:[],total:0,offset:0,limit:20};
 });
 const ui=await mount(request);
 try{
  expect(ui.button("售后与退款")).toBeDefined();await act(async()=>ui.button("售后与退款")!.click());await act(async()=>ui.button("申请售后")!.click());
  await input(ui.host,"售后类型","REFUND_ONLY");await act(async()=>ui.host.querySelector<HTMLInputElement>('[aria-label="选择 合成杯"]')!.click());
  await input(ui.host,"申请数量 合成杯","0");await input(ui.host,"申请金额 合成杯","10");await input(ui.host,"售后原因","申请金额补偿");await submit(ui.host);
  expect(request.mock.calls.find(call=>call[1]==="POST")?.[2].lines).toEqual([{line_id:"line-1",quantity:0,amount_minor:1000}]);
  expect(request.mock.calls.some(call=>String(call[0]).includes("approve"))).toBe(false);
 }finally{await ui.close();}
});

it("同一售后详情填写退货物流，沿用中央allowed_actions和CAS",async()=>{
 let current:any={...sale("AWAITING_RETURN",["WITHDRAW","SUBMIT_RETURN_SHIPMENT"]),kind:"RETURN_REFUND"};
 const request=vi.fn(async(path:string,method="GET",body?:any):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[order],total:1};if(path===`/orders/${order.order_id}`)return order;if(path.endsWith("/eligibility"))return eligibility;
  if(path.includes(`/orders/${order.order_id}/aftersales`))return {cases:[current],total:1,offset:0,limit:20};
  if(path==="/aftersales/CASE-1/return-shipment"){current={...current,status:"RETURN_IN_TRANSIT",revision:3,allowed_actions:["QUERY"],return_shipment:{carrier:body.carrier,tracking_no:body.tracking_no}};return {case:current};}
  if(path==="/aftersales/CASE-1")return {case:current};throw new Error("意外请求");
 });
 const ui=await mount(request);
 try{
  expect(ui.button("售后与退款")).toBeDefined();await act(async()=>ui.button("售后与退款")!.click());await act(async()=>ui.button("查看进度")!.click());
  await input(ui.host,"退货承运商","合成快递");await input(ui.host,"退货运单号","RETURN-TEST-1");
  await act(async()=>ui.host.querySelector('.aftersale-return-form')!.dispatchEvent(new Event("submit",{bubbles:true,cancelable:true})));
  expect(request.mock.calls.find(call=>call[0]==="/aftersales/CASE-1/return-shipment")?.[2]).toEqual({request_id:expect.any(String),session_id:"session-1",expected_revision:2,carrier:"合成快递",tracking_no:"RETURN-TEST-1"});
  expect(ui.host.textContent).toContain("退货运输中");expect(ui.host.textContent).toContain("RETURN-TEST-1");expect(ui.button("撤回申请")).toBeUndefined();
 }finally{await ui.close();}
});

it("买家可撤回未处理申请，版本由中央详情提供",async()=>{
 let current=sale();
 const request=vi.fn(async(path:string,method="GET",body?:any):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[order],total:1};if(path===`/orders/${order.order_id}`)return order;if(path.endsWith("/eligibility"))return eligibility;
  if(path.includes(`/orders/${order.order_id}/aftersales`))return {cases:[current],total:1,offset:0,limit:20};
  if(path.endsWith("/withdraw")){current={...sale("WITHDRAWN",[]),revision:3};return {case:current};}return {case:current};
 });
 const ui=await mount(request);
 try{
  expect(ui.button("售后与退款")).toBeDefined();await act(async()=>ui.button("售后与退款")!.click());await act(async()=>ui.button("查看进度")!.click());await act(async()=>ui.button("撤回申请")!.click());
  expect(request.mock.calls.find(call=>call[0]==="/aftersales/CASE-1/withdraw")?.[2]).toEqual({request_id:expect.any(String),session_id:"session-1",expected_revision:2});expect(ui.host.textContent).toContain("已撤回");
 }finally{await ui.close();}
});

it("退款汇总与付款事实分开显示，拒绝或在途不会伪装退款成功",async()=>{
 const request=vi.fn(async()=>({orders:[{...order,refund_summary:{currency:"CNY",refunded_amount_minor:1200,processing_amount_minor:500,requested_amount_minor:700,refund_status:"PARTIAL",case_count:3,open_case_count:2}}],total:1}));
 const ui=await mount(request);
 try{expect(ui.host.textContent).toContain("已支付");expect(ui.host.textContent).toContain("已退");expect(ui.host.textContent).toContain("12.00");expect(ui.host.textContent).toContain("退款在途");expect(ui.host.textContent).toContain("5.00");}finally{await ui.close();}
});

it("申请结果未知时锁住原内容并复用同一请求，明确409拒绝后允许修改",async()=>{
 let posts=0;const sent:any[]=[];
 const request=vi.fn(async(path:string,method="GET",body?:any):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[order],total:1};if(path===`/orders/${order.order_id}`)return order;if(path.endsWith("/eligibility"))return eligibility;
  if(method==="POST"){sent.push(body);if(++posts===1)throw new Error("连接中断");if(posts===2)throw Object.assign(new Error("订单已变化，请刷新"),{status:409});return {case:sale()};}
  return {cases:[],total:0,offset:0,limit:20};
 });
 const ui=await mount(request);
 try{
  await act(async()=>ui.button("售后与退款")!.click());await act(async()=>ui.button("申请售后")!.click());await act(async()=>ui.host.querySelector<HTMLInputElement>('[aria-label="选择 合成杯"]')!.click());await input(ui.host,"申请金额 合成杯","42");await input(ui.host,"售后原因","合成申请");await submit(ui.host);
  expect(ui.host.querySelector('fieldset')?.disabled).toBe(true);expect(ui.button("重试原申请")).toBeDefined();await submit(ui.host);expect(sent[1]).toEqual(sent[0]);
  expect(ui.host.querySelector('fieldset')?.disabled).toBe(false);expect(ui.button("提交售后申请")).toBeDefined();
 }finally{await ui.close();}
});

it("售后动作后从同一中央订单刷新汇总，不保留过期申请中金额",async()=>{
 let withdrawn=false;const initial={...order,refund_summary:{currency:"CNY",refunded_amount_minor:0,processing_amount_minor:0,requested_amount_minor:4200,refund_status:"REQUESTED",case_count:1,open_case_count:1}};
 const request=vi.fn(async(path:string,method="GET"):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[initial],total:1};
  if(path===`/orders/${order.order_id}`)return withdrawn?{...initial,refund_summary:{...initial.refund_summary,requested_amount_minor:0,open_case_count:0,refund_status:"NONE"}}:initial;
  if(path.endsWith("/eligibility"))return eligibility;
  if(path.includes(`/orders/${order.order_id}/aftersales`))return {cases:[withdrawn?sale("WITHDRAWN",[]):sale()],total:1,offset:0,limit:20};
  if(method==="POST"){withdrawn=true;return {case:{...sale("WITHDRAWN",[]),revision:3}};}return {case:sale()};
 });
 const ui=await mount(request);
 try{
  expect(ui.host.querySelector('.order-facts')?.textContent).toContain("申请中");await act(async()=>ui.button("售后与退款")!.click());await act(async()=>ui.button("查看进度")!.click());await act(async()=>ui.button("撤回申请")!.click());
  expect(ui.host.querySelector('.order-facts')?.textContent).not.toContain("申请中");expect(request.mock.calls.some(call=>call[0]===`/orders/${order.order_id}`)).toBe(true);
 }finally{await ui.close();}
});

it("退款在途可人工查询同一售后单，不重新申请退款",async()=>{
 let queries=0;
 const request=vi.fn(async(path:string,method="GET"):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[order],total:1};if(path===`/orders/${order.order_id}`)return {...order,refund_summary:{currency:"CNY",refunded_amount_minor:queries>1?4200:0,processing_amount_minor:queries>1?0:4200,requested_amount_minor:0,refund_status:queries>1?"PARTIAL":"PROCESSING",case_count:1,open_case_count:queries>1?0:1}};if(path.endsWith("/eligibility"))return eligibility;
  if(path.includes(`/orders/${order.order_id}/aftersales`))return {cases:[sale("REFUND_PROCESSING",["QUERY"])],total:1,offset:0,limit:20};
  return {case:sale(++queries===1?"REFUND_PROCESSING":"COMPLETED",["QUERY"])};
 });
 const ui=await mount(request);
 try{
  await act(async()=>ui.button("售后与退款")!.click());await act(async()=>ui.button("查看进度")!.click());expect(ui.button("查询退款结果")).toBeDefined();await act(async()=>ui.button("查询退款结果")!.click());
  expect(ui.host.querySelector('[aria-label="售后进度"]')?.textContent).toContain("退款成功");expect(ui.host.querySelector(".order-facts")?.textContent).not.toContain("退款在途");expect(request.mock.calls.every(call=>call[1]!=="POST")).toBe(true);
 }finally{await ui.close();}
});

it("不同售后单相同版本的撤回操作使用各自幂等标识",async()=>{
 const cases=[sale(),{...sale(),case_id:"CASE-2"}];
 const request=vi.fn(async(path:string,method="GET",body?:any):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[order],total:1};if(path===`/orders/${order.order_id}`)return order;if(path.endsWith("/eligibility"))return eligibility;
  if(path.includes(`/orders/${order.order_id}/aftersales`))return {cases,total:2,offset:0,limit:20};
  const current=path.includes("CASE-2")?cases[1]:cases[0];return {case:method==="POST"?{...current,status:"WITHDRAWN",revision:3,allowed_actions:[]}:current};
 });
 const ui=await mount(request);
 try{
  await act(async()=>ui.button("售后与退款")!.click());await act(async()=>ui.button("查看进度")!.click());await act(async()=>ui.button("撤回申请")!.click());
  await act(async()=>[...ui.host.querySelectorAll('button')].filter(button=>button.textContent==="查看进度")[1].click());await act(async()=>ui.button("撤回申请")!.click());
  const posts=request.mock.calls.filter(call=>call[1]==="POST");expect(posts).toHaveLength(2);expect(posts[0][2].request_id).not.toBe(posts[1][2].request_id);
 }finally{await ui.close();}
});

it("同商品已补偿第一件时可选择余额完整的第二件退货",async()=>{
 const eligible={...eligibility,refundable_amount_minor:7400,refunded_amount_minor:1000,lines:[{...eligibility.lines[0],shipped_quantity:2,max_cancel_quantity:0,max_return_quantity:2,max_refund_quantity:2,refundable_amount_minor:7400,units:[{unit_index:0,state:"SHIPPED",refundable_amount_minor:3200,reserved_amount_minor:0},{unit_index:1,state:"SHIPPED",refundable_amount_minor:4200,reserved_amount_minor:0}]}]};
 const request=vi.fn(async(path:string,method="GET",body?:any):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[order],total:1};if(path===`/orders/${order.order_id}`)return order;if(path.endsWith("/eligibility"))return eligible;
  if(method==="POST")return {case:{...sale(),kind:"RETURN_REFUND"}};return {cases:[],total:0,offset:0,limit:20};
 });
 const ui=await mount(request);
 try{
  await act(async()=>ui.button("售后与退款")!.click());await act(async()=>ui.button("申请售后")!.click());await input(ui.host,"售后类型","RETURN_REFUND");await act(async()=>ui.host.querySelector<HTMLInputElement>('[aria-label="选择 合成杯"]')!.click());
  const first=ui.host.querySelector<HTMLInputElement>('[aria-label="选择 合成杯 第1件"]'),second=ui.host.querySelector<HTMLInputElement>('[aria-label="选择 合成杯 第2件"]');expect(first).toBeTruthy();expect(second).toBeTruthy();expect(ui.host.textContent).toContain("32.00");
  await act(async()=>first!.click());await act(async()=>second!.click());await input(ui.host,"申请金额 合成杯","42");await input(ui.host,"售后原因","退回尚未补偿的第二件");await submit(ui.host);
  expect(request.mock.calls.find(call=>call[1]==="POST")?.[2].lines).toEqual([{line_id:"line-1",quantity:1,amount_minor:4200,unit_indices:[1]}]);
 }finally{await ui.close();}
});

it("资金成功但库存待核对时明确退款已成功，不误称资金仍在途",async()=>{
 const current={...sale("REFUND_PROCESSING",["QUERY"]),refund_status:"SUCCEEDED",failure_code:"REFUND_INVENTORY_RECONCILIATION_REQUIRED",failure_message:"退货库存记录待核对"};
 const request=vi.fn(async(path:string):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[order],total:1};if(path===`/orders/${order.order_id}`)return order;if(path.endsWith("/eligibility"))return eligibility;if(path.includes(`/orders/${order.order_id}/aftersales`))return {cases:[current],total:1,offset:0,limit:20};return {case:current};
 });
 const ui=await mount(request);try{await act(async()=>ui.button("售后与退款")!.click());await act(async()=>ui.button("查看进度")!.click());expect(ui.host.querySelector('[aria-label="售后进度"] h4')?.textContent).toContain("退款已成功");expect(ui.host.textContent).toContain("库存记录待核对");}finally{await ui.close();}
});

it.each(["RETURNED","CANCELLED"])("仅退款可申请已%s单件的剩余金额，不再次退库存",async state=>{
 const eligible={...eligibility,refundable_amount_minor:900,lines:[{...eligibility.lines[0],max_cancel_quantity:0,max_return_quantity:0,max_refund_quantity:1,refundable_amount_minor:900,units:[{unit_index:1,state,refundable_amount_minor:900,reserved_amount_minor:0}]}]};
 const request=vi.fn(async(path:string,method="GET",body?:any):Promise<any>=>{
  if(path.startsWith("/orders?"))return {orders:[order],total:1};if(path===`/orders/${order.order_id}`)return order;if(path.endsWith("/eligibility"))return eligible;if(method==="POST")return {case:{...sale(),kind:"REFUND_ONLY",amount_minor:900}};return {cases:[],total:0,offset:0,limit:20};
 });
 const ui=await mount(request);try{
  await act(async()=>ui.button("售后与退款")!.click());await act(async()=>ui.button("申请售后")!.click());await input(ui.host,"售后类型","REFUND_ONLY");await act(async()=>ui.host.querySelector<HTMLInputElement>('[aria-label="选择 合成杯"]')!.click());await input(ui.host,"申请数量 合成杯","1");
  expect(ui.host.querySelector<HTMLInputElement>('[aria-label="选择 合成杯 第2件"]')).toBeTruthy();await input(ui.host,"申请金额 合成杯","9");await input(ui.host,"售后原因","申请该件余款");await submit(ui.host);
  expect(request.mock.calls.find(call=>call[1]==="POST")?.[2].lines).toEqual([{line_id:"line-1",quantity:1,amount_minor:900,unit_indices:[1]}]);
 }finally{await ui.close();}
});
