import { test, expect } from "@playwright/test";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

test("sound settings persist, reset independently, and mute in-game audio", async ({ page }) => {
  await page.addInitScript(() => {
    if (!localStorage.getItem("night-shift-hk.settings.v1")) {
      localStorage.setItem("night-shift-hk.settings.v1", JSON.stringify({ defaultView: "2d", reducedMotion: true }));
    }
  });
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled();
  await page.locator("#welcome-settings").click();
  await page.locator('[data-category="sound"]').click();
  const master = page.locator('[data-setting="masterVolume"]');
  await master.fill("0");
  await expect(page.locator('output[for="setting-master-volume"]')).toHaveText("0%");
  await page.locator("#settings-close").click();
  await page.reload();
  await page.locator("#welcome-settings").click();
  await page.locator('[data-category="sound"]').click();
  await expect(master).toHaveValue("0");
  await page.locator("#settings-close").click();
  await page.evaluate(async () => {
    const { GameSound } = await import("/sound.mjs?v=sound-7");
    const update = GameSound.prototype.update;
    GameSound.prototype.update = function (...args) {
      window.testSound = this;
      return update.apply(this, args);
    };
  });
  await page.locator("#start").click();
  await expect.poll(() => page.evaluate(() => window.testSound?.ready)).toBe(true);
  await expect.poll(() => page.evaluate(() => window.testSound.master.gain.value)).toBe(0);
  await page.locator("#pause").click();
  await page.locator("#pause-settings").click();
  await page.locator('[data-category="sound"]').click();
  await page.locator("#settings-reset").click();
  await expect(master).toHaveValue("70");
  await page.locator('[data-setting="sfxVolume"]').fill("0");
  await page.locator("#settings-close").click();
  await page.locator("#resume").click();
  await expect.poll(() => page.evaluate(() => window.testSound.groups.sfx.gain.value)).toBeLessThan(.02);
  await expect.poll(() => page.evaluate(() => window.testSound.groups.notice.gain.value)).toBeGreaterThan(.6);
  await expect.poll(() => page.evaluate(() => window.testSound.master.gain.value)).toBeGreaterThan(.6);
  await expect(page.locator("#sound-notice")).toBeHidden();
});

test("tuning page previews and exports per-sound defaults", async ({ page }) => {
  await page.goto("/sound-tuning.html");
  await page.locator("#sound-engine").fill("25");
  await page.getByRole("button", { name: "Play engine" }).click();
  await expect(page.locator("#status")).toHaveText("Playing engine.");
  await expect(page.locator("#error")).toBeHidden();
  await page.locator("#export").click();
  const values = JSON.parse(await page.locator("#output").inputValue());
  expect(values.engine).toBe(.25);
  expect(values.rain).toBeGreaterThan(0);
  await page.getByRole("button", { name: "Stop engine", exact: true }).click();
  for (const name of Object.keys(values)) {
    await page.getByRole("button", { name: `Play ${name}`, exact: true }).click();
    await expect(page.locator("#status")).toHaveText(`Playing ${name}.`);
  }
  await expect(page.locator("#error")).toBeHidden();
  await page.locator("#stop").click();
});

test("local tuning page works without server access", async ({ page }) => {
  const remoteRequests = [];
  await page.route(/^https?:/, route => {
    remoteRequests.push(route.request().url());
    return route.abort();
  });
  await page.goto(pathToFileURL(resolve("web/sound-tuning-local.html")).href);
  await expect(page.locator("#back-to-game")).toBeHidden();
  await page.locator("#sound-doorOpen").fill("85");
  await page.locator("#sound-doorClose").fill("75");
  await page.locator("#export").click();
  const values = JSON.parse(await page.locator("#output").inputValue());
  expect(values.doorOpen).toBe(.85);
  expect(values.doorClose).toBe(.75);
  for (const name of Object.keys(values)) {
    await page.getByRole("button", { name: `Play ${name}`, exact: true }).click();
    await expect(page.locator("#status")).toHaveText(`Playing ${name}.`);
  }
  for (const name of ["Door A — solid", "Door B — sharp", "Door C — heavy"]) {
    await page.getByRole("button", { name, exact: true }).click();
    await expect(page.locator("#status")).toHaveText(`Playing ${name}.`);
  }
  await expect(page.locator("#error")).toBeHidden();
  await page.locator("#stop").click();
  expect(remoteRequests).toEqual([]);
});

