import { useCallback, useEffect, useRef, useState } from "react";
import ConfirmationCards from "./ConfirmationCards";
import MockPaymentDialog, {type PaymentOrder} from "./MockPaymentDialog";
import OrderAftersales, {RefundFacts,type RefundSummary} from "./OrderAftersales";
import type { TradeConfirmation } from "../types";
import { money, ProductImage } from "./ProductCards";
import "./buyerWorkspace.css";
import "./myOrders.css";

type Order = {order_id:string;status:string;shop_id?:string|null;platform?:string;shop?:string;site?:string;channel_mode?:string;paid_at?:string|null;shipping_deadline?:string|null;dispatch_within_hours?:number;currency:string;total_amount_major:number;shipping_address:string;created_at:string;cancel_reason:string|null;payment_status?:string;fulfillment_status?:string;refund_summary?:RefundSummary;aftersales?:{case_id:string}[];can_cancel?:boolean;can_pay?:boolean;payment_block_reason?:string|null;payment_block_code?:string|null;payment_is_mock?:boolean;payment_provider?:string;shipments?:{id:string;carrier?:string;tracking_no?:string;physical_status?:string;dispatched_at?:string;tracking_status?:string}[];lines:{sku_id:string;title:string;quantity:number;unit_price_major:number}[]};
type Props = {sessionId?:string;request:(path:string,method?:string,body?:Record<string,unknown>)=>Promise<any>;confirmations:TradeConfirmation[];busy:boolean;error:string|null;onPrepare:(id:string,reason:string)=>Promise<boolean>;onResolve:(c:TradeConfirmation,approved:boolean)=>Promise<boolean>;onRefresh:()=>Promise<void>};
const labels:Record<string,string>={CONFIRMED:"已确认",CANCELLED:"已取消",DRAFT:"草稿"};
const payments:Record<string,string>={UNPAID:"未支付",UNVERIFIED:"付款待核实",PAID:"已支付",PARTIALLY_PAID:"部分付款",REFUNDED:"已退款"};
const fulfillments:Record<string,string>={UNFULFILLED:"待履约",PARTIALLY_SHIPPED:"部分发货",SHIPPED:"已发货",CANCELLED:"已取消"};
const canCancel=(order:Order)=>order.status==="CONFIRMED"&&order.payment_status!=="PAID"&&order.can_cancel!==false&&!["PARTIALLY_SHIPPED","SHIPPED"].includes(order.fulfillment_status||"");
export default function MyOrders({sessionId="",request,confirmations,busy,error,onPrepare,onResolve,onRefresh}:Props){
 const [orders,setOrders]=useState<Order[]>([]),[total,setTotal]=useState(0),[offset,setOffset]=useState(0),[status,setStatus]=useState("");
 const [loading,setLoading]=useState(true),[failure,setFailure]=useState(""),[detail,setDetail]=useState<string|null>(null),[cancel,setCancel]=useState<string|null>(null),[reason,setReason]=useState("");
 const revision=useRef(0);
 const [payOrder,setPayOrder]=useState<string|null>(null);
 const updatePaymentOrder=(value:PaymentOrder)=>setOrders(current=>current.map(order=>order.order_id===value.order_id?{...order,...value}:order));
 const refresh=useCallback(async()=>{const id=++revision.current;setLoading(true);setFailure("");try{
  const data=await request(`/orders?offset=${offset}&limit=10${status?`&status=${status}`:""}`);
  if(id!==revision.current)return;
  if(!Array.isArray(data.orders)||typeof data.total!=="number")throw new Error("订单数据格式无效");
  const lastOffset=Math.max(0,Math.floor((data.total-1)/10)*10);
  if(offset>lastOffset){
   // 取消订单后当前页可能失效，回到仍存在的最后一页再读取。
   ++revision.current;setDetail(null);setOffset(lastOffset);return;
  }
  setOrders(data.orders);setTotal(data.total);
 }catch(e){if(id===revision.current)setFailure(e instanceof Error?e.message:"订单暂时无法读取");}finally{if(id===revision.current)setLoading(false);}},[request,status,offset]);
 useEffect(()=>{void refresh();return()=>{++revision.current;};},[refresh]);
 return <section className="buyer-workspace compact-orders" aria-label="我的订单">

  <div className="orders-toolbar"><div role="group" aria-label="订单状态筛选">{[["","全部"],["CONFIRMED","已确认"],["CANCELLED","已取消"]].map(([value,label])=><button key={value} type="button" aria-pressed={status===value} onClick={()=>{setStatus(value);setOffset(0);setDetail(null);}}>{label}</button>)}</div><button type="button" onClick={()=>void refresh()} disabled={loading}>刷新订单</button></div>
  {failure&&<div className="workspace-error" role="alert">{failure}<button onClick={()=>void refresh()}>重试</button></div>}
  {loading?<p role="status">正在读取订单…</p>:!orders.length?<div className="workspace-empty"><h2>{status?"暂时没有这类订单":"还没有订单"}</h2><p>在选购对话中挑选商品并确认下单后，订单会保存在这里。</p></div>:<div className="order-list">{orders.map(o=><article className="order-card" key={o.order_id}>
   <header><div><small>{new Date(o.created_at).toLocaleString("zh-CN")}</small><h2 title={o.order_id}>{o.order_id}</h2><span className="order-sales-shop">{o.platform&&o.shop?`${o.platform} · ${o.shop}${o.site?` · ${o.site}`:""}`:"销售店铺待关联"}</span></div><span className={`order-status ${o.status}`}>{labels[o.status]??o.status}</span></header>
   <div className="order-lines">{o.lines.map(line=><div key={line.sku_id}><span className="order-thumbnail"><ProductImage product={{ sku_id: line.sku_id, title: line.title }} /></span><div className="order-line-info"><strong>{line.title}</strong><small>{line.sku_id} · 数量 {line.quantity} · 图片仅示意</small></div><span>{money(line.unit_price_major,o.currency)} / 件</span></div>)}</div>
   <footer><span className="order-total">商品合计 <strong>{money(o.total_amount_major,o.currency)}</strong></span><div className="order-facts"><span>{payments[o.payment_status||""]||"付款待核实"}</span>{o.payment_is_mock&&<span className="order-mock-badge">模拟</span>}<RefundFacts summary={o.refund_summary}/><span>{fulfillments[o.fulfillment_status||""]||labels[o.status]||"履约待核实"}</span></div><div><button type="button" aria-expanded={detail===o.order_id} onClick={()=>setDetail(detail===o.order_id?null:o.order_id)}>订单详情</button>{(o.can_pay===true||o.payment_block_code==="PAYMENT_PROCESSING")&&<button type="button" disabled={busy||!sessionId} onClick={()=>setPayOrder(o.order_id)}>{o.payment_block_code==="PAYMENT_PROCESSING"?"查询付款结果":"模拟付款"}</button>}{Boolean(o.payment_status==="PAID"||o.aftersales?.length||o.refund_summary?.case_count)&&<button type="button" aria-expanded={detail===o.order_id} onClick={()=>setDetail(detail===o.order_id?null:o.order_id)}>售后与退款</button>}{canCancel(o)&&<button type="button" disabled={busy} onClick={()=>{setCancel(o.order_id);setReason("");}}>取消订单</button>}</div>{o.payment_status==="UNPAID"&&o.can_pay===false&&o.payment_block_reason&&<small className="order-payment-block">{o.payment_block_reason}</small>}</footer>
   {detail===o.order_id&&<div className="order-detail"><p>销售店铺：{o.platform&&o.shop?`${o.platform} · ${o.shop}${o.site?` · ${o.site}`:""}`:"销售店铺待关联"}{o.channel_mode==="LOCAL_MOCK_ORDER"?" · 本地模拟订单":""}</p><p>收货信息：{o.shipping_address}</p>{o.paid_at&&<p>付款时间：{new Date(o.paid_at).toLocaleString("zh-CN")}</p>}{o.payment_status==="UNPAID"&&o.status!=="CANCELLED"&&Number.isSafeInteger(o.dispatch_within_hours)&&o.dispatch_within_hours!>0&&<p>付款后{o.dispatch_within_hours}小时内发货</p>}{o.shipping_deadline&&<p>发货截止：{new Date(o.shipping_deadline).toLocaleString("zh-CN")}{o.dispatch_within_hours?` · ${o.dispatch_within_hours}小时内发货`:""}</p>}{o.cancel_reason&&<p>取消原因：{o.cancel_reason}</p>}{o.shipments?.length?<div aria-label="发货包裹">{o.shipments.map(shipment=><article className="order-shipment" key={shipment.id}><strong>{shipment.carrier||"承运商待补充"}</strong><span>运单号：{shipment.tracking_no||"待补充"}</span><span>{shipment.tracking_status||(shipment.physical_status==="DISPATCHED"?"已出库":"待发货")}</span>{shipment.dispatched_at&&<small>{new Date(shipment.dispatched_at).toLocaleString("zh-CN")} 出库</small>}</article>)}</div>:<p>尚无发货包裹。</p>}{Boolean(o.payment_status==="PAID"||o.aftersales?.length||o.refund_summary?.case_count)&&<OrderAftersales orderId={o.order_id} sessionId={sessionId} request={request} onOrder={updatePaymentOrder}/>}</div>}
   {cancel===o.order_id&&canCancel(o)&&<form className="order-detail" onSubmit={async e=>{e.preventDefault();if(await onPrepare(o.order_id,reason.trim()))setCancel(null);}}><label>取消原因<input aria-label="取消原因" required maxLength={500} value={reason} onChange={e=>setReason(e.target.value)} placeholder="例如：调整了购买计划"/></label><button type="submit" disabled={busy||!reason.trim()}>查看取消确认单</button><button type="button" onClick={()=>setCancel(null)}>保留订单</button></form>}
  </article>)}</div>}
  {total>10&&<nav className="orders-pagination" aria-label="订单分页"><button disabled={loading||offset===0} onClick={()=>setOffset(Math.max(0,offset-10))}>上一页</button><span>共 {total} 单 · 第 {Math.floor(offset/10)+1} 页</span><button disabled={loading||offset+10>=total} onClick={()=>setOffset(offset+10)}>下一页</button></nav>}
  <ConfirmationCards confirmations={confirmations.filter(c=>c.action==="cancel")} busy={busy} error={error} onResolve={async(c,approved)=>{if(await onResolve(c,approved))await refresh();}} onCancelOrder={(id,r)=>void onPrepare(id,r)} onRefresh={()=>void onRefresh()}/>
  {payOrder&&<MockPaymentDialog key={payOrder} orderId={payOrder} sessionId={sessionId} request={request} onOrder={updatePaymentOrder} onClose={()=>setPayOrder(null)}/>}
 </section>;
}
