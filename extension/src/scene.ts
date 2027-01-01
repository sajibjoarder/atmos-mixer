// Turns the helper's scene into dots for the map, seen from above.
import type { Scene } from "./messages";

export interface Dot { id: string; group: string; x: number; y: number; r: number; high: boolean; }

const SPEAKERS: [number, number, boolean][] = [           // azimuth, size of the circle it sits on, above
  [-26, 1, false], [26, 1, false], [0, 1, false], [0, 0, false], [-90, 1, false], [90, 1, false], [-142, 1, false], [142, 1, false],
  [-45, 0.58, true], [45, 0.58, true], [-135, 0.58, true], [135, 0.58, true]];
const LFE = 3;

export const GROUPS = { vocals: "Vocals", drums: "Drums", bass: "Bass", guitar: "Guitar", piano: "Piano", synth: "Synth" };
const GROUP_OF: Record<string, keyof typeof GROUPS> = {
  lead: "vocals", backing: "vocals", kick: "drums", snare: "drums", cymbals: "drums", bass: "bass", guitar: "guitar",
  piano: "piano", plucks: "synth", pads: "synth", high: "synth" };

// The loudest sound has the largest dot, whatever the volume in YouTube. 35 dB below it, a sound is hidden.
export const size = (below: number, max: number) => max * Math.min(1, Math.max(0, 1 + below / 35));

// x and y are from -1 to 1: right and back. Sounds above the listener are drawn nearer to the middle.
export function dots(scene: Scene): Dot[] {
  const loudest = Math.max(-60, ...scene.speakers.filter((_, i) => i !== LFE), ...Object.values(scene.parts).map((p) => p[3]));
  const out: Dot[] = scene.speakers.flatMap((db, i) => {
    const [azimuth, ring, high] = SPEAKERS[i], a = (azimuth * Math.PI) / 180;
    return i === LFE ? [] : [{ id: `speaker-${i}`, group: "speaker", x: ring * Math.sin(a), y: -ring * Math.cos(a), r: size(db - loudest, 8), high }];
  });
  for (const [id, [x, y, z, db]] of Object.entries(scene.parts)) {
    const length = Math.hypot(x, y, z) || 1;
    out.push({ id, group: GROUP_OF[id.replace(/_[lr]$/, "")] ?? "synth", x: x / length, y: z / length, r: size(db - loudest, 14), high: y / length > 0.3 });
  }
  return out;
}
