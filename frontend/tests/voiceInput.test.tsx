// @vitest-environment jsdom
import { act, useRef, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useVoiceInput } from "../src/hooks/useVoiceInput";
import { VoiceInputButton, VoiceInputPreview } from "../src/components/VoiceInput";

class FakeContext {
  static all: FakeContext[] = [];
  state = "running";
  destination = {};
  audioWorklet = { addModule: vi.fn(async () => {}) };
  constructor() { FakeContext.all.push(this); }
  resume = vi.fn(async () => {});
  close = vi.fn(async () => { this.state = "closed"; });
  createMediaStreamSource = () => ({ connect: vi.fn(), disconnect: vi.fn() });
  createGain = () => ({ gain: { value: 1 }, connect: vi.fn(), disconnect: vi.fn() });
}
class FakeWorklet {
  static all: FakeWorklet[] = [];
  port = { onmessage: null as null | ((event: any) => void), postMessage: vi.fn((message: any) => {
    if (message.type === "flush") this.port.onmessage?.({ data: { type: "flushed" } });
  }) };
  connect = vi.fn(); disconnect = vi.fn();
  constructor() { FakeWorklet.all.push(this); }
}
class FakeSocket {
  static OPEN = 1;
  static all: FakeSocket[] = [];
  readyState = 0; bufferedAmount = 0;
  onopen: null | (() => void) = null;
  onmessage: null | ((event: any) => void) = null;
  onerror: null | (() => void) = null;
  onclose: null | (() => void) = null;
  send = vi.fn(); close = vi.fn(() => { this.readyState = 3; this.onclose?.(); });
  constructor(readonly url: string) { FakeSocket.all.push(this); }
  open() { this.readyState = 1; this.onopen?.(); }
  event(type: string, seq: number, extra = {}) { this.onmessage?.({ data: JSON.stringify({ type, seq, recording_id: "r1", ...extra }) }); }
}
let host: HTMLDivElement, root: Root;
let voice!: ReturnType<typeof useVoiceInput>;
let setDraft!: (value: string) => void;
const track = { stop: vi.fn(), onended: null as null | (() => void) };
const stream = { getTracks: () => [track] } as unknown as MediaStream;
const getUserMedia = vi.fn(async () => stream);
const request = vi.fn(async (path: string) => path === "/speech/capabilities"
  ? { enabled: true, ready: true, sample_rate: 16000, max_duration_seconds: 120 }
  : { ticket: "short-lived-ticket", recording_id: "r1", stream_path: "/commerce/speech/stream", max_duration_seconds: 120 });
const socketUrl = () => "ws://localhost/commerce/speech/stream";
function Probe({ session = "session-one", active = true, initial = "原草稿" }: { session?: string; active?: boolean; initial?: string }) {
  const [draft, update] = useState(initial); setDraft = update;
  const inputRef = useRef<HTMLTextAreaElement>(null);
  voice = useVoiceInput({ sessionId: session, existingSession: false, active, disabled: false, value: draft,
    onChange: update, inputRef, request, socketUrl });
  return <><textarea ref={inputRef} value={draft} onChange={e => { voice.draftChanged(); update(e.target.value); }}/>
    <VoiceInputPreview voice={voice}/><VoiceInputButton voice={voice} disabled={false}/></>;
}
beforeEach(() => {
  (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal("isSecureContext", true); vi.stubGlobal("AudioContext", FakeContext); vi.stubGlobal("AudioWorkletNode", FakeWorklet); vi.stubGlobal("WebSocket", FakeSocket);
  vi.stubGlobal("requestAnimationFrame", (callback: () => void) => { callback(); return 1; });
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia } });
  Object.defineProperty(document, "hidden", { configurable: true, value: false });
  FakeContext.all = []; FakeWorklet.all = []; FakeSocket.all = [];
  getUserMedia.mockReset().mockResolvedValue(stream); request.mockClear(); track.stop.mockClear(); track.onended = null;
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });
async function begin(initial?: string) {
  await act(async () => root.render(<Probe initial={initial}/>));
  const textarea = host.querySelector("textarea")!; textarea.setSelectionRange(textarea.value.length, textarea.value.length);
  await act(async () => voice.start());
  const socket = FakeSocket.all.at(-1)!;
  await act(async () => { socket.open(); socket.event("ready", 1); });
  return socket;
}

