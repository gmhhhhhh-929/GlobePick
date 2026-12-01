import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import pcmWorkletUrl from "../audio/pcm.worklet.ts?worker&url";
import { getSpeechCapabilities, getSpeechTicket, transcriptText, updateTranscript, type SpeechCapabilities, type TranscriptSegment, type WorkspaceRequest } from "../lib/speechClient";

type Phase = "idle" | "permission" | "connecting" | "recording" | "finalizing" | "review" | "error";
interface Options {
  sessionId: string;
  existingSession: boolean;
  active: boolean;
  disabled: boolean;
  value: string;
  inputRef: RefObject<HTMLTextAreaElement>;
  onChange: (value: string) => void;
  request: WorkspaceRequest;
  socketUrl: (path: string) => string;
}
interface Recording {
  generation: number;
  sessionId: string;
  baseValue: string;
  baseRevision: number;
  start: number;
  end: number;
  context: AudioContext;
  stream?: MediaStream;
  source?: MediaStreamAudioSourceNode;
  worklet?: AudioWorkletNode;
  gain?: GainNode;
  socket?: WebSocket;
  recordingId?: string;
  maxSeconds: number;
  samples: number;
  seq: number;
  segments: Map<string, TranscriptSegment>;
  timeout?: ReturnType<typeof setTimeout>;
  durationTimer?: ReturnType<typeof setTimeout>;
  flush?: () => void;
}
const isActive = (phase: Phase) => ["permission", "connecting", "recording", "finalizing"].includes(phase);
function stopMicrophone(recording: Recording) {
  recording.stream?.getTracks().forEach(track => { track.onended = null; track.stop(); });
  recording.source?.disconnect();
  recording.worklet?.disconnect();
  recording.gain?.disconnect();
  if (recording.context.state !== "closed") void recording.context.close().catch(() => {});
}
function release(recording: Recording, cancel = true) {
  clearTimeout(recording.timeout); clearTimeout(recording.durationTimer);
  stopMicrophone(recording);
  if (recording.worklet) recording.worklet.port.onmessage = null;
  if (recording.socket) {
    const socket = recording.socket;
    socket.onopen = socket.onmessage = socket.onerror = socket.onclose = null;
    if (cancel && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "cancel" }));
    socket.close();
  }
}
function permissionMessage(error: unknown): string {
  // DOMException 在部分浏览器和 iframe 中不继承当前 realm 的 Error。
  const name = error && typeof error === "object" && "name" in error ? String(error.name) : "";
  if (name === "NotAllowedError" || name === "SecurityError") return "麦克风权限未开启，请在浏览器设置中允许访问。文字输入仍可使用。";
  if (name === "NotFoundError") return "没有找到麦克风，请连接设备后重试。";
  if (name === "NotReadableError") return "麦克风正被其他应用占用，请稍后重试。";
  return "无法启动语音输入，请检查麦克风与本地识别服务。";
}
const serviceMessages: Record<string, string> = {
  AUTH_REQUIRED: "登录身份已失效，请重新登录后再使用语音。",
  QUOTA_EXCEEDED: "本日语音时长已用完，可以继续打字输入。",
  ASR_BUSY: "本地语音服务正在忙，请稍后重试。",
  ASR_NOT_READY: "本地语音服务尚未就绪，请稍后重试。",
  ASR_UNAVAILABLE: "本地语音服务暂时不可用，可以继续打字输入。",
  UPSTREAM_UNAVAILABLE: "本地语音服务暂时不可用，可以继续打字输入。",
  AUDIO_INVALID: "音频格式异常，请结束后重新录音。",
  AUDIO_LIMIT: "已达到本次录音时长上限，可核对并保留已识别文字。",
  AUDIO_IDLE: "长时间未收到音频，请确认麦克风连接后重试。",
  QUOTA_UNAVAILABLE: "暂时无法确认语音额度，请稍后重试；文字输入仍可使用。",
  FINALIZE_TIMEOUT: "最后一句未能确认，可核对并保留已识别文字。",
};

