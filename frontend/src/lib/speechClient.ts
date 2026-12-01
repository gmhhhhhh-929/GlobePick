export type WorkspaceRequest = (path: string, method?: string, body?: Record<string, unknown>) => Promise<Record<string, unknown>>;
export interface SpeechCapabilities { enabled: boolean; ready: boolean; maxSeconds: number; }
export interface SpeechTicket { ticket: string; recordingId: string; streamPath: string; maxSeconds: number; }

export async function getSpeechCapabilities(request: WorkspaceRequest): Promise<SpeechCapabilities> {
  const data = await request("/speech/capabilities");
  return { enabled: data.enabled === true, ready: data.ready === true, maxSeconds: duration(data.max_duration_seconds) };
}

function duration(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.min(120, value) : 120;
}

export async function getSpeechTicket(request: WorkspaceRequest, sessionId: string, existing: boolean): Promise<SpeechTicket> {
  const data = await request("/speech/sessions", "POST", existing ? { session_id: sessionId } : { draft_id: sessionId });
  if (typeof data.ticket !== "string" || !data.ticket || typeof data.recording_id !== "string" || !data.recording_id ||
      data.stream_path !== "/commerce/speech/stream") throw new Error("语音服务返回无效，请稍后重试。");
  return { ticket: data.ticket, recordingId: data.recording_id, streamPath: data.stream_path, maxSeconds: duration(data.max_duration_seconds) };
}

/** 只允许既定路由；保留 API 的反向代理前缀，不把一次性票据发到任意 URL。 */
export function speechSocketUrl(agentUrl: string, streamPath: string, pageUrl: string): string {
  if (streamPath !== "/commerce/speech/stream") throw new Error("无效语音地址");
  const base = new URL(agentUrl, pageUrl);
  if (!/^https?:$/.test(base.protocol) || base.username || base.password || !base.pathname.endsWith("/commerce/ag-ui/run")) throw new Error("无效 API 地址");
  base.pathname = base.pathname.slice(0, -"/commerce/ag-ui/run".length) + streamPath;
  base.protocol = base.protocol === "https:" ? "wss:" : "ws:";
  base.search = ""; base.hash = "";
  return base.toString();
}

export interface TranscriptSegment { revision: number; text: string; final: boolean; }
export function updateTranscript(segments: Map<string, TranscriptSegment>, event: Record<string, unknown>): boolean {
  if (typeof event.segment_id !== "string" || !Number.isSafeInteger(event.revision) || typeof event.text !== "string" || event.text.length > 8000) return false;
  const previous = segments.get(event.segment_id);
  const revision = event.revision as number, final = event.type === "final";
  if (previous && (previous.final || revision < previous.revision || (revision === previous.revision && !final))) return false;
  segments.set(event.segment_id, { revision, text: event.text, final });
  return true;
}
export function transcriptText(segments: Map<string, TranscriptSegment>, finalOnly = false): string {
  return [...segments.values()].filter(segment => !finalOnly || segment.final).map(segment => segment.text).join("");
}
