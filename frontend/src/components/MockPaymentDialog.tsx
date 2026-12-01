import { useEffect, useRef, useState } from "react";
import Modal from "./Modal";
import { money } from "./ProductCards";
import "./mockPayment.css";

type PaymentStatus="REQUIRES_CONFIRMATION"|"PROCESSING"|"SUCCEEDED"|"FAILED"|"CANCELLED";
interface Payment {payment_id:string;order_id:string;provider:"MOCK";is_mock:true;status:PaymentStatus;amount_minor:number;currency:string;attempt_count:number;created_at?:string;updated_at?:string;failure_message?:string}
export interface PaymentOrder {order_id:string;payment_status?:string;can_pay?:boolean;can_cancel?:boolean;payment_is_mock?:boolean;payment_provider?:string;payment_block_reason?:string|null;payment_block_code?:string|null}
type Request=(path:string,method?:string,body?:Record<string,unknown>)=>Promise<any>;
const states:Record<PaymentStatus,string>={REQUIRES_CONFIRMATION:"请确认模拟付款",PROCESSING:"付款处理中",SUCCEEDED:"模拟付款已完成",FAILED:"模拟付款未成功",CANCELLED:"付款单已取消"};
function readPayment(value:any,orderId:string):Payment{
 if(!value||value.order_id!==orderId||typeof value.payment_id!=="string"||!value.payment_id||value.provider!=="MOCK"||value.is_mock!==true||!Object.prototype.hasOwnProperty.call(states,value.status)||typeof value.amount_minor!=="number"||!Number.isSafeInteger(value.amount_minor)||value.amount_minor<=0||typeof value.currency!=="string"||!/^[A-Z]{3}$/.test(value.currency)||!Number.isSafeInteger(value.attempt_count)||value.attempt_count<0)throw new Error("服务未返回有效的模拟付款单");
 return value;
}

export default function MockPaymentDialog({orderId,sessionId,request,onOrder,onClose}:{orderId:string;sessionId:string;request:Request;onOrder:(order:PaymentOrder)=>void;onClose:()=>void}){
 const [payment,setPayment]=useState<Payment|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState(""),[unknown,setUnknown]=useState(false),[loadFailed,setLoadFailed]=useState(false);
 const inFlight=useRef(false),mounted=useRef(true),prepareKey=useRef(crypto.randomUUID()),confirmKey=useRef<string>(),onOrderRef=useRef(onOrder);
 onOrderRef.current=onOrder;
 function accept(reply:any){
  const current=readPayment(reply?.payment,orderId);
  if(!reply.order||reply.order.order_id!==orderId||(current.status==="SUCCEEDED"&&reply.order.payment_status!=="PAID"))throw new Error("付款结果与订单状态不一致，请查询确认");
  if(!mounted.current)return;
  setPayment(current);setUnknown(false);setLoadFailed(false);
  if(current.status==="FAILED")confirmKey.current=undefined;
  onOrderRef.current(reply.order);
 }
 async function run(action:()=>Promise<void>,onFailure:()=>void){
  if(inFlight.current)return;
  inFlight.current=true;setBusy(true);setError("");
  try{await action();}catch(failure){if(mounted.current){setError(failure instanceof Error?failure.message:"暂时无法读取付款结果");onFailure();}}
  finally{inFlight.current=false;if(mounted.current)setBusy(false);}
 }
 async function load(){
  await run(async()=>{
   const history=await request(`/orders/${encodeURIComponent(orderId)}/payments`);
   if(!Array.isArray(history.payments))throw new Error("付款记录格式无效");
   const existing=history.payments.filter((row:any)=>row?.status!=="CANCELLED").sort((a:any,b:any)=>(Date.parse(b.updated_at||b.created_at)||0)-(Date.parse(a.updated_at||a.created_at)||0))[0];
   if(existing){const current=readPayment(existing,orderId);accept(await request(`/payments/${encodeURIComponent(current.payment_id)}`));}
   else accept(await request(`/orders/${encodeURIComponent(orderId)}/payments`,"POST",{request_id:prepareKey.current,session_id:sessionId}));
  },()=>setLoadFailed(true));
 }
 useEffect(()=>{mounted.current=true;void load();return()=>{mounted.current=false;};},[orderId,request]);
 async function confirm(){
  if(!payment||unknown||!["REQUIRES_CONFIRMATION","FAILED"].includes(payment.status))return;
  confirmKey.current??=crypto.randomUUID();
  await run(async()=>accept(await request(`/payments/${encodeURIComponent(payment.payment_id)}/confirm`,"POST",{request_id:confirmKey.current,session_id:sessionId})),()=>setUnknown(true));
 }
 async function query(){
  if(!payment)return;
  await run(async()=>accept(await request(`/payments/${encodeURIComponent(payment.payment_id)}`)),()=>setUnknown(true));
 }
 // 中央当前合同统一以两位 minor 存储，不按币种精度重新解释。
 const amount=payment?money(payment.amount_minor/100,payment.currency):"读取中";
 const close=()=>{if(!inFlight.current)onClose();};
 return <Modal title="模拟付款" onClose={close}>
  <section className="mock-payment-panel" aria-label="订单模拟付款">
   <header><span className="mock-payment-badge">模拟支付</span><h2>{payment?states[payment.status]:"读取付款单"}</h2><p>不会产生真实扣款，无需填写银行卡或支付账户。</p></header>
   <dl><div><dt>订单号</dt><dd>{orderId}</dd></div><div><dt>付款金额</dt><dd className="mock-payment-amount">{amount}</dd></div>{payment&&<div><dt>付款单</dt><dd>{payment.payment_id}</dd></div>}</dl>
   {busy&&<p role="status">正在核对付款状态…</p>}
   {error&&<p className="mock-payment-error" role="alert">{error}</p>}
   {unknown&&<p>提交结果尚未确认，请查询原付款单。</p>}
   {payment?.status==="FAILED"&&<p className="mock-payment-error">{payment.failure_message||"模拟支付未成功，可以人工重试。"}</p>}
   {payment?.status==="PROCESSING"&&<p>付款仍在处理中，请查询结果。</p>}
   <footer>
    {loadFailed&&!payment&&<button type="button" disabled={busy} onClick={()=>void load()}>重试获取付款单</button>}
    {payment&&(unknown||payment.status==="PROCESSING")&&<button className="primary" type="button" disabled={busy} onClick={()=>void query()}>查询付款结果</button>}
    {payment&&!unknown&&["REQUIRES_CONFIRMATION","FAILED"].includes(payment.status)&&<button className="primary" type="button" disabled={busy||!sessionId} onClick={()=>void confirm()}>{payment.status==="FAILED"?"重试模拟付款":"确认模拟付款"}</button>}
    <button type="button" disabled={busy} onClick={close}>{payment?.status==="SUCCEEDED"?"完成":"关闭"}</button>
   </footer>
  </section>
 </Modal>;
}
