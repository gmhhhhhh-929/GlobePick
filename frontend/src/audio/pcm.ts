/** 有状态的低通重采样器，跨 AudioWorklet 块保留历史，避免降采样混叠。 */
export class PcmResampler {
  private readonly history = new Float32Array(128);
  private count = 0;
  private outputIndex = 0;
  private frame: number[] = [];
  private readonly ratio: number;
  private readonly cutoff: number;

  constructor(readonly inputRate: number, readonly outputRate = 16000, readonly frameSamples = 1600) {
    if (!Number.isFinite(inputRate) || inputRate < 8000 || inputRate > 192000) throw new Error("采样率不受支持");
    this.ratio = inputRate / outputRate;
    this.cutoff = 0.45 * Math.min(1, outputRate / inputRate);
  }

  push(samples: Float32Array): ArrayBuffer[] {
    const frames: ArrayBuffer[] = [];
    for (const value of samples) {
      this.history[this.count % this.history.length] = Number.isFinite(value) ? value : 0;
      this.count++;
      while (this.outputIndex * this.ratio < this.count) {
        const center = this.outputIndex * this.ratio - 32;
        const first = Math.floor(center) - 31;
        let sum = 0, weights = 0;
        for (let tap = 0; tap < 64; tap++) {
          const index = first + tap;
          const distance = index - center;
          const window = Math.abs(distance) <= 32 ? 0.5 + 0.5 * Math.cos(Math.PI * distance / 32) : 0;
          const weight = (Math.abs(distance) < 1e-9 ? 2 * this.cutoff : Math.sin(2 * Math.PI * this.cutoff * distance) / (Math.PI * distance)) * window;
          const sample = index >= 0 && index < this.count && this.count - index <= this.history.length ? this.history[index % this.history.length] : 0;
          sum += sample * weight;
          weights += weight;
        }
        this.frame.push(Math.max(-1, Math.min(1, sum / weights)));
        this.outputIndex++;
        if (this.frame.length === this.frameSamples) frames.push(this.take());
      }
    }
    return frames;
  }

  flush(): ArrayBuffer | null { return this.frame.length ? this.take() : null; }

  private take(): ArrayBuffer {
    const buffer = new ArrayBuffer(this.frame.length * 2), view = new DataView(buffer);
    this.frame.forEach((sample, index) => view.setInt16(index * 2, Math.round(sample * (sample < 0 ? 32768 : 32767)), true));
    this.frame = [];
    return buffer;
  }
}