for (const local of [false, true]) {
  test(`tuning page mixes and independently stops sounds (${local ? "local" : "served"})`, async ({ page }) => {
    await page.goto(local ? pathToFileURL(resolve("web/sound-tuning-local.html")).href : "/sound-tuning.html");
    await page.evaluate(async isLocal => {
      if (isLocal) {
        window.testSound = sound;
      } else {
        const { GameSound } = await import("/sound.mjs?v=sound-7");
        const unlock = GameSound.prototype.unlock;
        GameSound.prototype.unlock = function (...args) {
          window.testSound = this;
          return unlock.apply(this, args);
        };
      }
    }, local);
    await page.getByRole("button", { name: "Play engine", exact: true }).click();
    await page.getByRole("button", { name: "Play rain", exact: true }).click();
    await expect.poll(() => page.evaluate(() => window.testSound.loops.engine.output.gain.value)).toBeGreaterThan(.15);
    await expect.poll(() => page.evaluate(() => window.testSound.loops.rain.output.gain.value)).toBeGreaterThan(.4);
    await page.getByRole("button", { name: "Play doorOpen", exact: true }).click();
    await page.getByRole("button", { name: "Door B — sharp" }).click();
    await page.locator("#sound-rain").fill("20");
    await expect.poll(() => page.evaluate(() => window.testSound.loops.rain.output.gain.value)).toBeLessThan(.25);
    await expect.poll(() => page.evaluate(() => window.testSound.loops.engine.output.gain.value)).toBeGreaterThan(.15);
    await page.getByRole("button", { name: "Stop rain", exact: true }).click();
    await expect.poll(() => page.evaluate(() => window.testSound.loops.rain.output.gain.value)).toBeLessThan(.01);
    await expect.poll(() => page.evaluate(() => window.testSound.loops.engine.output.gain.value)).toBeGreaterThan(.15);
    await page.locator("#stop").click();
    await expect(page.getByRole("button", { name: "Play engine", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Play engine", exact: true }).click();
    await expect.poll(() => page.evaluate(() => window.testSound.loops.engine.output.gain.value)).toBeGreaterThan(.15);
    await expect.poll(() => page.evaluate(() => window.testSound.loops.rain.output.gain.value)).toBeLessThan(.01);
    await expect(page.locator("#error")).toBeHidden();
  });
}

test("door alternatives are distinct and do not clip", async ({ page }) => {
  await page.goto("/sound-tuning.html");
  const result = await page.evaluate(async () => {
    const { playDoorSample } = await import("/door-samples.mjs?v=sound-5");
    const renders = [];
    for (let variant = 0; variant < 3; variant++) {
      const context = new OfflineAudioContext(1, 44100, 44100);
      playDoorSample(context, context.destination, [1, 1], variant);
      const samples = (await context.startRendering()).getChannelData(0);
      let energy = 0, peak = 0;
      for (const sample of samples) {
        energy += sample ** 2;
        peak = Math.max(peak, Math.abs(sample));
      }
      renders.push({ rms: Math.sqrt(energy / samples.length), peak });
    }
    return renders;
  });
  for (const sample of result) {
    expect(sample.rms).toBeGreaterThan(.01);
    expect(sample.peak).toBeLessThan(1);
  }
  expect(new Set(result.map(sample => sample.rms.toFixed(3))).size).toBe(3);
});

test("selected door sounds are louder and still respect volume controls", async ({ page }) => {
  await page.goto("/sound-tuning.html");
  const results = await page.evaluate(async () => {
    const { GameSound } = await import("/sound.mjs?v=sound-7");
    const originalRandom = Math.random;
    async function render(name, level, seedValue) {
      let seed = seedValue;
      Math.random = () => ((seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296);
      const context = new OfflineAudioContext(1, 22050, 44100);
      const sound = new GameSound(error => { throw error; });
      sound.context = context; sound.ready = true; sound.active = true; sound.buffers = {};
      sound.groups = { sfx: context.destination };
      sound.setLevel(name, level);
      sound.play(name);
      const samples = (await context.startRendering()).getChannelData(0);
      let energy = 0, peak = 0;
      for (const sample of samples) {
        energy += sample ** 2;
        peak = Math.max(peak, Math.abs(sample));
      }
      return { rms: Math.sqrt(energy / samples.length), peak };
    }
    try {
      const output = [];
      for (const name of ["doorOpen", "doorClose"]) {
        for (let seed = 1; seed <= 10; seed++) {
          output.push({ name, full: await render(name, 1, seed), half: await render(name, .5, seed) });
        }
      }
      return output;
    } finally {
      Math.random = originalRandom;
    }
  });
  for (const { name, full, half } of results) {
    expect(full.rms, name).toBeGreaterThan(name === "doorOpen" ? .024 : .035);
    expect(full.peak, name).toBeLessThan(1);
    expect(half.rms / full.rms, name).toBeCloseTo(.5, 5);
  }
});

test("audio load failure is reported without stopping the game", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("night-shift-hk.settings.v1",
    JSON.stringify({ defaultView: "2d", reducedMotion: true })));
  await page.route("**/assets/audio/engine.wav", route => route.abort());
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled();
  await page.locator("#start").click();
  await expect(page.locator("#sound-notice")).toContainText("Sound could not be loaded");
  await expect(page.locator("#error-dialog")).toBeHidden();
  await expect(page.locator("#welcome")).toBeHidden();
});

test("door opening and closing each play the selected B sample independently", async ({ page }) => {
  await page.goto("/sound-tuning.html");
  const results = await page.evaluate(async () => {
    const { GameSound } = await import("/sound.mjs?v=sound-7");
    const { playDoorSample } = await import("/door-samples.mjs?v=sound-5");
    const createContext = () => new OfflineAudioContext(1, 44100, 44100);
    const originalRandom = Math.random;
    let seed;
    const resetRandom = () => {
      seed = 42;
      Math.random = () => ((seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296);
    };
    try {
      const results = [];
      for (const [part, name] of [[0, "doorOpen"], [1, "doorClose"]]) {
        const actual = createContext(), reference = createContext();
        const sound = new GameSound(error => { throw error; });
        sound.context = actual; sound.ready = true; sound.active = true; sound.buffers = {};
        sound.groups = { sfx: actual.destination };
        sound.levels.doorOpen = .5; sound.levels.doorClose = .8;
        resetRandom();
        sound.play(name);
        resetRandom();
        playDoorSample(reference, reference.destination, [.5, .8], 1, part);
        const [actualAudio, referenceAudio] = await Promise.all([actual.startRendering(), reference.startRendering()]);
        const a = actualAudio.getChannelData(0), b = referenceAudio.getChannelData(0);
        let difference = 0, peak = 0, latePeak = 0;
        for (let i = 0; i < a.length; i++) {
          difference = Math.max(difference, Math.abs(a[i] - b[i]));
          peak = Math.max(peak, Math.abs(a[i]));
          if (i >= 44100 * .3) latePeak = Math.max(latePeak, Math.abs(a[i]));
        }
        results.push({ difference, peak, latePeak });
      }
      return results;
    } finally {
      Math.random = originalRandom;
    }
  });
  for (const result of results) {
    expect(result.difference).toBeLessThan(.000001);
    expect(result.peak).toBeGreaterThan(.01);
    expect(result.latePeak).toBeLessThan(.000001);
  }
});

test("rain preview layers both samples and rain-off silences both", async ({ page }) => {
  await page.goto("/sound-tuning.html");
  const result = await page.evaluate(async () => {
    const { GameSound } = await import("/sound.mjs?v=sound-7");
    async function render({ muteLight = false, rainOff = false } = {}) {
      const context = new OfflineAudioContext(2, 44100 * 2, 44100);
      const sound = new GameSound(error => { throw error; });
      sound.context = context;
      sound.setPreferences({ masterVolume: 100, sfxVolume: 100, noticeVolume: 100, ambienceVolume: 100 });
      await sound.initialize(Promise.resolve());
      if (muteLight) {
        for (let channel = 0; channel < sound.buffers.rainLight.numberOfChannels; channel++) {
          sound.buffers.rainLight.getChannelData(channel).fill(0);
        }
      }
      sound.preview("rain");
      if (rainOff) {
        for (const name of ["engine", "road", "brake", "skid", "night"]) sound.setLevel(name, 0);
        sound.update({ active: true, rain: false });
      }
      return (await context.startRendering()).getChannelData(0);
    }
    const [mixed, inCarOnly, silent] = await Promise.all([
      render(), render({ muteLight: true }), render({ rainOff: true }),
    ]);
    let lightEnergy = 0, inCarEnergy = 0, silentEnergy = 0;
    for (let i = 44100; i < mixed.length; i++) {
      lightEnergy += (mixed[i] - inCarOnly[i]) ** 2;
      inCarEnergy += inCarOnly[i] ** 2;
      silentEnergy += silent[i] ** 2;
    }
    return {
      light: Math.sqrt(lightEnergy / 44100),
      inCar: Math.sqrt(inCarEnergy / 44100),
      silent: Math.sqrt(silentEnergy / 44100),
    };
  });
  expect(result.light).toBeGreaterThan(.001);
  expect(result.inCar).toBeGreaterThan(.001);
  expect(result.silent).toBeLessThan(.00001);
});

test("engine and rain loops remain audible through transitions and loop boundaries", async ({ page }) => {
  await page.goto("/sound-tuning.html");
  const results = await page.evaluate(async () => {
    const { GameSound } = await import("/sound.mjs?v=sound-7");
    const output = [];
    for (const name of ["engine", "rain"]) {
      const context = new OfflineAudioContext(2, 44100 * 12, 44100);
      const sound = new GameSound(error => { throw error; });
      sound.context = context;
      sound.setPreferences({ masterVolume: 100, sfxVolume: 100, noticeVolume: 100, ambienceVolume: 100 });
      await sound.initialize(Promise.resolve());
      sound.preview(name);
      if (name === "engine") {
        const loop = sound.loops.engine;
        for (const source of loop.sources) {
          source.playbackRate.setTargetAtTime(1.65, 3, .5);
          source.playbackRate.setTargetAtTime(1, 7, .5);
        }
        loop.oscillator.frequency.setTargetAtTime(1.65 / loop.duration, 3, .5);
        loop.oscillator.frequency.setTargetAtTime(1 / loop.duration, 7, .5);
      }
      const samples = (await context.startRendering()).getChannelData(0);
      let minimum = Infinity;
      for (let start = 44100; start + 4410 <= samples.length; start += 4410) {
        let energy = 0;
        for (let i = start; i < start + 4410; i++) energy += samples[i] ** 2;
        minimum = Math.min(minimum, Math.sqrt(energy / 4410));
      }
      output.push({ name, minimum });
    }
    return output;
  });
  for (const result of results) expect(result.minimum, result.name).toBeGreaterThan(.005);
});