export function useVoiceInput(options: Options) {
  const latest = useRef(options); latest.current = options;
  const previousValue = useRef(options.value), revision = useRef(0);
  if (previousValue.current !== options.value) { previousValue.current = options.value; revision.current++; }
  const [phase, setPhase] = useState<Phase>("idle");
  const phaseRef = useRef<Phase>("idle");
  const [capabilities, setCapabilities] = useState<SpeechCapabilities | null>(null);
  const [preview, setPreview] = useState("");
  const [error, setError] = useState("");
  const [seconds, setSeconds] = useState(0);
  const [level, setLevel] = useState(0);
  const [pendingText, setPendingText] = useState("");
  const generation = useRef(0), current = useRef<Recording | null>(null);
  const changePhase = useCallback((value: Phase) => { phaseRef.current = value; setPhase(value); }, []);
  const valid = (recording: Recording) => current.current === recording && recording.generation === generation.current &&
    recording.sessionId === latest.current.sessionId && latest.current.active;
  const detach = useCallback((cancel = true) => {
    generation.current++;
    const recording = current.current; current.current = null;
    if (recording) release(recording, cancel);
  }, []);
  const cancel = useCallback(() => {
    detach(); changePhase("idle"); setPreview(""); setError(""); setPendingText(""); setLevel(0); setSeconds(0);
  }, [detach, changePhase]);
  const fail = useCallback((message: string) => {
    // 非最终文本保留在预览里，但不会静默写回草稿。
    const text = current.current ? transcriptText(current.current.segments) : "";
    detach(); setPendingText(text); setPreview(text); setError(message); setLevel(0); changePhase("error");
  }, [detach, changePhase]);

  const insert = useCallback((text: string, selection?: { start: number; end: number }) => {
    const { value, onChange, inputRef } = latest.current;
    const start = selection?.start ?? value.length, end = selection?.end ?? value.length;
    const next = value.slice(0, start) + text + value.slice(end);
    if (next.length > 4000) {
      setError("插入后超过 4,000 字，请先精简输入框内容，再保留识别文字。");
      setPendingText(text); changePhase("review"); return;
    }
    onChange(next); setPendingText(""); setPreview(""); setError(""); changePhase("idle");
    const session = latest.current.sessionId;
    requestAnimationFrame(() => {
      if (latest.current.sessionId !== session || !latest.current.active) return;
      inputRef.current?.focus(); inputRef.current?.setSelectionRange(start + text.length, start + text.length);
    });
  }, [changePhase]);

  const finish = useCallback(() => {
    const recording = current.current;
    if (!recording || phaseRef.current !== "recording" || !valid(recording)) return;
    changePhase("finalizing"); setLevel(0); clearTimeout(recording.durationTimer);
    // 先关闭采集，再让 Worklet 发完最后不足 100ms 的一帧。
    recording.stream?.getTracks().forEach(track => { track.onended = null; track.stop(); });
    recording.flush = () => {
      if (!valid(recording)) return;
      clearTimeout(recording.timeout); stopMicrophone(recording);
      if (recording.socket?.readyState !== WebSocket.OPEN) { fail("语音连接已断开，可保留已识别文字。"); return; }
      recording.socket.send(JSON.stringify({ type: "finish" }));
      recording.timeout = setTimeout(() => { if (valid(recording)) fail(serviceMessages.FINALIZE_TIMEOUT); }, 8000);
    };
    recording.timeout = setTimeout(() => { if (valid(recording)) fail("录音收尾失败，可保留已识别文字后重试。"); }, 1500);
    recording.worklet?.port.postMessage({ type: "flush" });
  }, [changePhase, fail]);
  const finishRef = useRef(finish); finishRef.current = finish;

  const start = useCallback(async () => {
    const opts = latest.current;
    if (isActive(phaseRef.current) || opts.disabled || !opts.active || pendingText) return;
    if (!globalThis.isSecureContext || !navigator.mediaDevices?.getUserMedia || typeof AudioContext === "undefined" || typeof AudioWorkletNode === "undefined") {
      setError("当前浏览器无法录音，请使用 HTTPS 或本机 localhost，并确认支持麦克风访问。"); changePhase("error"); return;
    }
    if (capabilities && (!capabilities.enabled || !capabilities.ready)) {
      setError(capabilities.enabled ? serviceMessages.ASR_NOT_READY : "本地语音输入尚未启用。"); changePhase("error"); return;
    }
    changePhase("permission"); setError(""); setPreview(""); setSeconds(0); setLevel(0);
    // 在用户手势内初始化，兼容 Safari 的 AudioContext 启动要求。
    let recording: Recording;
    try {
      const context = new AudioContext();
      recording = { generation: ++generation.current, sessionId: opts.sessionId, baseValue: opts.value, baseRevision: revision.current,
        start: opts.inputRef.current?.selectionStart ?? opts.value.length, end: opts.inputRef.current?.selectionEnd ?? opts.value.length,
        context, samples: 0, seq: -1, maxSeconds: capabilities?.maxSeconds ?? 120, segments: new Map() };
      current.current = recording;
      void context.resume().catch(() => { if (valid(recording)) fail("浏览器未能启动录音，请再次点击麦克风。"); });
    } catch { fail("浏览器无法启动录音，请继续打字输入。"); return; }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      if (!valid(recording)) { stream.getTracks().forEach(track => track.stop()); return; }
      recording.stream = stream;
      stream.getTracks().forEach(track => { track.onended = () => { if (valid(recording)) fail("麦克风已断开，可核对并保留已识别文字。"); }; });
      changePhase("connecting");
      recording.timeout = setTimeout(() => { if (valid(recording)) fail("连接本地语音服务超时，请稍后重试。"); }, 12000);
      await recording.context.audioWorklet.addModule(pcmWorkletUrl);
      if (!valid(recording)) return;
      recording.worklet = new AudioWorkletNode(recording.context, "globex-pcm", { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1] });
      recording.source = recording.context.createMediaStreamSource(stream);
      recording.gain = recording.context.createGain(); recording.gain.gain.value = 0;
      recording.source.connect(recording.worklet); recording.worklet.connect(recording.gain); recording.gain.connect(recording.context.destination);
      recording.worklet.port.onmessage = ({ data }) => {
        if (!valid(recording)) return;
        if (data.type === "flushed") { recording.flush?.(); return; }
        if (data.type !== "pcm" || !(data.pcm instanceof ArrayBuffer) || !["recording", "finalizing"].includes(phaseRef.current)) return;
        const socket = recording.socket;
        if (!socket || socket.readyState !== WebSocket.OPEN || socket.bufferedAmount > 64000) { fail("语音连接过慢，录音已停止；可保留已识别文字。"); return; }
        const remaining = Math.max(0, Math.floor(recording.maxSeconds * 16000) - recording.samples);
        const pcm = data.pcm.slice(0, remaining * 2);
        if (pcm.byteLength) { socket.send(pcm); recording.samples += pcm.byteLength / 2; }
        setSeconds(Math.floor(recording.samples / 16000)); setLevel(Number.isFinite(data.level) ? data.level : 0);
        if (recording.samples >= recording.maxSeconds * 16000) finishRef.current();
      };
      const ticket = await getSpeechTicket(opts.request, opts.sessionId, opts.existingSession);
      if (!valid(recording)) return;
      recording.recordingId = ticket.recordingId; recording.maxSeconds = ticket.maxSeconds;
      const socket = new WebSocket(opts.socketUrl(ticket.streamPath), "globex-speech.v1");
      recording.socket = socket;
      socket.onopen = () => { if (valid(recording)) socket.send(JSON.stringify({ type: "start", ticket: ticket.ticket })); };
      socket.onmessage = ({ data }) => {
        if (!valid(recording) || typeof data !== "string" || data.length > 32768) return;
        let event: Record<string, unknown>;
        try { event = JSON.parse(data); } catch { fail("语音服务响应异常，请稍后重试。"); return; }
        if (!event || typeof event !== "object" || (event.recording_id && event.recording_id !== recording.recordingId)) return;
        if (event.type === "error") { fail(serviceMessages[String(event.code)] || "语音识别未完成，可保留已识别文字后重试。"); return; }
        if (!Number.isSafeInteger(event.seq) || (event.seq as number) <= recording.seq) return;
        recording.seq = event.seq as number;
        if (event.type === "ready" && phaseRef.current === "connecting") {
          // 服务端在接通时扣减并发中的剩余额度，以最新的可用时长为准。
          if (typeof event.max_duration_seconds === "number" && Number.isFinite(event.max_duration_seconds) && event.max_duration_seconds > 0) {
            recording.maxSeconds = Math.min(recording.maxSeconds, event.max_duration_seconds);
          }
          clearTimeout(recording.timeout); changePhase("recording"); recording.worklet?.port.postMessage({ type: "start" });
          recording.durationTimer = setTimeout(() => finishRef.current(), recording.maxSeconds * 1000);
        } else if (event.type === "partial" || event.type === "final") {
          if (updateTranscript(recording.segments, event)) setPreview(transcriptText(recording.segments));
        } else if (event.type === "completed") {
          // 必须等 finish 的确认；异常提前结束不能将 partial 当作最终文本。
          if (phaseRef.current !== "finalizing") { fail("录音意外结束，可核对并保留已识别文字。"); return; }
          if ([...recording.segments.values()].some(segment => !segment.final && segment.text.trim())) {
            fail("最后一句未能确认，请核对预览后保留文字。"); return;
          }
          const text = transcriptText(recording.segments, true);
          detach(false); setLevel(0);
          if (!text.trim()) { setPreview(""); setError("没有识别到文字，请靠近麦克风再试一次。"); changePhase("error"); return; }
          if (revision.current !== recording.baseRevision || latest.current.value !== recording.baseValue) {
            setPendingText(text); setPreview(text); setError("草稿已修改，识别文字已保留，可插入到末尾。"); changePhase("review");
          } else insert(text, { start: recording.start, end: recording.end });
        }
      };
      socket.onerror = () => { if (valid(recording)) fail("无法连接本地语音服务，请稍后重试。"); };
      socket.onclose = () => { if (valid(recording)) fail("语音连接已断开，可核对并保留已识别文字。"); };
    } catch (reason) {
      if (valid(recording)) fail(phaseRef.current === "permission" ? permissionMessage(reason) : reason instanceof Error && "status" in reason ? reason.message : "本地语音输入暂时不可用，请稍后重试。");
    }
  }, [capabilities, pendingText, changePhase, detach, fail, insert]);

  useEffect(() => {
    let disposed = false;
    const refresh = () => { if (options.active && !isActive(phaseRef.current)) void getSpeechCapabilities(options.request)
      .then(value => { if (!disposed) setCapabilities(value); })
      .catch(() => { if (!disposed) setCapabilities({ enabled: true, ready: false, maxSeconds: 120 }); }); };
    refresh(); const timer = setInterval(refresh, 15000);
    return () => { disposed = true; clearInterval(timer); };
  }, [options.request, options.active]);
  useEffect(() => {
    cancel();
    return () => { detach(); phaseRef.current = "idle"; };
  }, [options.sessionId, options.active, options.request, cancel, detach]);
  useEffect(() => { if (options.disabled && isActive(phaseRef.current)) cancel(); }, [options.disabled, cancel]);
  useEffect(() => {
    const hide = () => { if (document.hidden) cancel(); };
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape" && isActive(phaseRef.current)) { event.preventDefault(); event.stopPropagation(); cancel(); } };
    document.addEventListener("visibilitychange", hide); window.addEventListener("pagehide", cancel); window.addEventListener("keydown", escape, true);
    return () => { document.removeEventListener("visibilitychange", hide); window.removeEventListener("pagehide", cancel); window.removeEventListener("keydown", escape, true); };
  }, [cancel]);
  return { phase, blocking: isActive(phase), isBlocking: () => isActive(phaseRef.current), capabilities, preview, error, seconds, level,
    pendingText, start, finish, cancel, accept: () => { if (pendingText) insert(pendingText); },
    draftChanged: () => { revision.current++; } };
}