it("仅点击后申请麦克风，ready前不传音频，结束后手动发送而非触发Agent", async () => {
  await act(async () => root.render(<Probe/>));
  expect(getUserMedia).not.toHaveBeenCalled();
  host.querySelector("textarea")!.setSelectionRange(3, 3);
  await act(async () => voice.start());
  const socket = FakeSocket.all[0];
  await act(async () => {
    socket.open();
    FakeWorklet.all[0].port.onmessage?.({ data: { type: "pcm", pcm: new ArrayBuffer(3200), level: .2 } });
  });
  expect(socket.send.mock.calls.every(([data]) => typeof data === "string")).toBe(true);
  await act(async () => socket.event("ready", 1));
  expect(voice.phase).toBe("recording"); expect(voice.isBlocking()).toBe(true);
  expect(socket.send).toHaveBeenCalledWith(JSON.stringify({ type: "start", ticket: "short-lived-ticket" }));
  await act(async () => {
    socket.event("partial", 2, { segment_id: "s1", revision: 1, text: "找" });
    socket.event("partial", 3, { segment_id: "s1", revision: 2, text: "找一个包" });
  });
  expect(voice.preview).toBe("找一个包"); expect(host.querySelector("textarea")!.value).toBe("原草稿");
  await act(async () => voice.finish());
  expect(track.stop).toHaveBeenCalled(); expect(socket.send).toHaveBeenLastCalledWith(JSON.stringify({ type: "finish" }));
  await act(async () => { socket.event("final", 4, { segment_id: "s1", revision: 2, text: "找一个包。" }); socket.event("completed", 5); });
  expect(host.querySelector("textarea")!.value).toBe("原草稿找一个包。"); expect(voice.phase).toBe("idle");
  expect(request.mock.calls.every(([path]) => path.startsWith("/speech/"))).toBe(true);
});

it("在原光标选区插入最终结果，不总是追加到末尾", async () => {
  await act(async () => root.render(<Probe initial="买红色包"/>));
  host.querySelector("textarea")!.setSelectionRange(1, 3);
  await act(async () => voice.start()); const socket = FakeSocket.all[0];
  await act(async () => { socket.open(); socket.event("ready", 1); voice.finish(); socket.event("final", 2, { segment_id: "a", revision: 1, text: "蓝色" }); socket.event("completed", 3); });
  expect(host.querySelector("textarea")!.value).toBe("买蓝色包");
});

it("授权弹窗期间取消，迟到返回的麦克风立即释放且不申请票据", async () => {
  let grant!: (stream: MediaStream) => void;
  getUserMedia.mockImplementationOnce(() => new Promise(resolve => { grant = resolve; }));
  await act(async () => root.render(<Probe/>));
  let pending!: Promise<void>;
  await act(async () => { pending = voice.start(); });
  await act(async () => voice.cancel());
  await act(async () => { grant(stream); await pending; });
  expect(track.stop).toHaveBeenCalled(); expect(FakeSocket.all).toHaveLength(0);
  expect(request.mock.calls.some(([path]) => path === "/speech/sessions")).toBe(false);
  expect(FakeContext.all[0].state).toBe("closed");
});

it("草稿被编辑后不覆盖新内容，确认后才追加", async () => {
  const socket = await begin();
  await act(async () => { voice.draftChanged(); setDraft("手写内容"); });
  await act(async () => { voice.finish(); socket.event("final", 2, { segment_id: "a", revision: 1, text: "不要皮革" }); socket.event("completed", 3); });
  expect(host.querySelector("textarea")!.value).toBe("手写内容"); expect(voice.phase).toBe("review");
  await act(async () => voice.accept());
  expect(host.querySelector("textarea")!.value).toBe("手写内容不要皮革");
});

it("超过4000字不截断，保留识别结果待精简再插入", async () => {
  const socket = await begin("字".repeat(3999));
  await act(async () => { voice.finish(); socket.event("final", 2, { segment_id: "a", revision: 1, text: "不要皮革" }); socket.event("completed", 3); });
  expect(host.querySelector("textarea")!.value.length).toBe(3999); expect(voice.pendingText).toBe("不要皮革");
  await act(async () => setDraft("精简"));
  await act(async () => voice.accept());
  expect(host.querySelector("textarea")!.value).toBe("精简不要皮革");
});

it("切换会话会关闭录音并丢弃晚到结果", async () => {
  const socket = await begin(); const listener = socket.onmessage!;
  await act(async () => root.render(<Probe session="session-two"/>));
  await act(async () => listener({ data: JSON.stringify({ type: "final", seq: 2, recording_id: "r1", segment_id: "a", revision: 1, text: "旧会话音频" }) }));
  expect(track.stop).toHaveBeenCalled(); expect(socket.close).toHaveBeenCalled(); expect(voice.preview).toBe(""); expect(voice.isBlocking()).toBe(false);
  expect(host.querySelector("textarea")!.value).toBe("原草稿");
});

