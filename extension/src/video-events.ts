// Turns raw video element events into pause, resume, flush and track messages.
import type { VideoEvent } from "./messages";

export interface VideoLike { paused: boolean; ended: boolean; currentTime: number; }

export class VideoWatcher {
  private held = false;
  private endedNaturally = false;
  constructor(private emit: (e: VideoEvent) => void) {}

  on(type: string, video: VideoLike) {
    switch (type) {
      case "pause":
        // At the natural end, let the last seconds play out.
        if (!video.ended && !this.held) { this.held = true; this.emit({ kind: "pause" }); }
        break;
      case "play":
      case "playing":
        if (this.held) { this.held = false; this.emit({ kind: "resume" }); }
        if (type === "playing") this.endedNaturally = false;
        break;
      case "ended":
        this.endedNaturally = true;
        break;
      case "seeking":
      case "emptied":
        // A new song after a natural end, or a repeat, follows on without a cut.
        if (!this.endedNaturally) this.emit({ kind: "flush" });
        break;
    }
  }
}
