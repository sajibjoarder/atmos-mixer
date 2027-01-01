// Switches modes and keeps the state that the popup shows.
import { installed, startHelper, stopHelper, tellHelper, uninstallHelper } from "./helper-control";
import { initialState, type Message, type Mode, type Reply, type State } from "./messages";

const OFFSCREEN = "offscreen.html";

async function load(): Promise<State> {
  const { state } = await chrome.storage.session.get("state");
  const { settings } = await chrome.storage.local.get("settings");
  return { ...initialState, ...(settings as object), ...(state as object) };
}

let queue: Promise<unknown> = Promise.resolve();
function update(change: Partial<State>): Promise<State> {
  const next = queue.then(async () => {
    const state = { ...(await load()), ...change };
    await chrome.storage.session.set({ state });
    const { intensity, syncMs, pictureDelay, version } = state;
    await chrome.storage.local.set({ settings: { intensity, syncMs, pictureDelay, version } });
    return state;
  });
  queue = next.catch(() => {});
  return next;
}

const hasOffscreen = async () =>
  (await chrome.runtime.getContexts({ contextTypes: ["OFFSCREEN_DOCUMENT" as chrome.runtime.ContextType] })).length > 0;
const ask = (m: Message): Promise<Reply> => chrome.runtime.sendMessage(m);

async function closeOffscreen() {
  if (await hasOffscreen()) await chrome.offscreen.closeDocument().catch(() => {});
}

async function picture(state: State) {
  if (state.tabId === null) return;
  const on = state.mode === "atmos" && state.pictureDelay && !!state.status;
  const delay = on ? Math.max(0, state.status!.delay + state.syncMs / 1000) : 0;
  const m: Message = { to: "content", type: "picture", on, delay };
  await chrome.tabs.sendMessage(state.tabId, m).catch(() => {});
}

async function toDefault(error = "", helper?: State["helper"]) {
  await closeOffscreen();                           // also ends any capture, so the tab is audible again
  const before = await load();
  await picture({ ...before, mode: "default" });
  await update({ mode: "default", starting: false, tabId: null, status: null, track: null, error, picture: "", ...(helper ? { helper } : {}) });
  await chrome.action.setBadgeText({ text: "" });
}

async function toAtmos(tabId: number) {
  await closeOffscreen();
  await update({ starting: true, error: "", tabId, status: null, track: null, picture: "", helper: "starting" });
  try {
    const page: Message = { to: "content", type: "ping" };
    if (!(await chrome.tabs.sendMessage(tabId, page).catch(() => false)))
      return await toDefault("Reload the YouTube page once, then turn on 3D sound again.", (await tellHelper("ping")) ? "on" : "off");
    const started = await startHelper();
    if (started.helper !== "on") return await toDefault(started.error, started.helper);
    const state = await update({ helper: "on" });
    await chrome.offscreen.createDocument({
      url: OFFSCREEN, reasons: ["USER_MEDIA" as chrome.offscreen.Reason], justification: "Captures the tab's sound for the local mixer.",
    });
    // Connect first. The tab is only captured, and so muted, when the helper is ready.
    const connected = await ask({ to: "offscreen", type: "connect", tabId, intensity: state.intensity, version: state.version });
    if (!connected.ok) return await toDefault(connected.error, connected.offline ? "off" : "on");
    const streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tabId });
    const captured = await ask({ to: "offscreen", type: "capture", streamId });
    if (!captured.ok) return await toDefault(captured.error, "on");
    await update({ mode: "atmos", starting: false, helper: "on" });
    await chrome.action.setBadgeText({ text: "3D" });
  } catch (e) {
    await toDefault(e instanceof Error ? e.message : String(e));
  }
}

let switching: Promise<void> = Promise.resolve();
const setMode = (mode: Mode, tabId: number) =>
  (switching = switching.then(() => (mode === "atmos" ? toAtmos(tabId) : toDefault())).catch(() => {}));

async function setHelper(on: boolean) {
  if (on) {
    await update({ helper: "starting", error: "" });
    await update(await startHelper());
  } else {
    await toDefault();                              // normal sound first
    await stopHelper();
    await update({ helper: "off" });
  }
}

async function checkHelper() {
  const before = await load();
  if (before.mode === "atmos" || before.starting || before.helper === "starting") return;
  const [running, found] = await Promise.all([tellHelper("ping"), installed()]);
  await update({ helper: running ? "on" : found.installed ? "off" : "missing", outdated: found.outdated, ...(found.installed ? {} : { error: "" }) });
}

async function uninstall() {
  await toDefault();
  await update({ helper: "unknown" });
  const error = await uninstallHelper();
  await update({ error });
  await checkHelper();
}

async function handle(m: Message, sender: chrome.runtime.MessageSender) {
  if (m.to !== "background") return;
  switch (m.type) {
    case "setMode": return setMode(m.mode, m.tabId);
    case "setHelper": return (switching = switching.then(() => setHelper(m.on)).catch(() => {}));
    case "checkHelper": return (switching = switching.then(checkHelper).catch(() => {}));
    case "uninstall": return (switching = switching.then(uninstall).catch(() => {}));
    case "track":
      if (sender.tab?.id === (await load()).tabId) await update({ track: { title: m.title, artist: m.artist } });
      return;
    case "setVersion":
      await update({ version: m.version });
      return void ask({ to: "offscreen", type: "send", message: { type: "setMode", value: m.version } }).catch(() => {});
    case "setIntensity":
      await update({ intensity: m.intensity });
      return void ask({ to: "offscreen", type: "send", message: { type: "setIntensity", value: m.intensity } }).catch(() => {});
    case "setPicture": return picture(await update({ syncMs: m.syncMs, pictureDelay: m.pictureDelay, picture: "" }));
    case "status": {
      const before = await load();
      if (before.mode === "atmos") await picture(await update({ status: m.status }));
      return;
    }
    case "stopped": {
      // Errors while starting are reported by toAtmos itself.
      if ((await load()).mode === "atmos") await toDefault(m.error, m.offline ? "off" : "on");
      return;
    }
    case "picture": return void (await update({ picture: m.problem }));
    case "hello": {                                  // the page was reloaded while captured
      const state = await load();
      if (sender.tab?.id === state.tabId) await picture(state);
      return;
    }
  }
}

chrome.runtime.onMessage.addListener((m: Message, sender, reply) => {
  if (m.to !== "background") return false;
  void handle(m, sender).then(() => reply({ ok: true }));
  return true;
});

chrome.tabs.onRemoved.addListener(async (id) => { if ((await load()).tabId === id) await setMode("default", id); });

// After a crash or browser restart, never claim that Atmos is still on.
void (async () => {
  const state = await load();
  if (state.starting || state.helper === "starting") await update({ starting: false, helper: "unknown" });
  if (state.mode === "atmos" && !(await hasOffscreen())) await toDefault("3D sound was interrupted.");
})();