it("后台与网络背压会释放录音资源", async () => {
  const socket = await begin();
  socket.bufferedAmount = 65000;
  await act(async () => FakeWorklet.all[0].port.onmessage?.({ data: { type: "pcm", pcm: new ArrayBuffer(3200), level: .2 } }));
  expect(voice.phase).toBe("error"); expect(track.stop).toHaveBeenCalled(); expect(socket.close).toHaveBeenCalled();
  await act(async () => voice.cancel());
  await act(async () => voice.start());
  const next = FakeSocket.all.at(-1)!;
  await act(async () => { next.open(); next.event("ready", 1); Object.defineProperty(document, "hidden", { configurable: true, value: true }); document.dispatchEvent(new Event("visibilitychange")); });
  expect(voice.phase).toBe("idle"); expect(next.close).toHaveBeenCalled();
});

it("连接票据迟到时不启动旧录音，设备被断开也会停止当前录音", async () => {
  let resolveTicket!: (ticket: Record<string, unknown>) => void;
  await act(async () => root.render(<Probe/>));
  request.mockImplementationOnce(async () => new Promise(resolve => { resolveTicket = resolve; }));
  let pending!: Promise<void>;
  await act(async () => { pending = voice.start(); });
  expect(voice.phase).toBe("connecting");
  await act(async () => voice.cancel());
  await act(async () => {
    resolveTicket({ ticket: "expired-draft", recording_id: "r1", stream_path: "/commerce/speech/stream", max_duration_seconds: 120 });
    await pending;
  });
  expect(FakeSocket.all).toHaveLength(0); expect(track.stop).toHaveBeenCalled();
  await act(async () => voice.start());
  const socket = FakeSocket.all[0];
  await act(async () => { socket.open(); socket.event("ready", 1); track.onended?.(); });
  expect(voice.phase).toBe("error"); expect(socket.close).toHaveBeenCalled(); expect(voice.error).toContain("麦克风已断开");
});

it("结束确认超时不覆盖草稿，迟到最终帧不能再次写入", async () => {
  vi.useFakeTimers();
  const socket = await begin(); const listener = socket.onmessage!;
  await act(async () => { socket.event("partial", 2, { segment_id: "a", revision: 1, text: "五百元" }); voice.finish(); });
  expect(voice.isBlocking()).toBe(true);
  await act(async () => vi.advanceTimersByTime(8001));
  expect(voice.isBlocking()).toBe(false); expect(voice.pendingText).toBe("五百元");
  await act(async () => listener({ data: JSON.stringify({ type: "completed", seq: 4, recording_id: "r1" }) }));
  expect(host.querySelector("textarea")!.value).toBe("原草稿");
});

it("接通时按实际剩余额度收紧计时器与PCM样本上限", async () => {
  vi.useFakeTimers();
  await act(async () => root.render(<Probe/>));
  await act(async () => voice.start());
  const socket = FakeSocket.all[0];
  await act(async () => { socket.open(); socket.event("ready", 1, { max_duration_seconds: 10 }); });
  await act(async () => vi.advanceTimersByTime(10000));
  expect(voice.phase).toBe("finalizing"); expect(socket.send).toHaveBeenLastCalledWith(JSON.stringify({ type: "finish" }));
  await act(async () => voice.cancel());
  await act(async () => voice.start());
  const next = FakeSocket.all[1];
  await act(async () => {
    next.open(); next.event("ready", 1, { max_duration_seconds: .15 });
    const port = FakeWorklet.all[1].port;
    port.onmessage?.({ data: { type: "pcm", pcm: new ArrayBuffer(3200), level: .2 } });
    port.onmessage?.({ data: { type: "pcm", pcm: new ArrayBuffer(3200), level: .2 } });
  });
  const audio = next.send.mock.calls.map(([data]) => data).filter(data => data instanceof ArrayBuffer) as ArrayBuffer[];
  expect(audio.map(frame => frame.byteLength)).toEqual([3200, 1600]);
  expect(voice.phase).toBe("finalizing");
});

it("completed缺少最终句时不把partial静默提交", async () => {
  const socket = await begin();
  await act(async () => { socket.event("partial", 2, { segment_id: "a", revision: 1, text: "五百元" }); voice.finish(); socket.event("completed", 3); });
  expect(voice.phase).toBe("error"); expect(voice.pendingText).toBe("五百元"); expect(host.querySelector("textarea")!.value).toBe("原草稿");
  await act(async () => voice.accept()); expect(host.querySelector("textarea")!.value).toBe("原草稿五百元");
});

it("权限拒绝保留草稿，麦克风入口仍可重试", async () => {
  getUserMedia.mockRejectedValueOnce(new DOMException("denied", "NotAllowedError"));
  await act(async () => root.render(<Probe/>)); await act(async () => voice.start());
  expect(voice.error).toContain("权限"); expect(host.querySelector("textarea")!.value).toBe("原草稿"); expect(voice.blocking).toBe(false);
  expect(FakeContext.all[0].state).toBe("closed");
});
