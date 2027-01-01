// The setup page. It hands out the setup file, then sends it the program files and shows its progress.
import type { Message } from "./messages";

const SERVER = "http://localhost:8766";
const STEPS: [string, string][] = [
  ["check", "Check this PC"], ["files", "Copy the program"], ["tools", "Download the installer tool"],
  ["packages", "Download Python and the AI software"], ["model", "Download the AI model (53 MB) and test the graphics card"], ["connect", "Connect the plugin"]];

interface Status { step: string; detail: string; error: string; done: boolean; }
type View = "start" | "run" | "progress" | "done" | "failed";

const $ = (id: string) => document.getElementById(id)!;
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));
const view = (v: View) => { document.body.dataset.view = v; };
let round = 0;

for (const [id, text] of STEPS) {
  const li = document.createElement("li");
  li.id = `step-${id}`;
  li.append(text, document.createElement("small"));
  $("steps").append(li);
}

async function makeFile(key: string) {
  const text = (await (await fetch("setup.cmd")).text()).replace("__KEY__", key).replace("__EXTENSION_ID__", chrome.runtime.id);
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: "application/octet-stream" }));
  a.download = "atmos-mixer-setup.cmd";
  a.click();
}

function show(s: Status) {
  const at = STEPS.findIndex(([id]) => id === s.step);
  STEPS.forEach(([id], i) => {
    const li = $(`step-${id}`);
    li.dataset.state = s.done || i < at ? "done" : i > at ? "waiting" : s.error ? "failed" : "now";
    li.querySelector("small")!.textContent = i === at && !s.done ? s.detail : "";
  });
}

async function follow(key: string) {
  const mine = ++round;
  const headers = { "X-Setup-Key": key };
  let connected = false, sent = false, missed = 0;
  while (mine === round) {
    await wait(700);
    let s: Status;
    try {
      const r = await fetch(`${SERVER}/status`, { headers, cache: "no-store" });
      if (!r.ok) continue;                          // an older setup file is running; ours has another key
      s = await r.json();
    } catch {
      // Not started yet, or its window was closed.
      if (connected && ++missed > 12) return fail("The setup window was closed before it was finished.");
      continue;
    }
    missed = 0;
    if (!connected) { connected = true; view("progress"); }
    show(s);
    if (s.step === "files" && !sent) {
      sent = true;
      const [files, { token }] = await Promise.all([fetch("helper-files.zip").then((r) => r.blob()), fetch("config.json").then((r) => r.json())]);
      await fetch(`${SERVER}/files`, { method: "POST", headers: { ...headers, "X-Helper-Token": token }, body: files }).catch(() => { sent = false; });
    }
    if (s.error) return fail(s.error);
    if (s.done) {
      view("done");
      const m: Message = { to: "background", type: "checkHelper" };
      await chrome.runtime.sendMessage(m).catch(() => {});
      return;
    }
  }
}

function fail(text: string) {
  $("problem").textContent = text;
  view("failed");
}

async function begin() {
  const key = [...crypto.getRandomValues(new Uint8Array(24))].map((b) => b.toString(16).padStart(2, "0")).join("");
  view("run");
  void follow(key);
  await makeFile(key);
}

for (const id of ["install", "again", "retry"]) $(id).onclick = () => void begin();
$("open").onclick = () => void chrome.tabs.update({ url: "https://www.youtube.com/" });
view("start");
