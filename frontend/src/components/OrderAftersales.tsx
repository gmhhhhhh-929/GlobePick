import {useCallback,useEffect,useRef,useState} from "react";
import {money} from "./ProductCards";
import "./orderAftersales.css";

type Request=(path:string,method?:string,body?:Record<string,unknown>)=>Promise<any>;
type Kind="CANCEL_REFUND"|"REFUND_ONLY"|"RETURN_REFUND";
export interface RefundSummary {currency:string;refunded_amount_minor:number;processing_amount_minor:number;requested_amount_minor:number;refund_status:string;case_count:number;open_case_count:number}
interface Line {line_id:string;title:string;quantity:number;refundable_amount_minor:number;max_cancel_quantity:number;max_return_quantity:number;max_refund_quantity:number;units:{unit_index:number;state:string;refundable_amount_minor:number}[]}
interface Eligibility {order_id:string;order_revision:number;currency:string;is_mock:boolean;can_apply:boolean;block_reason?:string;refundable_amount_minor:number;refunded_amount_minor:number;reserved_amount_minor:number;lines:Line[]}
interface SaleCase {case_id:string;order_id:string;revision:number;kind:Kind;status:string;currency:string;amount_minor:number;provider?:string;is_mock?:boolean;reason?:string;decision_reason?:string;failure_message?:string;failure_code?:string;refund_status?:string;allowed_actions:string[];created_at?:string;lines:{line_id:string;title?:string;quantity:number;amount_minor:number}[];return_shipment?:{carrier:string;tracking_no:string}|null}
const statuses:Record<string,string>={REQUESTED:"待商家处理",AWAITING_RETURN:"待寄回商品",RETURN_IN_TRANSIT:"退货运输中",REFUND_PROCESSING:"退款在途",REFUND_FAILED:"退款未成功",COMPLETED:"退款成功",REJECTED:"申请被拒绝",WITHDRAWN:"已撤回"};
const kinds:Record<Kind,string>={CANCEL_REFUND:"未发货退款",REFUND_ONLY:"仅退款／金额补偿",RETURN_REFUND:"退货退款"};
const caseStatus=(row:SaleCase)=>row.status==="REFUND_PROCESSING"&&row.refund_status==="SUCCEEDED"?"退款已成功 · 库存待核对":statuses[row.status]||row.status;
const amount=(minor:number,currency:string)=>money(minor/100,currency);
const limit=(line:Line,kind:Kind)=>Math.max(0,(kind==="CANCEL_REFUND"?line.max_cancel_quantity:kind==="RETURN_REFUND"?line.max_return_quantity:line.max_refund_quantity)||0);
const unitsFor=(line:Line,kind:Kind)=>line.units.filter(unit=>(kind==="CANCEL_REFUND"?unit.state==="RESERVED":kind==="RETURN_REFUND"?unit.state==="SHIPPED":["SHIPPED","RETURNED","CANCELLED"].includes(unit.state))&&unit.refundable_amount_minor>0);
const selectedCap=(line:Line,indices:number[])=>line.units.filter(unit=>indices.includes(unit.unit_index)).reduce((sum,unit)=>sum+unit.refundable_amount_minor,0);
function readMinor(value:string){if(!/^\d+(?:\.\d{1,2})?$/.test(value))throw new Error("申请金额需大于0，最多填写两位小数");const [whole,fraction=""]=value.split(".");const minor=Number(whole)*100+Number(fraction.padEnd(2,"0"));if(!Number.isSafeInteger(minor)||minor<=0)throw new Error("申请金额需大于0");return minor;}
function readCase(value:any,orderId:string):SaleCase {if(!value||value.order_id!==orderId||typeof value.case_id!=="string"||!Number.isInteger(value.revision)||!Array.isArray(value.lines)||!Array.isArray(value.allowed_actions))throw new Error("售后详情格式无效，请刷新核对");return value;}
export function RefundFacts({summary}:{summary?:RefundSummary}){return summary&&summary.case_count>0?<span className="order-refund-facts"><span>已退 {amount(summary.refunded_amount_minor,summary.currency)}</span>{summary.processing_amount_minor>0&&<span>退款在途 {amount(summary.processing_amount_minor,summary.currency)}</span>}{summary.requested_amount_minor>0&&<span>申请中 {amount(summary.requested_amount_minor,summary.currency)}</span>}</span>:null;}

