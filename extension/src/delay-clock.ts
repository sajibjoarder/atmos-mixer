// Time that stops while playback is held, so paused frames do not run out.
export class DelayClock {
  private heldAt: number | null = null;
  private lost = 0;
  constructor(private now: () => number = () => performance.now()) {}
  get time() { return (this.heldAt ?? this.now()) - this.lost; }
  get held() { return this.heldAt !== null; }
  hold(on: boolean) {
    if (on && this.heldAt === null) this.heldAt = this.now();
    else if (!on && this.heldAt !== null) { this.lost += this.now() - this.heldAt; this.heldAt = null; }
  }
}

// Which stored frames are due. Slots are reused in order.
export class FrameQueue {
  private times: number[] = [];
  private first = 0;
  constructor(readonly capacity: number) {}
  get length() { return this.times.length; }
  clear() { this.first = (this.first + this.times.length) % this.capacity; this.times = []; }
  // Returns the slot to store a new frame in, or -1 when full.
  push(time: number): number {
    if (this.times.length === this.capacity) return -1;
    this.times.push(time);
    return (this.first + this.times.length - 1) % this.capacity;
  }
  // The newest frame that is due. Before any is due, the oldest one, so the picture waits instead of jumping.
  due(time: number): number {
    while (this.times.length > 1 && this.times[1] <= time) { this.times.shift(); this.first = (this.first + 1) % this.capacity; }
    return this.times.length ? this.first : -1;
  }
}
