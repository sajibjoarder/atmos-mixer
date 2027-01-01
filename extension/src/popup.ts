import { type Helper, initialState, type Message, type State, VERSIONS } from "./messages";
import { dots, GROUPS } from "./scene";

const $ = <T extends Element = HTMLElement>(id: string) => document.getElementById(id) as unknown as T;
const send = (m: Message) => void chrome.runtime.sendMessage(m).catch(() => {});
const range = (id: string) => $<HTMLInputElement>(id);
const SVG = "http://www.w3.org/2000/svg";
const HELPER: Record<Helper, string> = { unknown: "Checking", off: "Helper off", starting: "Helper starting", on: "Helper on", missing: "Not installed" };

let last: State = initialState;
let tab: chrome.tabs.Tab | undefined;
const isMusicPage = () => /^https:\/\/(www|music)\.youtube\.com\//.test(tab?.url ?? "");

async function current(): Promise<State> {
  const { state } = await chrome.storage.session.get("state");
  const { settings } = await chrome.storage.local.get("settings");
  return { ...initialState, ...(settings as object), ...(state as object) };
}

function drawMap(s: State) {
  const layer = $<SVGGElement>("dots"), seen = new Set<string>(), groups = new Set<string>();
  const all = s.status?.scene ? dots(s.status.scene) : [];
  const mixed = all.some((d) => d.group !== "speaker");        // then the speakers only carry the room sound: leave them out
  for (const d of all) {
    if (d.r < 0.5 || (mixed && d.group === "speaker")) continue;
    seen.add(d.id);
    if (d.r > 2) groups.add(d.group);
    let dot = layer.querySelector<SVGCircleElement>(`#dot-${d.id}`);
    if (!dot) {
      dot = document.createElementNS(SVG, "circle");
      dot.id = `dot-${d.id}`;
      layer.append(dot);
    }
    dot.setAttribute("class", `${d.group}${d.high ? " high" : ""}`);
    dot.style.transform = `translate(${(d.x * 74).toFixed(1)}px, ${(d.y * 74).toFixed(1)}px)`;
    dot.style.r = `${d.r.toFixed(1)}px`;
  }
  for (const dot of [...layer.children]) if (!seen.has(dot.id.slice(4))) dot.remove();
  for (const key of Object.keys(GROUPS)) $(`key-${key}`).hidden = !groups.has(key);
  $("key-speaker").hidden = !groups.has("speaker");
}

function show(s: State) {
  last = s;
  const on = s.mode === "atmos", busy = s.starting;
  document.body.dataset.mode = on ? "on" : busy ? "busy" : "off";

  const helper = $<HTMLButtonElement>("helper");
  helper.dataset.state = s.helper;
  helper.setAttribute("aria-checked", String(s.helper === "on" || s.helper === "starting"));
  helper.disabled = s.helper === "starting" || s.helper === "unknown" || s.helper === "missing" || busy;
  $("helperText").textContent = HELPER[s.helper];

  const power = $<HTMLButtonElement>("power");
  power.setAttribute("aria-pressed", String(on));
  power.disabled = busy || s.helper === "starting" || (!on && !isMusicPage());
  $("powerText").textContent = busy ? "Starting" : on ? "3D sound is on" : "Turn on 3D sound";
  const elsewhere = on && tab?.id !== s.tabId ? "Playing from another tab" : "";
  $("track").textContent = on && s.track ? [s.track.title, s.track.artist].filter(Boolean).join(" · ") || elsewhere
    : busy ? (s.helper === "starting" ? "Loading the AI. The first time takes about half a minute." : "Connecting to the tab.")
    : on ? elsewhere || "Click to go back to normal sound"
    : isMusicPage() ? "This tab is playing its normal sound" : "Open a YouTube or YouTube Music tab first";

  const missing = s.helper === "missing";
  $("setup").hidden = !missing && !(s.outdated && !on && !busy);
  $("setupTitle").textContent = missing ? "Install the helper" : "Update available";
  $("setupText").textContent = missing ? "The AI runs in a small program on this PC. You only install it once." : "This plugin contains a newer helper. Updating is quick.";
  $("install").textContent = missing ? "Install" : "Update";
  power.hidden = missing;
  $("remove").hidden = missing || on || busy || s.helper === "starting" || s.helper === "unknown";
  $("error").textContent = s.error;
  $("live").hidden = !on;
  drawMap(s);
  const waiting = on && !s.status?.sounding;
  $("mapText").textContent = !waiting ? "" : s.status?.held ? "Paused" : "Sound starts in a moment";
  for (const v of VERSIONS) range(`version-${v.id}`).checked = s.version === v.id;
  $("intensityRow").hidden = s.version !== "mix" && s.version !== "plus";          // the others have no objects to spread
  $("delay").textContent = s.status ? `${s.status.delay.toFixed(1)} s` : "–";
  $("load").textContent = s.status ? `${Math.round(s.status.load)}%` : "–";
  $("dropouts").textContent = s.status ? String(s.status.underruns) : "–";
  $("note").textContent = s.status?.fallback ? "The graphics card is busy, so you hear stereo for a moment." : s.picture;
  if (document.activeElement !== range("intensity")) range("intensity").value = String(s.intensity);
  if (document.activeElement !== range("sync")) range("sync").value = String(s.syncMs);
  $("intensityValue").textContent = range("intensity").value;
  $("syncValue").textContent = `${range("sync").value} ms`;
  range("picture").checked = s.pictureDelay;
}

for (const v of VERSIONS) {
  const label = document.createElement("label"), input = document.createElement("input");
  const name = document.createElement("b"), about = document.createElement("small");
  Object.assign(input, { type: "radio", name: "version", id: `version-${v.id}` });
  input.onchange = () => send({ to: "background", type: "setVersion", version: v.id });
  name.textContent = v.name;
  about.textContent = v.about;
  label.append(input, name, about);
  $("versions").append(label);
}
for (const [key, name] of [...Object.entries(GROUPS), ["speaker", "Speakers in use"]]) {
  const item = document.createElement("li");
  item.id = `key-${key}`;
  item.className = key;
  item.textContent = name;
  $("keys").append(item);
}
$("keys").insertAdjacentHTML("beforeend", '<li class="above">Above you</li>');

const refresh = async () => show(await current());

$("power").onclick = () => {
  if (last.mode === "atmos") send({ to: "background", type: "setMode", mode: "default", tabId: -1 });
  else if (tab?.id) send({ to: "background", type: "setMode", mode: "atmos", tabId: tab.id });
};
$("helper").onclick = () => send({ to: "background", type: "setHelper", on: last.helper !== "on" });
$("install").onclick = () => void chrome.tabs.create({ url: "setup.html" });
const askRemove = (asking: boolean) => { $("removeAsk").hidden = asking; $("removeConfirm").hidden = !asking; };
$("removeAsk").onclick = () => askRemove(true);
$("removeNo").onclick = () => askRemove(false);
$("removeYes").onclick = () => { askRemove(false); send({ to: "background", type: "uninstall" }); };
range("intensity").oninput = () => {
  $("intensityValue").textContent = range("intensity").value;
  send({ to: "background", type: "setIntensity", intensity: Number(range("intensity").value) });
};
const picture = () => {
  $("syncValue").textContent = `${range("sync").value} ms`;
  send({ to: "background", type: "setPicture", syncMs: Number(range("sync").value), pictureDelay: range("picture").checked });
};
range("sync").oninput = picture;
range("picture").onchange = picture;

chrome.storage.onChanged.addListener(() => void refresh());
void (async () => {
  [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  await refresh();
  send({ to: "background", type: "checkHelper" });
})();
