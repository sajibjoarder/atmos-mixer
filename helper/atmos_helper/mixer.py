"""Auto-mixer: turns parts into bed channels and moving objects, using rules from mix.toml."""
import tomllib
from pathlib import Path

import numpy as np
from scipy.signal import butter, oaconvolve, sosfilt

from .layout import (BL, BR, FL, FOLD, FR, HEIGHTS, HOP, LFE, MONO_PARTS, N_BED, N_OBJ, N_OUT, PARTS, RAISED_PARTS, RATE,
                     SL, SLOTS, SR, STEP, TBL, TBR, TFL, TFR, from_angles, slots_of)
from .safety import BED_WEIGHT, Limiter, Matcher, SlowAverage, db, surround_weight
from .upmix import Upmix

CONFIG = Path(__file__).parents[1] / "mix.toml"
STEM_OF = {"lead": "vocals", "backing": "vocals", "kick": "drums", "snare": "drums", "cymbals": "drums", "bass": "bass",
           "guitar": "guitar", "piano": "piano", "plucks": "other", "pads": "other", "high": "other"}
AMBIENCE_BEDS = ((SL, 0, "side"), (SR, 1, "side"), (BL, 0, "rear"), (BR, 1, "rear"),
                 (TFL, 0, "top"), (TFR, 1, "top"), (TBL, 0, "top"), (TBR, 1, "top"))


def load_config(path=CONFIG):
    with open(path, "rb") as f:
        c = tomllib.load(f)
    for part in PARTS:
        v = c["positions"][part]
        if len(v) != (2 if part in MONO_PARTS else 3):
            raise ValueError(f"mix.toml: wrong number of values for position '{part}'")
        if v[-1] != 0 and part not in RAISED_PARTS:
            raise ValueError(f"mix.toml: '{part}' must stay at ear level (elevation 0)")
    if any(abs(a) > 30 for a in c["positions"]["lead"][:1]):
        raise ValueError("mix.toml: the lead vocal must stay in front (azimuth -30 to 30)")
    return c


class Activity:
    """Which parts are playing, with separate on/off levels and a confirmation time."""

    def __init__(self, cfg):
        self.cfg, self.on = cfg, {p: False for p in PARTS}
        self.level = {p: SlowAverage(2) for p in PARTS}
        self.waiting = {p: 0 for p in PARTS}
        self.hops = 0

    def push(self, power, total):
        self.hops += 1
        if total < 1e-7:
            return
        confirm = 1 if self.hops <= 6 else round(self.cfg["confirm_seconds"] * RATE / HOP)
        for p in PARTS:
            level = db(self.level[p].push(power[p] / total))
            limit = self.cfg["inactive_db"] if self.on[p] else self.cfg["active_db"]
            self.waiting[p] = self.waiting[p] + 1 if (level > limit) != self.on[p] else 0
            if self.waiting[p] >= confirm:
                self.on[p], self.waiting[p] = not self.on[p], 0


def arrange(base, on, main=None, width=35):
    """Gap filling. `main` is the instrument that plays in front when nobody sings. Returns {part: [left azimuth, right azimuth, elevation]}. Mono parts use the left value."""
    t = {p: [v[0], v[0], v[1]] if p in MONO_PARTS else list(v) for p, v in base.items()}
    if main:
        t[main], on = [-width, width, 0], {**on, main: False}   # the others fill the sides and rear
    free = on["plucks"]                     # short synth notes are the most flexible part
    if on["guitar"] != on["piano"]:         # one side would be empty
        present, missing = ("guitar", "piano") if on["guitar"] else ("piano", "guitar")
        if free:
            t["plucks"], free = list(base[missing]), False
        else:
            t[present] = [-90, 90, 0]       # open the single instrument across both sides
    elif not on["guitar"] and free:
        t["plucks"], free = [-90, 90, 0], False
    if not on["pads"]:                      # the rear would be empty
        if free:
            t["plucks"] = list(base["pads"])
        elif on["guitar"] and on["piano"]:
            t["guitar"], t["piano"] = [-125, -95, 0], [95, 125, 0]
    if on["cymbals"]:                       # keep both the front and the rear heights alive
        if on["backing"] and not on["high"]:
            t["cymbals"] = [-115, 115, 60]
        elif not on["backing"] and not on["high"]:
            t["cymbals"] = [-90, 90, 60]
    return t


