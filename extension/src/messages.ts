// Messages between the parts of the plugin.
export type Mode = "default" | "atmos";

// The names shown to the user. The ids must match VERSIONS in helper/atmos_helper/session.py.
export const VERSIONS = [
  { id: "mix", name: "3D mix", about: "Instruments around you" },
  { id: "plus", name: "3D mix Plus", about: "Looks ahead, 5 s delay" },
  { id: "upmix", name: "Simple surround", about: "More speakers, no AI" },
  { id: "stereo", name: "Original stereo", about: "Front speakers only" },
] as const;
export type Version = (typeof VERSIONS)[number]["id"];

// x right, y up, z back, in metres; levels in dB. Names come from helper/atmos_helper/layout.py.
export interface Scene { speakers: number[]; parts: Record<string, [number, number, number, number]>; }

export type Helper = "unknown" | "off" | "starting" | "on" | "missing";      // missing: not installed

export interface HelperStatus {
  scene?: Scene;
  delay: number; load: number; fallback: boolean; underruns: number; held: boolean; sounding: boolean;
}

export interface State {
  mode: Mode;
  starting: boolean;
  tabId: number | null;
  helper: Helper;
  outdated: boolean;       // the plugin contains newer helper files than the installed ones
  track: { title: string; artist: string } | null;
  error: string;
  version: Version;
  intensity: number;
  syncMs: number;          // extra picture delay, set by the user
  pictureDelay: boolean;
  picture: string;         // why the picture delay is off, if it is
  status: HelperStatus | null;
}

export const initialState: State = {
  mode: "default", starting: false, tabId: null, helper: "unknown", outdated: false, track: null, error: "", version: "mix", intensity: 80,
  syncMs: 0, pictureDelay: true, picture: "", status: null,
};

export type Message =
  // popup -> background
  | { to: "background"; type: "setMode"; mode: Mode; tabId: number }
  | { to: "background"; type: "setHelper"; on: boolean }
  | { to: "background"; type: "checkHelper" }
  | { to: "background"; type: "uninstall" }
  | { to: "background"; type: "setVersion"; version: Version }
  | { to: "background"; type: "setIntensity"; intensity: number }
  | { to: "background"; type: "setPicture"; syncMs: number; pictureDelay: boolean }
  // background -> offscreen
  | { to: "offscreen"; type: "connect"; tabId: number; intensity: number; version: Version }
  | { to: "offscreen"; type: "capture"; streamId: string }
  | { to: "offscreen"; type: "stop" }
  | { to: "offscreen"; type: "send"; message: object }
  | { to: "offscreen"; type: "ping" }
  // offscreen -> background
  | { to: "background"; type: "status"; status: HelperStatus }
  | { to: "background"; type: "stopped"; error: string; offline: boolean }
  // content -> background and offscreen
  | { to: "background"; type: "picture"; problem: string }
  | { to: "background"; type: "hello" }
  | { to: "background"; type: "track"; title: string; artist: string }
  | { to: "offscreen"; type: "video"; event: VideoEvent }
  // background -> content
  | { to: "content"; type: "picture"; on: boolean; delay: number }
  | { to: "content"; type: "ping" };

export type VideoEvent =
  | { kind: "pause" } | { kind: "resume" } | { kind: "flush" }
  | { kind: "track"; title: string; artist: string; position: number };

export type Reply = { ok: boolean; error?: string; offline?: boolean };
