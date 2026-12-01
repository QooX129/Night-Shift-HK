import { playDoorSample } from "./door-samples.mjs?v=sound-5";

export const SOUND_LEVELS = Object.freeze(
{
  "engine": 0.1,
  "road": 0.4,
  "brake": 0.4,
  "skid": 0.25,
  "contact": 0.77,
  "parkingBrake": 0.7,
  "doorOpen": 0.89,
  "doorClose": 0.94,
  "offer": 0.5,
  "accepted": 0.5,
  "fare": 1,
  "meter": 0.25,
  "warning": 0.51,
  "rain": 1,
  "night": 0.3,
  "bgmLofi": 1,
  "bgmJazz": 1,
  "bgmFunky": 1
});

export const SOUND_GROUPS = Object.freeze({
  engine: "sfx", road: "sfx", brake: "sfx", skid: "sfx", contact: "sfx",
  parkingBrake: "sfx", doorOpen: "sfx", doorClose: "sfx", offer: "notice", accepted: "notice",
  fare: "notice", meter: "notice", warning: "notice", rain: "ambience", night: "ambience",
  bgmLofi: "bgm", bgmJazz: "bgm", bgmFunky: "bgm",
});

const MUSIC = ["bgmLofi", "bgmJazz", "bgmFunky"];

function passengerStopReady(state) {
  if (state.fuel <= 0 || state.boarding) return false;
  return (["pickup", "onboard"].includes(state.phase) && state.service_ready)
    || (["available", "pickup"].includes(state.phase) && state.taxi_queue)
    || (state.phase !== "onboard" && state.citizens?.some(citizen => citizen.ready));
}

export function soundEvents(previous, next, action) {
  if (!previous) return [];
  const events = [];
  const knownOffers = new Set((previous.offers ?? []).map(offer => offer.id));
  if ((next.offers ?? []).some(offer => !knownOffers.has(offer.id))) events.push("offer");
  if (action === "accept" && !next.command_error) events.push("accepted");
  if (action === "move" && Math.abs(previous.speed) > 0 && next.speed === 0
      && passengerStopReady(next)) events.push("parkingBrake");
  if (!previous.boarding && next.boarding) events.push("doorOpen");
  if (previous.boarding && !next.boarding) events.push("doorClose");
  if ((previous.phase === "boarding" && !previous.boarding?.alighting && next.phase === "onboard")
      || (previous.phase === "onboard" && next.phase === "onboard"
        && previous.active_order === next.active_order
        && Number.isFinite(previous.meter) && Number.isFinite(next.meter)
        && next.meter > previous.meter)) events.push("meter");
  if (next.trips > previous.trips) events.push("fare");
  if ((previous.fuel >= 20 && next.fuel < 20) || (previous.fuel > 0 && next.fuel <= 0)
      || (next.warning && next.warning !== previous.warning)
      || (!previous.no_route && next.no_route)) events.push("warning");
  return events;
}