FILL_PARTS = ("guitar", "piano", "plucks", "pads")


class FrontPart:
    """Chooses the instrument that plays in front when nobody sings. None: leave everything in place."""

    def __init__(self, cfg):
        self.wait = round(cfg["front_after_seconds"] * RATE / HOP)
        self.level = {p: SlowAverage(6) for p in FILL_PARTS + ("rhythm",)}
        self.main, self.quiet = None, 0

    def push(self, power, on, starting):
        now = {p: power[p] for p in FILL_PARTS}
        now["rhythm"] = power["kick"] + power["snare"] + power["bass"]
        if sum(now.values()) > 1e-7:
            for p, v in now.items():
                self.level[p].push(v)
        self.quiet = 0 if on["lead"] or on["backing"] else self.quiet + 1
        playing = {p: self.level[p].value for p in FILL_PARTS if on[p]}
        if not self.quiet or not playing:
            self.main = None
        elif starting or self.quiet >= self.wait:
            best = max(playing, key=playing.get)
            needed = self.level["rhythm"].value * (0.5 if self.main else 1)     # 3 dB steps, so it does not flip
            if self.main not in playing or playing[best] > 2 * playing[self.main]:
                self.main = best
            if playing[self.main] < needed:
                self.main = None                # drums and bass already carry the front
        return self.main


def zone_db(azimuth, elevation, zones):
    """Extra level for a direction. Changes smoothly, so gliding objects do not jump in loudness."""
    az, el = np.radians(azimuth), np.radians(elevation)
    up = np.clip(np.sin(el) / np.sin(np.radians(40)), 0, 1)
    back = np.clip(-np.cos(az) / np.cos(np.radians(45)), 0, 1)
    side = np.clip(np.abs(np.sin(az)) - back, 0, 1)
    return up * zones["top"] + (1 - up) * (back * zones["rear"] + side * zones["side"] + (1 - back - side) * zones["front"])


