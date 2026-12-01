// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { beforeEach, afterEach, expect, it, vi } from "vitest";
import { useImageAttachments, MessageImages } from "../src/components/ImageAttachments";
import { CommerceClient } from "../src/lib/commerceClient";

let host: HTMLDivElement, root: Root;
beforeEach(() => {
  (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
  host=document.createElement("div");document.body.append(host);root=createRoot(host);
  URL.createObjectURL=vi.fn(()=>"blob:test");URL.revokeObjectURL=vi.fn();
});
afterEach(async()=>{await act(async()=>root.unmount());host.remove();vi.restoreAllMocks();});
const id="img_"+"a".repeat(32);
const file=()=>new File(["pixels"],"test.png",{type:"image/png"});

it("上传跨会话完成时删除旧附件，不把旧图带入新会话",async()=>{
  let draft!: ReturnType<typeof useImageAttachments>, complete!: (image:{id:string})=>void;
  const upload=vi.fn(()=>new Promise<{id:string}>(resolve=>{complete=resolve;}));
  const remove=vi.fn(async()=>{});
  function Probe({session}:{session:string}) { draft=useImageAttachments(session,upload,remove);return null; }
  await act(async()=>root.render(<Probe session="s1"/>));
  await act(async()=>draft.add([file()]));
  expect(draft.blocked).toBe(true);
  await act(async()=>root.render(<Probe session="s2"/>));
  await act(async()=>complete({id}));
  expect(draft.images).toEqual([]);expect(remove).toHaveBeenCalledWith(id);
});

it("上传失败可重试，移除取消发送，已发送图片不因清空草稿而删除",async()=>{
  let draft!: ReturnType<typeof useImageAttachments>;
  const upload=vi.fn().mockRejectedValueOnce(new Error("暂不可用")).mockResolvedValue({id});
  const remove=vi.fn(async()=>{});
  function Probe() { draft=useImageAttachments("s",upload,remove);return null; }
  await act(async()=>root.render(<Probe/>));
  await act(async()=>draft.add([file()]));
  expect(draft.items[0].error).toBe("暂不可用");expect(draft.blocked).toBe(true);
  await act(async()=>draft.retry(draft.items[0].key));
  expect(draft.images).toEqual([{id}]);expect(draft.blocked).toBe(false);
  await act(async()=>draft.clearSent());
  expect(remove).not.toHaveBeenCalled();expect(URL.revokeObjectURL).toHaveBeenCalled();
});

it("超过三张以及不支持的格式不进入上传队列",async()=>{
  let draft!:ReturnType<typeof useImageAttachments>;
  const upload=vi.fn(async()=>({id})),remove=vi.fn(async()=>{});
  function Probe(){draft=useImageAttachments("s",upload,remove);return null;}
  await act(async()=>root.render(<Probe/>));
  await act(async()=>draft.add([new File(["<svg/>"],"x.svg",{type:"image/svg+xml"})]));
  expect(upload).not.toHaveBeenCalled();expect(draft.error).toContain("JPG");
  await act(async()=>draft.add([file(),file(),file(),file()]));
  expect(draft.items).toHaveLength(3);expect(upload).toHaveBeenCalledTimes(3);
});

it("已删除的历史图片显示占位，不反复尝试读取或露出私有 URL",async()=>{
  const load=vi.fn(async()=>{throw Object.assign(new Error("已删除"),{status:410});});
  await act(async()=>root.render(<MessageImages images={[{id}]} load={load}/>));
  expect(host.textContent).toContain("图片已删除");expect(host.querySelector("img")).toBeNull();
  expect(load).toHaveBeenCalledTimes(1);
});

it("图片消息经 SDK 快照仍保留引用，仅本轮图片进入 forwardedProps",async()=>{
  const bodies:any[]=[];
  const client=new CommerceClient({url:"/commerce/ag-ui/run",fetch:async(_,init)=>{
    const body=JSON.parse(String(init?.body));bodies.push(body);
    return new Response([
      {type:"RUN_STARTED",runId:body.runId,threadId:body.threadId},
      {type:"MESSAGES_SNAPSHOT",messages:body.messages},
      {type:"RUN_FINISHED",runId:body.runId,threadId:body.threadId},
    ].map(event=>`data: ${JSON.stringify(event)}\n\n`).join(""),{headers:{"Content-Type":"text/event-stream"}});
  }});
  await client.submit("",undefined,[{id}]);
  expect(bodies[0].forwardedProps.attachments).toEqual([id]);
  expect(bodies[0].messages[0].content).toBe("查找与所附图片相似的商品");
  expect(client.getSnapshot().messages[0].attachments).toEqual([{id}]);
  await client.submit("预算 200 元以内");
  expect(bodies[1].forwardedProps.attachments).toBeUndefined();
  expect(client.getSnapshot().messages[0].attachments).toEqual([{id}]);
});
