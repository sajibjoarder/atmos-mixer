// Shows the video late, to match the sound. Frames stay on the GPU (WebGL 2 textures).
import { DelayClock, FrameQueue } from "./delay-clock";

const MAX_FPS = 30, MAX_SECONDS = 6.5;
// A longer delay stores more frames, so they are smaller: at most about 400 MB of GPU memory.
const limit = (ms: number) => (ms > 3500 ? { w: 960, h: 540 } : { w: 1280, h: 720 });

const VERTEX = `#version 300 es
out vec2 uv;
void main() { vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2); uv = p; gl_Position = vec4(p * 2.0 - 1.0, 0, 1); }`;
const FRAGMENT = `#version 300 es
precision mediump float; uniform sampler2D image; in vec2 uv; out vec4 color;
void main() { color = vec4(texture(image, uv).rgb, 1); }`;

export class PictureDelay {
  private video: HTMLVideoElement | null = null;
  private canvas: HTMLCanvasElement | null = null;
  private gl: WebGL2RenderingContext | null = null;
  private incoming: WebGLTexture | null = null;
  private frames: { texture: WebGLTexture; buffer: WebGLFramebuffer }[] = [];
  private queue = new FrameQueue(1);
  private clock = new DelayClock();
  private delay = 0;
  private width = 0;
  private height = 0;
  private lastStored = -1e9;
  private callback = 0;
  private animation = 0;
  private failed: HTMLVideoElement | null = null;
  private failedSource = "";

  constructor(private report: (problem: string) => void) {}

  hold(on: boolean) { this.clock.hold(on); }
  flush() { this.queue.clear(); this.lastStored = -1e9; }

  set(video: HTMLVideoElement | null, seconds: number) {
    const wanted = Math.min(seconds, MAX_SECONDS) * 1000;
    // Small changes in the measured delay would make the picture stutter.
    if (Math.abs(wanted - this.delay) > 40) this.delay = wanted;
    if (!video || seconds <= 0) return this.stop();
    if (video === this.failed && video.currentSrc === this.failedSource) return;
    if (video === this.video && this.canvas?.isConnected) return;
    this.stop();
    this.start(video);
  }

  private fail(problem: string) {
    this.failed = this.video;
    this.failedSource = this.video?.currentSrc ?? "";
    this.stop();
    this.report(problem);
  }

  private start(video: HTMLVideoElement) {
    this.video = video;
    const canvas = document.createElement("canvas");
    canvas.style.cssText = "position:absolute;pointer-events:none;";
    const gl = canvas.getContext("webgl2", { alpha: false, antialias: false, desynchronized: true });
    if (!gl) return this.fail("This browser cannot delay the picture.");
    this.canvas = canvas;
    this.gl = gl;
    canvas.addEventListener("webglcontextlost", () => { if (this.canvas === canvas) this.fail("The picture delay stopped."); });
    const program = gl.createProgram()!;
    for (const [type, source] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]] as const) {
      const shader = gl.createShader(type)!;
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      gl.attachShader(program, shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) return this.fail("The picture delay could not start.");
    gl.useProgram(program);
    gl.bindVertexArray(gl.createVertexArray());
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
    this.incoming = this.texture();
    this.clock = new DelayClock();
    this.clock.hold(video.paused);
    video.after(canvas);                             // above the video, below captions, ads and controls
    this.callback = video.requestVideoFrameCallback(this.store);
    this.animation = requestAnimationFrame(this.draw);
  }

  private texture() {
    const gl = this.gl!, t = gl.createTexture()!;
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    return t;
  }

  private allocate(w: number, h: number) {
    const gl = this.gl!;
    const max = limit(this.delay);
    const scale = Math.min(1, max.w / w, max.h / h);
    this.width = Math.round(w * scale);
    this.height = Math.round(h * scale);
    for (const f of this.frames) { gl.deleteTexture(f.texture); gl.deleteFramebuffer(f.buffer); }
    this.frames = [];
    this.queue = new FrameQueue(Math.ceil((MAX_SECONDS + 0.3) * MAX_FPS));
  }

  // Textures are created as needed, so memory follows the real delay.
  private slot(i: number) {
    const gl = this.gl!;
    if (!this.frames[i]) {
      const texture = this.texture(), buffer = gl.createFramebuffer()!;
      gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA8, this.width, this.height);
      gl.bindFramebuffer(gl.FRAMEBUFFER, buffer);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
      this.frames[i] = { texture, buffer };
    }
    return this.frames[i];
  }

  private size = "";
  private store = () => {
    const { video, gl } = this;
    if (!video || !gl) return;
    this.callback = video.requestVideoFrameCallback(this.store);
    const now = this.clock.time;
    const w = video.videoWidth, h = video.videoHeight;
    if (!w || !h || now - this.lastStored < 1000 / MAX_FPS - 4) return;
    const size = `${w}x${h} in ${limit(this.delay).w}`;
    if (this.size !== size) { this.size = size; this.allocate(w, h); }
    try {
      gl.bindTexture(gl.TEXTURE_2D, this.incoming);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, video);
    } catch {
      return this.fail("This video is copy-protected, so its picture cannot be delayed.");
    }
    const i = this.queue.push(now);
    if (i < 0) return;
    this.lastStored = now;
    const slot = this.slot(i);
    gl.bindFramebuffer(gl.FRAMEBUFFER, slot.buffer);
    gl.viewport(0, 0, this.width, this.height);
    gl.bindTexture(gl.TEXTURE_2D, this.incoming);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };

  private draw = () => {
    const { video, canvas, gl } = this;
    if (!video || !canvas || !gl) return;
    this.animation = requestAnimationFrame(this.draw);
    const i = this.queue.due(this.clock.time - this.delay);
    canvas.style.visibility = i < 0 ? "hidden" : "visible";
    if (i < 0) return;
    // Follow the video through resize, theatre mode and full screen.
    const place = { left: `${video.offsetLeft}px`, top: `${video.offsetTop}px`, width: `${video.offsetWidth}px`, height: `${video.offsetHeight}px` };
    for (const [k, v] of Object.entries(place)) if (canvas.style.getPropertyValue(k) !== v) canvas.style.setProperty(k, v);
    if (canvas.width !== this.width || canvas.height !== this.height) { canvas.width = this.width; canvas.height = this.height; }
    canvas.style.objectFit = "contain";
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, this.width, this.height);
    gl.bindTexture(gl.TEXTURE_2D, this.frames[i].texture);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };

  private stop() {
    if (this.video) this.video.cancelVideoFrameCallback(this.callback);
    cancelAnimationFrame(this.animation);
    this.canvas?.remove();
    this.gl?.getExtension("WEBGL_lose_context")?.loseContext();   // frees all stored frames now
    this.video = this.canvas = this.gl = this.incoming = null;
    this.frames = [];
    this.size = "";
    this.queue = new FrameQueue(1);
    this.lastStored = -1e9;
  }
}
