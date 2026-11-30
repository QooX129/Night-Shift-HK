import { playDoorSample } from "./door-samples.mjs?v=sound-5";

export const SOUND_LEVELS = Object.freeze(
{
  "engine": 0.15,
  "road": 0.4,
  "brake": 0.4,
  "skid": 0.25,
  "contact": 0.7,
  "parkingBrake": 0.55,
  "doorOpen": 1,
  "doorClose": 1,
  "offer": 0.5,
  "accepted": 0.5,
  "fare": 0.51,
  "warning": 0.51,
  "rain": 1,
  "night": 0.4
});

export const SOUND_GROUPS = Object.freeze({
  engine: "sfx", road: "sfx", brake: "sfx", skid: "sfx", contact: "sfx",
  parkingBrake: "sfx", doorOpen: "sfx", doorClose: "sfx", offer: "notice", accepted: "notice",
  fare: "notice", warning: "notice", rain: "ambience", night: "ambience",
});

function passengerStopReady(state) {
  if (state.fuel <= 0 || state.boarding || Math.abs(state.speed) > .6) return false;
  return (["pickup", "onboard"].includes(state.phase) && state.service_ready)
    || (state.phase === "available" && state.taxi_queue?.front && state.service_ready)
    || (state.phase !== "onboard" && state.citizens?.some(citizen => citizen.ready));
}

export function soundEvents(previous, next, action) {
  if (!previous) return [];
  const events = [];
  const knownOffers = new Set((previous.offers ?? []).map(offer => offer.id));
  if ((next.offers ?? []).some(offer => !knownOffers.has(offer.id))) events.push("offer");
  if (action === "accept" && !next.command_error) events.push("accepted");
  if (action === "move" && !passengerStopReady(previous) && passengerStopReady(next)) events.push("parkingBrake");
  if (!previous.boarding && next.boarding) events.push("doorOpen");
  if (previous.boarding && !next.boarding) events.push("doorClose");
  if (next.trips > previous.trips) events.push("fare");
  if ((previous.fuel >= 20 && next.fuel < 20) || (previous.fuel > 0 && next.fuel <= 0)
      || (next.warning && next.warning !== previous.warning)
      || (!previous.no_route && next.no_route)) events.push("warning");
  return events;
}

const FILES = {
  engine: "/assets/audio/engine.wav",
  skid: "/assets/audio/skid.wav",
  parkingBrake: "/assets/audio/parking-brake.wav",
  rain: "/assets/audio/rain.wav",
  rainLight: "/assets/audio/rain-light.wav",
};

function smooth(param, value, now, time = .08) {
  param.setTargetAtTime(value, now, time);
}

function loop(context, buffer, destination) {
  const output = context.createGain(), oscillator = context.createOscillator(), sources = [];
  const when = context.currentTime + .03;
  output.gain.value = 0;
  output.connect(destination);
  oscillator.setPeriodicWave(context.createPeriodicWave(new Float32Array([0, 1]), new Float32Array(2)));
  oscillator.frequency.value = 1 / buffer.duration;
  for (let i = 0; i < 2; i++) {
    const source = context.createBufferSource(), gain = context.createGain(), modulation = context.createGain();
    source.buffer = buffer; source.loop = true; gain.gain.value = .5;
    modulation.gain.value = i === 0 ? -.5 : .5;
    oscillator.connect(modulation).connect(gain.gain);
    source.connect(gain).connect(output);
    source.start(when, i * buffer.duration / 2);
    sources.push(source);
  }
  oscillator.start(when);
  return { output, sources, oscillator, duration: buffer.duration };
}

function noiseBuffer(context, duration = 4) {
  const buffer = context.createBuffer(1, Math.ceil(context.sampleRate * duration), context.sampleRate);
  const samples = buffer.getChannelData(0);
  for (let i = 0; i < samples.length; i++) samples[i] = Math.random() * 2 - 1;
  return buffer;
}

export class GameSound {
  constructor(onError, levels = SOUND_LEVELS) {
    this.onError = onError;
    this.levels = { ...levels };
    this.context = null;
    this.ready = false;
    this.loading = null;
    this.active = false;
    this.pendingEvents = [];
    this.lastUpdate = -Infinity;
  }

  async unlock() {
    if (this.loading) {
      try {
        const ready = await this.loading;
        if (ready && this.context.state !== "running") await this.context.resume();
        return ready;
      } catch (error) {
        this.onError(error);
        return false;
      }
    }
    try {
      this.context ??= new AudioContext();
      const resumed = this.context.resume();
      this.loading = this.initialize(resumed);
      return await this.loading;
    } catch (error) {
      this.loading = null;
      this.onError(error);
      return false;
    }
  }

