// Layout: "ATMC", generation, sequence, frames (uint32), start sample (int64), then stereo float32.
// Mirrored in helper/atmos_helper/server.py.
export function packet(samples: ArrayBuffer, generation: number, sequence: number, start: number): ArrayBuffer {
  const out = new ArrayBuffer(24 + samples.byteLength);
  const view = new DataView(out);
  view.setUint32(0, 0x41544d43, false);
  view.setUint32(4, generation, true);
  view.setUint32(8, sequence >>> 0, true);
  view.setUint32(12, samples.byteLength / 8, true);
  view.setBigInt64(16, BigInt(start), true);
  new Uint8Array(out, 24).set(new Uint8Array(samples));
  return out;
}
