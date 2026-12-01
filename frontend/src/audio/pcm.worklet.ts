import { PcmResampler } from "./pcm";

declare const sampleRate: number;
declare class AudioWorkletProcessor { readonly port: MessagePort; }
declare function registerProcessor(name: string, processor: typeof AudioWorkletProcessor): void;

class PcmProcessor extends AudioWorkletProcessor {
  private active = false;
  private resampler = new PcmResampler(sampleRate);
  private energy = 0;
  private samples = 0;
  constructor() {
    super();
    this.port.onmessage = ({ data }) => {
      if (data.type === "start") this.active = true;
      if (data.type === "flush") {
        this.active = false;
        const pcm = this.resampler.flush();
        if (pcm) this.port.postMessage({ type: "pcm", pcm, level: 0 }, [pcm]);
        this.port.postMessage({ type: "flushed" });
      }
    };
  }
  process(inputs: Float32Array[][]): boolean {
    if (!this.active || !inputs[0]?.length) return true;
    const channels = inputs[0], mono = new Float32Array(channels[0].length);
    for (let i = 0; i < mono.length; i++) {
      for (const channel of channels) mono[i] += (channel[i] || 0) / channels.length;
      this.energy += mono[i] ** 2;
      this.samples++;
    }
    for (const pcm of this.resampler.push(mono)) {
      const level = Math.min(1, Math.sqrt(this.energy / Math.max(1, this.samples)) * 4);
      this.energy = 0; this.samples = 0;
      this.port.postMessage({ type: "pcm", pcm, level }, [pcm]);
    }
    return true;
  }
}
registerProcessor("globex-pcm", PcmProcessor);