  async initialize(resumed) {
    try {
      await resumed;
      const context = this.context;
      const entries = await Promise.all(Object.entries(FILES).map(async ([name, url]) => {
        const response = await fetch(url);
        if (!response.ok) throw new Error(`Audio ${url}: HTTP ${response.status}`);
        return [name, await context.decodeAudioData(await response.arrayBuffer())];
      }));
      this.buffers = Object.fromEntries(entries);
      this.master = context.createGain();
      this.master.gain.value = 0;
      this.master.connect(context.destination);
      this.groups = Object.fromEntries(["sfx", "notice", "ambience"].map(name => {
        const gain = context.createGain(); gain.connect(this.master); return [name, gain];
      }));
      const noise = noiseBuffer(context);
      this.loops = {};
      for (const name of ["engine", "skid", "rain", "road", "brake", "night"]) {
        let destination = this.groups[SOUND_GROUPS[name]];
        if (["road", "brake", "night"].includes(name)) {
          const filter = context.createBiquadFilter();
          filter.type = "lowpass";
          filter.frequency.value = name === "brake" ? 650 : name === "road" ? 420 : 350;
          filter.connect(destination); destination = filter;
        }
        this.loops[name] = loop(context, this.buffers[name] ?? noise, destination);
      }
      const lightRain = context.createBufferSource();
      lightRain.buffer = this.buffers.rainLight;
      lightRain.loop = true;
      lightRain.connect(this.loops.rain.output);
      lightRain.start(context.currentTime + .03);
      this.loops.rain.sources.push(lightRain);
      this.ready = true;
      if (this.preferences) this.setPreferences(this.preferences);
      this.setActive(this.active);
      return true;
    } catch (error) {
      this.loading = null;
      this.onError(error);
      return false;
    }
  }

  setPreferences(preferences) {
    this.preferences = preferences;
    if (!this.ready) return;
    const now = this.context.currentTime;
    for (const group of ["sfx", "notice", "ambience"]) {
      smooth(this.groups[group].gain, preferences[`${group}Volume`] / 100, now);
    }
    smooth(this.master.gain, this.active ? preferences.masterVolume / 100 : 0, now);
  }

  setActive(active) {
    const wasActive = this.active;
    this.active = active;
    if (this.ready && active !== wasActive) {
      smooth(this.master.gain, active ? this.preferences.masterVolume / 100 : 0, this.context.currentTime);
      if (active && !wasActive) {
        const now = this.context.currentTime;
        const pending = this.pendingEvents.splice(0);
        for (const event of pending) if (now - event.time < 3) this.play(event.name);
      }
    }
  }

  setLevel(name, value) {
    this.levels[name] = value;
  }

  preview(name, playOneShot = true) {
    if (!this.ready) return;
    this.setActive(true);
    const now = this.context.currentTime;
    if (this.loops[name]) {
      smooth(this.loops[name].output.gain, this.levels[name], now);
      if (name === "engine") {
        const engine = this.loops.engine, rate = 1.3;
        for (const source of engine.sources) smooth(source.playbackRate, rate, now, .5);
        smooth(engine.oscillator.frequency, rate / engine.duration, now, .5);
      }
    } else if (playOneShot) {
      this.play(name);
    }
  }

  stopPreview(name) {
    if (this.ready) smooth(this.loops[name].output.gain, 0, this.context.currentTime);
  }

  update({ active, speed = 0, gas = false, brake = false, skidding = false, rain = true, fuel = 1 }) {
    this.setActive(active);
    if (!this.ready) return;
    const now = this.context.currentTime, motion = Math.min(1, Math.abs(speed) / 22);
    if (now - this.lastUpdate < .05) return;
    this.lastUpdate = now;
    const values = {
      engine: fuel > 0 ? 1 : 0,
      road: motion,
      brake: brake && motion > .05 && !skidding ? motion : 0,
      skid: skidding ? 1 : 0,
      rain: rain ? 1 : 0,
      night: 1,
    };
    for (const [name, amount] of Object.entries(values)) smooth(this.loops[name].output.gain, this.levels[name] * amount, now);
    const engine = this.loops.engine, rate = 1 + .65 * Math.max(gas ? .6 : 0, motion);
    for (const source of engine.sources) smooth(source.playbackRate, rate, now, .5);
    smooth(engine.oscillator.frequency, rate / engine.duration, now, .5);
  }

  play(name) {
    if (!this.ready) return;
    if (!this.active) {
      this.pendingEvents.push({ name, time: this.context.currentTime });
      return;
    }
    const context = this.context, now = context.currentTime;
    if (name === "doorOpen" || name === "doorClose") {
      playDoorSample(context, this.groups.sfx, [this.levels.doorOpen, this.levels.doorClose],
        1, name === "doorOpen" ? 0 : 1);
      return;
    }
    const gain = context.createGain();
    gain.gain.value = this.levels[name];
    gain.connect(this.groups[SOUND_GROUPS[name]]);
    if (this.buffers[name]) {
      const source = context.createBufferSource();
      source.buffer = this.buffers[name];
      source.connect(gain); source.start(now);
      source.onended = () => { source.disconnect(); gain.disconnect(); };
      return;
    }
    const notes = {
      offer: [[740, 0, .16], [990, .2, .22]],
      accepted: [[600, 0, .13], [900, .12, .2]],
      fare: [[880, 0, .18], [1320, .12, .24]],
      warning: [[500, 0, .16], [500, .25, .16]],
      contact: [[110, 0, .2]],
    }[name];
    for (const [index, [frequency, offset, duration]] of notes.entries()) {
      const oscillator = context.createOscillator(), envelope = context.createGain(), start = now + offset;
      oscillator.type = name === "fare" ? "sine" : "triangle";
      oscillator.frequency.setValueAtTime(frequency, start);
      envelope.gain.setValueAtTime(.0001, start);
      envelope.gain.exponentialRampToValueAtTime(.7, start + .02);
      envelope.gain.exponentialRampToValueAtTime(.0001, start + duration);
      oscillator.connect(envelope).connect(gain);
      oscillator.start(start); oscillator.stop(start + duration);
      oscillator.onended = () => {
        oscillator.disconnect(); envelope.disconnect();
        if (index === notes.length - 1) gain.disconnect();
      };
    }
  }
}
