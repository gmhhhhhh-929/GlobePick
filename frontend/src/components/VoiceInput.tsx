import type { useVoiceInput } from "../hooks/useVoiceInput";
import Icon from "./Icon";
import "./voiceInput.css";
type Voice = ReturnType<typeof useVoiceInput>;
const labels = { idle: "语音输入", permission: "请允许麦克风", connecting: "正在连接", recording: "正在听", finalizing: "正在整理最后一句", review: "识别完成", error: "录音已结束" };

export function VoiceInputButton({ voice, disabled }: { voice: Voice; disabled: boolean }) {
  const unavailable = voice.capabilities && (!voice.capabilities.enabled || !voice.capabilities.ready);
  const title = unavailable ? voice.capabilities?.enabled ? "本地语音服务尚未就绪" : "本地语音输入尚未启用" : "语音输入 · 本地识别";
  return <button type="button" className={`voice-trigger ${voice.phase === "recording" ? "is-recording" : ""}`}
    title={voice.blocking ? labels[voice.phase] : title} aria-label={voice.phase === "recording" ? "结束语音输入" : "语音输入"}
    aria-pressed={voice.blocking} disabled={disabled || !!unavailable || !!voice.pendingText || (voice.blocking && voice.phase !== "recording")}
    onMouseDown={event => event.preventDefault()} onClick={() => { if (voice.phase === "recording") voice.finish(); else void voice.start(); }}>
    <Icon name={voice.phase === "recording" ? "stop" : "microphone"}/>
  </button>;
}

export function VoiceInputPreview({ voice }: { voice: Voice }) {
  if (!voice.blocking && !voice.error && !voice.pendingText) return null;
  const time = `${String(Math.floor(voice.seconds / 60)).padStart(2, "0")}:${String(voice.seconds % 60).padStart(2, "0")}`;
  return <div className={`voice-panel ${voice.blocking ? "is-active" : ""}`} aria-label="语音输入状态">
    <div className="voice-status-line">
      <span className="voice-status" role="status"><i className={voice.phase === "recording" ? "voice-live-dot" : "voice-status-dot"}/>{labels[voice.phase]}</span>
      {voice.blocking && <><time>{time}</time><span className="voice-level" aria-hidden="true">{[0.55, 0.8, 1, 0.7, 0.4].map((scale, i) => <i key={i} style={{ height: `${3 + 14 * Math.min(1, voice.level * scale)}px` }}/>)}</span></>}
      <span className="voice-panel-actions"><button type="button" onClick={voice.cancel}>{voice.blocking ? "取消" : "关闭"}</button>
        {voice.phase === "recording" && <button type="button" className="voice-complete" onClick={voice.finish}><Icon name="check"/>完成</button>}
        {!!voice.pendingText && <button type="button" className="voice-complete" onClick={voice.accept}>插入末尾</button>}</span>
    </div>
    {voice.preview ? <p className="voice-transcript" aria-label="识别文字预览">{voice.preview}</p> : voice.blocking ? <p className="voice-transcript is-empty">语音由本地服务转写，完成后可编辑再发送。</p> : null}
    {voice.error && <p className="voice-error" role="status">{voice.error}</p>}
  </div>;
}
