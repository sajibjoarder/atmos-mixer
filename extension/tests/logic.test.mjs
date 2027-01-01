import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";

async function load(name) {
  const r = await build({ entryPoints: [`src/${name}.ts`], bundle: true, format: "esm", write: false });
  return import("data:text/javascript," + encodeURIComponent(r.outputFiles[0].text));
}
const { VideoWatcher } = await load("video-events");
const { DelayClock, FrameQueue } = await load("delay-clock");
const { packet } = await load("packet");
const { dots, size } = await load("scene");

function watch(...steps) {
  const out = [];
  const w = new VideoWatcher((e) => out.push(e.kind));
  for (const [type, video] of steps) w.on(type, { paused: false, ended: false, currentTime: 0, ...video });
  return out;
}

test("pause and resume are sent once", () =>
  assert.deepEqual(watch(["pause"], ["pause"], ["play"], ["playing"]), ["pause", "resume"]));
test("seek and skip drop old sound", () => assert.deepEqual(watch(["playing"], ["seeking"], ["emptied"]), ["flush", "flush"]));
test("a natural end keeps the last seconds", () =>
  assert.deepEqual(watch(["playing"], ["pause", { ended: true }], ["ended"], ["emptied"], ["playing"], ["seeking"]), ["flush"]));

test("the picture clock stops while paused", () => {
  let now = 0;
  const c = new DelayClock(() => now);
  now = 100; c.hold(true); now = 900; assert.equal(c.time, 100); c.hold(false); now = 950; assert.equal(c.time, 150);
});
test("frames appear after the delay, in order, and wait at the start", () => {
  const q = new FrameQueue(5);
  const slots = [0, 10, 20, 30, 40].map((t) => q.push(t));
  assert.equal(q.push(50), -1);
  assert.equal(q.due(-100), slots[0]);
  assert.equal(q.due(25), slots[2]);
  assert.equal(q.push(50), slots[0]);
  assert.equal(q.due(1000), slots[0]);
  q.clear();
  assert.equal(q.due(1000), -1);
});
test("audio packets match the helper's layout", () => {
  const v = new DataView(packet(new Float32Array([0.5, -0.5]).buffer, 7, 8, 9));
  assert.equal(String.fromCharCode(...new Uint8Array(v.buffer, 0, 4)), "ATMC");
  assert.deepEqual([v.getUint32(4, true), v.getUint32(8, true), v.getUint32(12, true), v.getBigInt64(16, true), v.getFloat32(24, true)], [7, 8, 1, 9n, 0.5]);
});

test("the map shows direction, height and loudness", () => {
  const list = dots({ speakers: Array(12).fill(-90), parts: { lead: [0, 0, -1.8, -20], guitar_l: [-1.8, 0, 0, -30], cymbals_r: [0.78, 1.56, -0.45, -90] } });
  const by = Object.fromEntries(list.map((d) => [d.id, d]));
  assert.ok(by.lead.y < -0.99 && Math.abs(by.lead.x) < 0.01 && by.lead.group === "vocals");
  assert.ok(by.guitar_l.x < -0.99 && by.guitar_l.r < by.lead.r && !by.guitar_l.high);
  assert.ok(by.cymbals_r.high && by.cymbals_r.r === 0);
  assert.ok(!by["speaker-3"] && by["speaker-0"].y < 0 && by["speaker-6"].y > 0 && by["speaker-6"].x < 0);
  const quieter = dots({ speakers: Array(12).fill(-110), parts: { lead: [0, 0, -1.8, -40], guitar_l: [-1.8, 0, 0, -50] } });
  assert.equal(quieter.find((d) => d.id === "lead").r, by.lead.r);          // the YouTube volume does not matter
  assert.equal(size(-35, 14), 0);
});