export default function OrderAftersales({orderId,sessionId,request,onOrder}:{orderId:string;sessionId:string;request:Request;onOrder?:(value:{order_id:string;refund_summary?:RefundSummary})=>void}){
 const [eligibility,setEligibility]=useState<Eligibility|null>(null),[cases,setCases]=useState<SaleCase[]>([]),[total,setTotal]=useState(0),[offset,setOffset]=useState(0),[loading,setLoading]=useState(true),[failure,setFailure]=useState("");
 const [active,setActive]=useState<SaleCase|null>(null),[applying,setApplying]=useState(false),[kind,setKind]=useState<Kind>("CANCEL_REFUND"),[reason,setReason]=useState("");
 const [selected,setSelected]=useState<Record<string,{quantity:string;amount:string;unitIndices:number[]}>>({}),[carrier,setCarrier]=useState(""),[tracking,setTracking]=useState("");
 const onOrderRef=useRef(onOrder);onOrderRef.current=onOrder;
 const [busy,setBusy]=useState(false),[uncertain,setUncertain]=useState(false);const inFlight=useRef(false),alive=useRef(true),keys=useRef(new Map<string,string>()),uncertainApplication=useRef<Record<string,unknown>|null>(null);
 const load=useCallback(async()=>{setLoading(true);try{
  const [eligible,listing,order]=await Promise.all([request(`/orders/${encodeURIComponent(orderId)}/aftersales/eligibility`),request(`/orders/${encodeURIComponent(orderId)}/aftersales?offset=${offset}&limit=20`),onOrderRef.current?request(`/orders/${encodeURIComponent(orderId)}`):Promise.resolve(null)]);
  if(eligible.order_id!==orderId||!Array.isArray(eligible.lines)||!Number.isSafeInteger(eligible.refundable_amount_minor)||!Array.isArray(listing.cases)||!Number.isInteger(listing.total))throw new Error("售后数据格式无效");
  if(alive.current){setEligibility(eligible);setCases(listing.cases.map((row:any)=>readCase(row,orderId)));setTotal(listing.total);if(order?.order_id===orderId)onOrderRef.current?.(order);}
 }catch(error){if(alive.current)setFailure(error instanceof Error?error.message:"售后资料暂时无法读取");}finally{if(alive.current)setLoading(false);}},[orderId,request,offset]);
 useEffect(()=>{alive.current=true;void load();return()=>{alive.current=false;};},[load]);
 function bodyWithKey(body:Record<string,unknown>,scope="create"){const signature=JSON.stringify({scope,body});let key=keys.current.get(signature);if(!key){key=crypto.randomUUID();keys.current.set(signature,key);}return {...body,request_id:key,session_id:sessionId};}
 async function action(work:()=>Promise<void>){if(inFlight.current)return;inFlight.current=true;setBusy(true);setFailure("");try{await work();}catch(error){if(alive.current)setFailure(error instanceof Error?error.message:"操作未完成，请刷新核对");}finally{inFlight.current=false;if(alive.current)setBusy(false);}}
 async function detail(row:SaleCase){await action(async()=>{const reply=await request(`/aftersales/${encodeURIComponent(row.case_id)}`);if(alive.current){setActive(readCase(reply.case,orderId));setCarrier("");setTracking("");}await load();});}
 async function create(){await action(async()=>{
  if(!eligibility)return;let body=uncertainApplication.current;
  if(!body){
   const lines=Object.entries(selected).map(([line_id,value])=>{const line=eligibility.lines.find(row=>row.line_id===line_id)!;const quantity=Number(value.quantity),minor=readMinor(value.amount);if(!Number.isInteger(quantity)||quantity<(kind==="REFUND_ONLY"?0:1)||quantity>limit(line,kind))throw new Error(`${line.title} 的申请数量超出可退范围`);if(quantity>0&&value.unitIndices.length!==quantity)throw new Error(`${line.title} 的申请数量与所选件数不一致`);const eligible=unitsFor(line,kind);if(value.unitIndices.some(index=>!eligible.some(unit=>unit.unit_index===index)))throw new Error(`${line.title} 的可退范围已变化，请刷新核对`);const cap=value.unitIndices.length?selectedCap(line,value.unitIndices):line.refundable_amount_minor;if(minor>cap)throw new Error(`${line.title} 的金额超出所选商品件的可申请额度`);return {line_id,quantity,amount_minor:minor,...(value.unitIndices.length?{unit_indices:value.unitIndices}:{})};});
   if(!lines.length||!reason.trim())throw new Error("请选择商品并填写售后原因");
   if(lines.reduce((sum,line)=>sum+line.amount_minor,0)>eligibility.refundable_amount_minor)throw new Error("申请金额超出当前可申请额度");
   body=bodyWithKey({expected_order_revision:eligibility.order_revision,kind,lines,reason:reason.trim()});
  }
  try{const reply=await request(`/orders/${encodeURIComponent(orderId)}/aftersales`,"POST",body);const current=readCase(reply.case,orderId);if(alive.current){setActive(current);setApplying(false);setSelected({});setReason("");setUncertain(false);}uncertainApplication.current=null;await load();}
  catch(error){const status=(error as {status?:number})?.status;const definitive=typeof status==="number"&&status>=400&&status<500;uncertainApplication.current=definitive?null:body;setUncertain(!definitive);throw error;}
 });}
 async function update(operation:"withdraw"|"return-shipment"){
  if(!active)return;await action(async()=>{const payload=bodyWithKey({expected_revision:active.revision,...(operation==="return-shipment"?{carrier:carrier.trim(),tracking_no:tracking.trim()}:{})},`${active.case_id}:${operation}`);const reply=await request(`/aftersales/${encodeURIComponent(active.case_id)}/${operation}`,"POST",payload);if(alive.current)setActive(readCase(reply.case,orderId));await load();});
 }
 return <section className="order-aftersales" aria-label="售后与退款详情">
  <div className="aftersale-heading"><h3>售后与退款</h3>{eligibility?.is_mock&&<span className="order-mock-badge">模拟退款</span>}<button type="button" disabled={loading||busy} onClick={()=>{setFailure("");void load();}}>刷新售后进度</button></div>
  {failure&&<p role="alert" className="aftersale-error">{failure}</p>}{loading&&<p role="status">正在读取售后资料…</p>}
  {eligibility&&<><div className="aftersale-balances"><span>可申请额度 <strong>{amount(eligibility.refundable_amount_minor,eligibility.currency)}</strong></span><span>已退 {amount(eligibility.refunded_amount_minor,eligibility.currency)}</span><span>已占用额度 {amount(eligibility.reserved_amount_minor,eligibility.currency)}</span></div>
   {!eligibility.can_apply&&<p>{eligibility.block_reason||"当前订单暂不能申请新的售后"}</p>}
   {!applying&&eligibility.can_apply&&<button type="button" disabled={busy||!sessionId} onClick={()=>{setApplying(true);setActive(null);}}>申请售后</button>}
   {applying&&<form className="aftersale-form" onSubmit={event=>{event.preventDefault();void create();}}>
    <fieldset disabled={busy||uncertain}><legend>售后申请</legend><label>售后类型<select aria-label="售后类型" value={kind} onChange={event=>{setKind(event.target.value as Kind);setSelected({});}}>{Object.entries(kinds).map(([value,label])=><option key={value} value={value}>{label}</option>)}</select></label>
    <p className="aftersale-hint">{kind==="CANCEL_REFUND"?"用于尚未发货的商品。":kind==="RETURN_REFUND"?"商家同意后再寄回，填写运单并等待验收。":"数量填0表示仅申请金额补偿，不退商品；可以选择补偿对应的商品件。"}</p>
    {eligibility.lines.map(line=>{
     const max=limit(line,kind),chosen=selected[line.line_id],units=unitsFor(line,kind);
     const change=(value:{quantity:string;amount:string;unitIndices:number[]})=>setSelected(current=>({...current,[line.line_id]:value}));
     return <div className="aftersale-apply-line" key={line.line_id}>
      <label className="aftersale-select"><input type="checkbox" aria-label={`选择 ${line.title}`} checked={!!chosen} disabled={max===0} onChange={event=>setSelected(current=>{const next={...current};if(event.target.checked)next[line.line_id]={quantity:kind==="REFUND_ONLY"?"0":"1",amount:"",unitIndices:kind==="REFUND_ONLY"?[]:units.slice(0,1).map(unit=>unit.unit_index)};else delete next[line.line_id];return next;})}/><span>{line.title}<small>可申请 {max} 件 · 商品额度 {amount(line.refundable_amount_minor,eligibility.currency)}</small></span></label>
      {chosen&&<>
       <div className="aftersale-line-inputs"><label>申请数量<input aria-label={`申请数量 ${line.title}`} type="number" required min={kind==="REFUND_ONLY"?0:1} max={max} step="1" value={chosen.quantity} onChange={event=>change({...chosen,quantity:event.target.value,unitIndices:units.slice(0,Math.max(0,Number(event.target.value)||0)).map(unit=>unit.unit_index)})}/></label><label>申请金额（{eligibility.currency}）<input aria-label={`申请金额 ${line.title}`} type="text" inputMode="decimal" required value={chosen.amount} onChange={event=>change({...chosen,amount:event.target.value})} placeholder="填写申请金额"/></label></div>
       <div className="aftersale-unit-options" role="group" aria-label={`${line.title} 商品件选择`}>{units.map(unit=><label key={unit.unit_index}><input type="checkbox" aria-label={`选择 ${line.title} 第${unit.unit_index+1}件`} checked={chosen.unitIndices.includes(unit.unit_index)} onChange={event=>{const indices=event.target.checked?[...chosen.unitIndices,unit.unit_index].sort((a,b)=>a-b):chosen.unitIndices.filter(index=>index!==unit.unit_index);change({...chosen,unitIndices:indices,quantity:kind==="REFUND_ONLY"&&chosen.quantity==="0"?"0":String(indices.length)});}}/><span>第{unit.unit_index+1}件 · 剩余 {amount(unit.refundable_amount_minor,eligibility.currency)}</span></label>)}</div>
       <small>本次所选额度 {amount(chosen.unitIndices.length?selectedCap(line,chosen.unitIndices):chosen.quantity==="0"?line.refundable_amount_minor:0,eligibility.currency)}</small>
      </>}
     </div>;
    })}
    <label>售后原因<textarea aria-label="售后原因" required maxLength={1000} rows={2} value={reason} onChange={event=>setReason(event.target.value)} placeholder="说明遇到的问题或退款原因"/></label></fieldset>
    {uncertain&&<p role="status">申请结果暂未确认。可刷新进度核对，重试将复用原申请。</p>}
    <div className="aftersale-actions"><button type="submit" disabled={busy||!sessionId}>{uncertain?"重试原申请":"提交售后申请"}</button><button type="button" disabled={busy||uncertain} onClick={()=>setApplying(false)}>取消填写</button></div>
   </form>}
  </>}
  <div className="aftersale-case-list">{cases.map(row=><article key={row.case_id}><div><strong>{kinds[row.kind]||row.kind}</strong><span>{caseStatus(row)}</span><b>{amount(row.amount_minor,row.currency)}</b></div><small>{row.case_id}</small><button type="button" disabled={busy} onClick={()=>void detail(row)}>查看进度</button></article>)}{!loading&&!cases.length&&<p>暂无售后申请。</p>}</div>
  {total>20&&<nav className="aftersale-pagination" aria-label="售后分页"><button type="button" disabled={busy||offset===0} onClick={()=>{setActive(null);setOffset(Math.max(0,offset-20));}}>上一页</button><span>共 {total} 条 · 第 {offset/20+1} 页</span><button type="button" disabled={busy||offset+20>=total} onClick={()=>{setActive(null);setOffset(offset+20);}}>下一页</button></nav>}
  {active&&<article className="aftersale-case-detail" aria-label="售后进度"><div className="aftersale-heading"><h4>{caseStatus(active)}</h4><span>{active.case_id}</span>{active.is_mock&&<span className="order-mock-badge">模拟退款</span>}</div><dl><div><dt>申请类型</dt><dd>{kinds[active.kind]}</dd></div><div><dt>申请金额</dt><dd>{amount(active.amount_minor,active.currency)}</dd></div><div><dt>申请原因</dt><dd>{active.reason||"未提供"}</dd></div></dl>
   <ul>{active.lines.map((line,index)=><li key={index}>{line.title||eligibility?.lines.find(row=>row.line_id===line.line_id)?.title||"订单商品"} · {line.quantity===0?"金额补偿":`${line.quantity} 件`} · {amount(line.amount_minor,active.currency)}</li>)}</ul>
   {(active.decision_reason||active.failure_message)&&<p className="aftersale-error">{active.decision_reason||active.failure_message}</p>}
   {active.return_shipment&&<p>退货物流：{active.return_shipment.carrier} · {active.return_shipment.tracking_no}</p>}
   {active.allowed_actions.includes("SUBMIT_RETURN_SHIPMENT")&&<form className="aftersale-return-form" onSubmit={event=>{event.preventDefault();if(carrier.trim()&&tracking.trim())void update("return-shipment");}}><label>退货承运商<input aria-label="退货承运商" required maxLength={100} value={carrier} onChange={event=>setCarrier(event.target.value)} disabled={busy}/></label><label>退货运单号<input aria-label="退货运单号" required maxLength={128} value={tracking} onChange={event=>setTracking(event.target.value)} disabled={busy}/></label><button type="submit" disabled={busy||!sessionId}>提交退货物流</button></form>}
   {active.status==="REFUND_PROCESSING"&&active.allowed_actions.includes("QUERY")&&<button type="button" disabled={busy} onClick={()=>void detail(active)}>{active.refund_status==="SUCCEEDED"?"核对处理进度":"查询退款结果"}</button>}
   {active.allowed_actions.includes("WITHDRAW")&&<button type="button" disabled={busy||!sessionId} onClick={()=>void update("withdraw")}>撤回申请</button>}
  </article>}
 </section>;
}