const FILES = {
  fare: "/assets/audio/loot-coin-small.mp3",
  engine: "/assets/audio/engine.wav",
  skid: "/assets/audio/skid.wav",
  parkingBrake: "/assets/audio/parking-brake.wav",
  rain: "/assets/audio/rain.wav",
  rainLight: "/assets/audio/rain-light.wav",
  bgmLofi: "/assets/audio/bgm-lofi.mp3",
  bgmJazz: "/assets/audio/bgm-jazz.mp3",
  bgmFunky: "/assets/audio/bgm-funky.mp3",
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
    this.throttleStartedAt = null;
    this.engineClamp = null;
    this.musicPlaying = false;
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
      this.musicMaster = context.createGain();
      this.musicMaster.gain.value = 0;
      this.musicMaster.connect(context.destination);
      this.groups = Object.fromEntries(["sfx", "notice", "ambience", "bgm"].map(name => {
        const gain = context.createGain();
        gain.connect(name === "bgm" ? this.musicMaster : this.master);
        return [name, gain];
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
      for (const name of MUSIC) {
        const source = context.createBufferSource(), output = context.createGain();
        source.buffer = this.buffers[name];
        source.loop = true;
        output.gain.value = 0;
        source.connect(output).connect(this.groups.bgm);
        source.start();
        this.loops[name] = { output, sources: [source] };
      }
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
    smooth(this.musicMaster.gain, preferences.masterVolume / 100, now);
    smooth(this.groups.bgm.gain, (preferences.bgmVolume ?? 50) / 100, now);
    if (this.musicPlaying) this.updateMusic();
  }

  async startMusic() {
    if (!await this.unlock()) return;
    this.musicPlaying = true;
    this.updateMusic();
  }

  updateMusic() {
    const selected = this.preferences.bgmTrack ?? "bgmLofi";
    for (const name of MUSIC) {
      smooth(this.loops[name].output.gain, name === selected ? this.levels[name] : 0,
        this.context.currentTime, .3);
    }
  }

  setActive(active) {
    const wasActive = this.active;
    this.active = active;
    if (!active) {
      this.throttleStartedAt = null;
      this.engineClamp = null;
    }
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
        const engine = this.loops.engine, rate = 1;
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

  update({ active, speed = 0, maxSpeed = Infinity, gas = false, brake = false, skidding = false, rain = true, fuel = 1 }) {
    this.setActive(active);
    if (!this.ready) return;
    const now = this.context.currentTime, motion = Math.min(1, Math.abs(speed) / 22);
    const throttling = active && gas && fuel > 0;
    this.throttleStartedAt = throttling ? this.throttleStartedAt ?? now : null;
    if (!throttling) this.engineClamp = null;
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
    const engine = this.loops.engine;
    // Allow for the uphill gravity adjustment after the physics speed clamp.
    const atSpeedLimit = throttling && maxSpeed > 0 && speed >= maxSpeed - .2;
    if (atSpeedLimit) {
      this.engineClamp ??= { rate: engine.sources[0].playbackRate.value, since: now };
      for (const source of engine.sources) {
        source.playbackRate.cancelScheduledValues(now);
        source.playbackRate.setValueAtTime(this.engineClamp.rate, now);
      }
      engine.oscillator.frequency.cancelScheduledValues(now);
      engine.oscillator.frequency.setValueAtTime(this.engineClamp.rate / engine.duration, now);
      return;
    }
    if (this.engineClamp) {
      if (throttling) this.throttleStartedAt += now - this.engineClamp.since;
      this.engineClamp = null;
    }
    // Preserve the original rev-up before extending it on a longer throttle hold.
    const extraRevs = throttling ? Math.max(0, now - this.throttleStartedAt - 1.5) * .65 : 0;
    const rate = throttling ? Math.min(3, 1.65 + extraRevs) : 1;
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
    if (name === "meter") {
      const oscillator = context.createOscillator(), envelope = context.createGain();
      oscillator.setPeriodicWave(context.createPeriodicWave(
        new Float32Array(4), new Float32Array([0, 1, .28, .14])));
      oscillator.frequency.value = 1970;
      envelope.gain.setValueAtTime(.0001, now);
      envelope.gain.linearRampToValueAtTime(.7, now + .008);
      envelope.gain.linearRampToValueAtTime(.5, now + .235);
      envelope.gain.linearRampToValueAtTime(.0001, now + .25);
      oscillator.connect(envelope).connect(gain);
      oscillator.start(now); oscillator.stop(now + .25);
      oscillator.onended = () => { oscillator.disconnect(); envelope.disconnect(); gain.disconnect(); };
      return;
    }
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
      warning: [[500, 0, .16], [500, .25, .16]],
      contact: [[110, 0, .2]],
    }[name];
    for (const [index, [frequency, offset, duration]] of notes.entries()) {
      const oscillator = context.createOscillator(), envelope = context.createGain(), start = now + offset;
      oscillator.type = "triangle";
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
