import { describe, expect, it, vi } from "vitest";
import { getSpeechTicket, speechSocketUrl, transcriptText, updateTranscript, type TranscriptSegment } from "../src/lib/speechClient";
import { PcmResampler } from "../src/audio/pcm";

describe("语音传输边界", () => {
  it("保留自定义反向代理前缀和远端origin，不接受任意stream地址", () => {
    expect(speechSocketUrl("/gateway/commerce/ag-ui/run", "/commerce/speech/stream", "https://shop.test/ui")).toBe("wss://shop.test/gateway/commerce/speech/stream");
    expect(speechSocketUrl("http://localhost:8000/api/commerce/ag-ui/run", "/commerce/speech/stream", "http://localhost:5173/")).toBe("ws://localhost:8000/api/commerce/speech/stream");
    expect(() => speechSocketUrl("/commerce/ag-ui/run", "wss://other.test/stream", "https://shop.test")).toThrow();
  });
  it("新对话只申请draft票据，已有对话才校验session", async () => {
    const request = vi.fn(async () => ({ ticket: "one-time", recording_id: "r1", stream_path: "/commerce/speech/stream", max_duration_seconds: 90 }));
    await getSpeechTicket(request, "new-draft", false);
    expect(request).toHaveBeenLastCalledWith("/speech/sessions", "POST", { draft_id: "new-draft" });
    await getSpeechTicket(request, "existing", true);
    expect(request).toHaveBeenLastCalledWith("/speech/sessions", "POST", { session_id: "existing" });
  });
  it("同句partial替换、终态冻结、final不重复追加", () => {
    const segments = new Map<string, TranscriptSegment>();
    updateTranscript(segments, { type: "partial", segment_id: "a", revision: 1, text: "找" });
    updateTranscript(segments, { type: "partial", segment_id: "a", revision: 2, text: "找一个包" });
    updateTranscript(segments, { type: "partial", segment_id: "a", revision: 1, text: "旧文字" });
    updateTranscript(segments, { type: "final", segment_id: "a", revision: 2, text: "找一个包。" });
    updateTranscript(segments, { type: "final", segment_id: "a", revision: 3, text: "重复" });
    expect(transcriptText(segments)).toBe("找一个包。");
  });
});

function resample(rate: number, frequency: number, block = 128) {
  const input = Float32Array.from({ length: rate }, (_, index) => .5 * Math.sin(2 * Math.PI * frequency * index / rate));
  const converter = new PcmResampler(rate), parts: ArrayBuffer[] = [];
  for (let i = 0; i < input.length; i += block) parts.push(...converter.push(input.subarray(i, i + block)));
  const tail = converter.flush(); if (tail) parts.push(tail);
  return parts.flatMap(buffer => {
    const view = new DataView(buffer);
    return Array.from({ length: buffer.byteLength / 2 }, (_, i) => view.getInt16(i * 2, true) / 32768);
  });
}
function rms(values: number[]) { return Math.sqrt(values.slice(200).reduce((sum, x) => sum + x * x, 0) / (values.length - 200)); }
describe("PCM低通重采样", () => {
  it.each([44100, 48000])("%dHz跨128样本块持续重采样不会漂移或丢时长", rate => {
    const output = resample(rate, 1000);
    expect(output.length).toBe(16000);
    expect(rms(output)).toBeCloseTo(.3535, 2);
    const otherBlocks = resample(rate, 1000, 257);
    expect(output).toEqual(otherBlocks);
  });
  it("抑制高于目标奈奎斯特频率的分量，避免直接抽样混叠", () => {
    expect(rms(resample(48000, 12000))).toBeLessThan(.005);
  });
  it("PCM明确小端编码并可flush不满100ms的尾帧", () => {
    const converter = new PcmResampler(16000);
    expect(converter.push(new Float32Array(1000).fill(.25))).toHaveLength(0);
    const tail = converter.flush()!;
    expect(tail.byteLength).toBe(2000);
    expect(new DataView(tail).getInt16(500, true)).toBeCloseTo(8192, -1);
    expect(converter.flush()).toBeNull();
  });
});
