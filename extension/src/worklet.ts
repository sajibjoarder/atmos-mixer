// Collects the tab's sound into 50 ms stereo blocks. Runs on the audio thread.
declare class AudioWorkletProcessor { readonly port: MessagePort; }
declare function registerProcessor(name: string, processor: unknown): void;

const FRAMES = 2400;

class Capture extends AudioWorkletProcessor {
  private block = new Float32Array(FRAMES * 2);
  private filled = 0;

  process(inputs: Float32Array[][]): boolean {
    const input = inputs[0];
    const left = input[0], right = input[1] ?? left;
    const frames = left?.length ?? 128;            // no input yet counts as silence
    for (let i = 0; i < frames; i++) {
      this.block[this.filled * 2] = left ? left[i] : 0;
      this.block[this.filled * 2 + 1] = right ? right[i] : 0;
      if (++this.filled === FRAMES) {
        this.port.postMessage(this.block.buffer, [this.block.buffer]);
        this.block = new Float32Array(FRAMES * 2);
        this.filled = 0;
      }
    }
    return true;
  }
}
registerProcessor("capture", Capture);