class Mixer:
    """push() takes one hop of parts and returns finished audio, positions and the other versions of the same sound."""
    delay = Limiter.delay

    def __init__(self, sources, config=None):
        self.cfg = config or load_config()
        self.sources = tuple(sources)
        safety = self.cfg["safety"]
        self.activity = Activity(self.cfg["automix"])
        self.front_part = FrontPart(self.cfg["automix"])
        self.matcher = Matcher(N_OUT, safety["max_loudness_change_db"], safety["max_tone_change_db"])
        self.limiter = Limiter(N_OUT, safety["ceiling_dbtp"])
        self.stereo_limiter = Limiter(2, 0.0)       # same delay for A/B; only acts above 0 dBTP
        self.upmix = Upmix()
        self.upmix_matcher = Matcher(N_BED, safety["max_loudness_change_db"], 0.0)
        self.upmix_limiter = Limiter(N_BED, safety["ceiling_dbtp"])
        self.layout = arrange(self.cfg["positions"], self.activity.on)
        self.angles = self._targets()
        self.zone_gain = self._zone_gain()
        self.since_change = 10 ** 6
        self.changes = 0
        self.share = np.full(len(PARTS), self._share(1.0))
        self.last_positions = np.repeat(from_angles(*self.angles.T)[None], 1, 0)
        self.lfe_filter = butter(4, self.cfg["bass"]["lfe_cutoff_hz"], fs=RATE, output="sos")
        self.lfe_state = np.zeros((2, 2))
        self.fill_filter = butter(8, 250, "high", fs=RATE, output="sos")
        self.fill_state = np.zeros((4, 2, 2))
        self.bright_filter = butter(2, 2500, "high", fs=RATE, output="sos")
        self.bright_state = np.zeros((1, 2, 2))
        self.fill_db = {z: min(-6.0, self.cfg["fill"]["max_level_db"]) for z in ("rear", "top")}
        self.zone_power = {z: SlowAverage(4) for z in ("front", "rear", "top")}
        rng = np.random.default_rng(7)              # fixed, so every render is the same
        self.scatter, self.tails = [], [np.zeros(1199) for _ in AMBIENCE_BEDS]
        for _ in AMBIENCE_BEDS:                     # 25 ms of sparse, decaying echoes per speaker
            h = np.zeros(1200)
            at = (np.arange(24) * 50 + rng.integers(0, 50, 24))
            h[at] = rng.choice([-1, 1], 24) * 10 ** (-at / 1200)
            self.scatter.append(h / np.sqrt((h ** 2).sum()))

    @property
    def intensity(self):
        return float(np.clip(self.cfg["mix"]["intensity"], 0, 100)) / 100

    def _share(self, agreement):
        c = self.cfg["confidence"]
        # Agreement is usually above 0.9, so use 0.7 to 0.95 as the working range.
        s = c["minimum"] + (c["maximum"] - c["minimum"]) * np.clip((agreement - 0.7) / 0.25, 0, 1)
        return s * (0.4 + 0.6 * self.intensity)

    def _targets(self):
        """Azimuth and elevation of every slot. Low intensity pulls everything towards a stereo stage."""
        k, out = self.intensity, np.zeros((N_OBJ, 2))
        for part in PARTS:
            left, right, el = self.layout[part]
            slots = slots_of(part)
            stage = (0,) if len(slots) == 1 else (-30, 30)
            for slot, near, far in zip(slots, stage, (left, right)):
                out[slot] = near + (far - near) * k, el * k
        return out

    def _zone_gain(self):
        return 10 ** (zone_db(*self.angles.T, self.cfg["zones_db"]) * self.intensity / 20)

    def _measure_zones(self, out):
        power = np.mean(out ** 2, -1)
        azimuth, elevation = self.angles.T
        objects, high = power[N_BED:], elevation > 20
        back = (np.abs(azimuth) > 105) & ~high
        front = (np.abs(azimuth) < 50) & ~high
        now = {"front": power[:LFE].sum() + objects[front].sum(), "rear": power[[BL, BR]].sum() + objects[back].sum(),
               "top": power[list(HEIGHTS)].sum() + objects[high].sum()}
        if now["front"] > 1e-7:
            for zone, p in now.items():
                self.zone_power[zone].push(p)

    def _steer_fill(self):
        """Moves the diffuse copy slowly towards the wanted rear and height levels."""
        f = self.cfg["fill"]
        if not self.zone_power["front"].n:
            return
        front = db(self.zone_power["front"].value)
        for zone in self.fill_db:
            error = f[zone + "_target_db"] - (db(self.zone_power[zone].value) - front)
            step = np.clip(0.2 * error, -0.5, 0.5)                  # at most 1 dB per second
            self.fill_db[zone] = float(min(max(self.fill_db[zone] + step, -30.0), f["max_level_db"]))

    def _glide(self):
        seconds = self.cfg["automix"]["glide_seconds"]
        target, steps = self._targets(), HOP // STEP
        keep = np.exp(-3 * np.arange(1, steps + 1) * STEP / RATE / seconds)[:, None, None]  # 95% there after glide_seconds
        path = target + (self.angles - target) * keep
        self.angles = path[-1]
        return path

    def push(self, slots, front, ambience, ambience_high, orig, agreement):
        """All arrays are (channels, HOP); agreement is one value per stem."""
        cfg, k = self.cfg, self.intensity
        by_stem = dict(zip(self.sources, agreement))
        power = {p: float(np.mean(slots[slots_of(p)] ** 2, -1).sum()) for p in PARTS}
        before = dict(self.activity.on)
        self.activity.push(power, float(np.mean(orig ** 2, -1).sum()))
        self.since_change += 1
        main = self.front_part.push(power, self.activity.on, self.activity.hops <= 6)
        new = arrange(cfg["positions"], self.activity.on, main, cfg["automix"]["front_width"])
        settled = self.since_change * HOP / RATE >= cfg["automix"]["hold_seconds"] or self.activity.hops <= 6
        if new != self.layout and settled:
            self.layout, self.since_change = new, 0
            self.changes += before != self.activity.on or self.activity.hops > 6

        path = self._glide()
        ramp = np.arange(1, HOP + 1) / HOP
        old_zone, self.zone_gain = self.zone_gain, self._zone_gain()
        zone = old_zone[:, None] + (self.zone_gain - old_zone)[:, None] * ramp
        share = np.array([self._share(by_stem.get(STEM_OF[p], 1.0)) for p in PARTS])
        out = np.zeros((N_OUT, HOP))
        out[[FL, FR]] = front + ambience * np.sqrt(1 - k)
        for i, part in enumerate(PARTS):
            rows = slots_of(part)
            level = 10 ** (cfg["levels_db"][part] / 20)
            s = self.share[i] + (share[i] - self.share[i]) * ramp
            # A phantom centre uses two speakers, so one object needs 3 dB more for the same power.
            equal = np.sqrt(2) if part in MONO_PARTS else 1.0
            out[[N_BED + r for r in rows]] = slots[rows] * level * s * equal * zone[rows]
            out[[FL, FR]] += FOLD[:, rows] @ (slots[rows] * level * (1 - s))
        self.share = share

        out[[FL, FR]] *= 10 ** (cfg["zones_db"]["front"] * k / 20)

        bass = slots[slots_of("kick")].sum(0) + slots[slots_of("bass")].sum(0)
        low, self.lfe_state = sosfilt(self.lfe_filter, bass, zi=self.lfe_state)
        out[LFE] = low * 10 ** (cfg["bass"]["lfe_db"] / 20)

        a = cfg["ambience"]
        around = k * 10 ** (a["level_db"] / 10)                 # energy moved off the front
        total = a["side"] + a["rear"] + a["top"]
        f = cfg["fill"]
        players = [slots_of(p) for p in FILL_PARTS]
        fill = np.stack([slots[[p[c] for p in players]].sum(0) for c in (0, 1)])
        fill, self.fill_state = sosfilt(self.fill_filter, fill, zi=self.fill_state)
        fill *= np.sqrt(k / 2)                                  # the same level as one instrument pair, split over left and right
        bright, self.bright_state = sosfilt(self.bright_filter, fill, zi=self.bright_state)
        fill_for = {"rear": fill, "top": fill + bright * (10 ** (cfg["height"]["brightness_db"] / 20) - 1)}
        old_fill = dict(self.fill_db)
        self._steer_fill()
        fill_gain = {z: 10 ** ((old_fill[z] + (self.fill_db[z] - old_fill[z]) * ramp) / 20) for z in old_fill}
        for i, (bed, side, zone) in enumerate(AMBIENCE_BEDS):
            speakers = 2 if zone == "top" else 1
            dry = (ambience_high if zone == "top" else ambience)[side] * np.sqrt(around * a[zone] / total / speakers)
            if zone in fill_gain:
                dry = dry + fill_for[zone][side] * fill_gain[zone] / np.sqrt(speakers)
            wet = oaconvolve(dry, self.scatter[i])
            wet[:1199] += self.tails[i]
            self.tails[i] = wet[HOP:]
            out[bed] = wet[:HOP] * 10 ** (cfg["zones_db"][zone] * k / 20)

        self._measure_zones(out)
        weight = np.concatenate([BED_WEIGHT, surround_weight(*self.angles.T)])
        out = np.nan_to_num(self.matcher.push(out, orig, weight), nan=0, posinf=0, neginf=0)
        final = self.limiter.push(out)
        positions = from_angles(path[..., 0], path[..., 1]).astype(np.float32)
        # The limiter delays sound by exactly one step, so delay positions by one step too.
        delayed = np.concatenate([self.last_positions, positions[:-1]])
        self.last_positions = positions[-1:]
        surround = self.upmix_matcher.push(self.upmix.push(orig), orig, BED_WEIGHT)
        others = {"stereo": self.stereo_limiter.push(orig), "upmix": self.upmix_limiter.push(surround)}
        return final, delayed.astype(np.float32), others
