// Watches the player on YouTube and YouTube Music.
import type { Message, VideoEvent } from "./messages";
import { PictureDelay } from "./picture-delay";
import { VideoWatcher } from "./video-events";

let alive = true;                                    // false after the plugin is reloaded
const tell = (m: Message) => {
  if (!alive) return;
  try { void chrome.runtime.sendMessage(m).catch(() => {}); } catch { alive = false; }
};

let on = false;
const delay = new PictureDelay((problem) => tell({ to: "background", type: "picture", problem }));
const watcher = new VideoWatcher((event: VideoEvent) => {
  tell({ to: "offscreen", type: "video", event });
  if (event.kind === "pause") delay.hold(true);
  if (event.kind === "resume") delay.hold(false);
  if (event.kind === "flush") delay.flush();
});

const isMain = (t: EventTarget | null): t is HTMLVideoElement =>
  t instanceof HTMLVideoElement && t.classList.contains("html5-main-video") && !t.closest("#inline-preview-player");

let lastTitle = "";
function track(video: HTMLVideoElement) {
  const text = (s: string) => document.querySelector(s)?.textContent?.trim() ?? "";
  const title = text("ytmusic-player-bar .title") || text("ytd-watch-metadata h1") || document.title.replace(/ - YouTube( Music)?$/, "");
  if (!title || title === lastTitle) return;
  lastTitle = title;
  const artist = text("ytmusic-player-bar .byline a") || text("ytd-watch-metadata ytd-channel-name a");
  tell({ to: "offscreen", type: "video", event: { kind: "track", title, artist, position: video.currentTime } });
  tell({ to: "background", type: "track", title, artist });
}

// Media events do not bubble, but they can be caught on the way down. This also covers
// videos that YouTube adds or replaces during in-page navigation.
for (const type of ["pause", "play", "playing", "ended", "seeking", "emptied"])
  document.addEventListener(type, (e) => { if (isMain(e.target)) watcher.on(type, e.target); }, true);
document.addEventListener("timeupdate", (e) => { if (isMain(e.target)) track(e.target); }, true);

chrome.runtime.onMessage.addListener((m: Message, _sender, reply) => {
  if (m.to !== "content") return;
  reply(true);
  if (m.type === "ping") return;
  if (m.on && !on) lastTitle = "";                                // send the title again
  const video = document.querySelector<HTMLVideoElement>("video.html5-main-video");
  if (m.on && !on && video?.paused) watcher.on("pause", video);   // started while paused
  on = m.on;
  delay.set(m.on ? video : null, m.delay);
});
tell({ to: "background", type: "hello" });
