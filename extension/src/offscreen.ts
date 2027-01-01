// Captures the tab and talks to the helper. Lives only while Atmos mode is on.
import type { Message, Reply, VideoEvent } from "./messages";
import { packet } from "./packet";

const HELPER = "ws://127.0.0.1:8765";
const RATE = 48000;

let socket: WebSocket | null = null;
let stream: MediaStream | null = null;
let context: AudioContext | null = null;
let tabId = -1;
let generation = 1, sequence = 0, sent = 0;
let finished = false;

const tell = (m: Message) => void chrome.runtime.sendMessage(m).catch(() => {});
const send = (m: object) => { if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(m)); };

// Ends capture first, so the tab is audible again at once.
function stop(error = "", offline = false) {
  if (finished) return;
  finished = true;
  stream?.getTracks().forEach((t) => t.stop());
  void context?.close().catch(() => {});
  send({ type: "stop" });
  socket?.close();
  socket = null;
  tell({ to: "background", type: "stopped", error, offline });
}

async function connect(intensity: number, version: string): Promise<Reply> {
  const { token } = await (await fetch(chrome.runtime.getURL("config.json"))).json();
  return new Promise((resolve) => {
    let started = false, problem = "";
    const ws = (socket = new WebSocket(HELPER));
    ws.binaryType = "arraybuffer";
    const timer = setTimeout(() => ws.close(), 12000);
    ws.onopen = () => {
      ws.send(JSON.stringify({ type: "hello", token }));
      ws.send(JSON.stringify({ type: "start", generation }));
    };
    ws.onmessage = (e) => {
      const m = JSON.parse(e.data as string);
      if (m.type === "started") {
        started = true;
        clearTimeout(timer);
        send({ type: "setIntensity", value: intensity });
        send({ type: "setMode", value: version });
        resolve({ ok: true });
      } else if (m.type === "status") {
        tell({ to: "background", type: "status", status: m });
      } else if (m.type === "error") {
        problem = m.message;
      }
    };
    ws.onclose = (e) => {
      clearTimeout(timer);
      if (e.code === 4001) problem = "The helper refused the token. Rebuild the plugin and reload it.";
      if (e.code === 4002) problem = "The helper is already in use by another tab.";
      const offline = !problem;
      if (started) stop(problem || "The helper stopped, so normal sound is back.", offline);
      else resolve({ ok: false, error: problem || "The helper stopped.", offline });
    };
  });
}

async function capture(streamId: string): Promise<Reply> {
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        mandatory: { chromeMediaSource: "tab", chromeMediaSourceId: streamId },
        optional: [{ echoCancellation: false }, { noiseSuppression: false }, { autoGainControl: false }],
      },
    } as unknown as MediaStreamConstraints);
    stream.getAudioTracks()[0].onended = () => stop("The tab's sound is no longer available.");
    context = new AudioContext({ sampleRate: RATE, latencyHint: "interactive" });
    if (context.sampleRate !== RATE) throw new Error(`Chrome gave ${context.sampleRate} Hz instead of ${RATE} Hz.`);
    await context.audioWorklet.addModule("worklet.js");
    const node = new AudioWorkletNode(context, "capture", { channelCount: 2, channelCountMode: "explicit" });
    node.port.onmessage = (e: MessageEvent<ArrayBuffer>) => {
      if (socket?.readyState !== WebSocket.OPEN || finished) return;
      if (socket.bufferedAmount > 2_000_000) return stop("The helper stopped reading sound.", true);
      const frames = e.data.byteLength / 8;
      socket.send(packet(e.data, generation, sequence++, sent));
      sent += frames;
    };
    context.createMediaStreamSource(stream).connect(node);
    node.connect(context.destination);              // the node only outputs silence; this keeps it running
    await context.resume();
    return { ok: true };
  } catch (e) {
    const error = e instanceof Error ? e.message : String(e);
    stop(error);
    return { ok: false, error };
  }
}

function onVideo(event: VideoEvent) {
  if (event.kind === "flush") send({ type: "flush", generation: ++generation });
  else if (event.kind === "track") send({ type: "track", title: event.title, artist: event.artist, position: event.position });
  else send({ type: event.kind });
}

chrome.runtime.onMessage.addListener((m: Message, sender, reply: (r: Reply) => void) => {
  if (m.to !== "offscreen") return false;
  switch (m.type) {
    case "ping": reply({ ok: true }); return false;
    case "connect": tabId = m.tabId; void connect(m.intensity, m.version).then(reply); return true;
    case "capture": void capture(m.streamId).then(reply); return true;
    case "stop": stop(); reply({ ok: true }); return false;
    case "send": send(m.message); return false;
    case "video": if (sender.tab?.id === tabId) onVideo(m.event); return false;
  }
});
