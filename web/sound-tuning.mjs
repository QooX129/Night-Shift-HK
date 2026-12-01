import { GameSound, SOUND_GROUPS, SOUND_LEVELS } from "./sound.mjs?v=sound-16";
import { playDoorSample } from "./door-samples.mjs?v=sound-5";

if (location.protocol === "file:") document.getElementById("back-to-game").hidden = true;

const sound = new GameSound(error => {
  console.error("Sound preview failed", error);
  const message = document.getElementById("error");
  message.textContent = `Sound preview failed: ${error.message}`;
  message.hidden = false;
  document.getElementById("status").textContent = "";
});
sound.setPreferences({ masterVolume: 100, sfxVolume: 100, noticeVolume: 100, ambienceVolume: 100, bgmVolume: 100 });
const rows = document.getElementById("sounds");
const playingLoops = new Set(), buttons = new Map();
let request = 0;
function setLoopButton(name, playing) {
  const button = buttons.get(name);
  button.textContent = playing ? "Stop" : "Play";
  button.setAttribute("aria-label", `${playing ? "Stop" : "Play"} ${name}`);
  button.setAttribute("aria-pressed", String(playing));
}
for (const [name, level] of Object.entries(SOUND_LEVELS)) {
  const row = document.createElement("div");
  row.className = "sound-row";
  const label = document.createElement("label");
  label.htmlFor = `sound-${name}`;
  label.textContent = `${name} (${SOUND_GROUPS[name]})`;
  const slider = document.createElement("input");
  slider.id = label.htmlFor;
  slider.type = "range"; slider.min = "0"; slider.max = "100"; slider.step = "1";
  slider.value = String(Math.round(level * 100));
  const value = document.createElement("output");
  value.htmlFor = slider.id; value.textContent = `${slider.value}%`;
  const button = document.createElement("button");
  button.type = "button"; button.textContent = "Play"; button.setAttribute("aria-label", `Play ${name}`);
  buttons.set(name, button);
  slider.addEventListener("input", () => {
    value.textContent = `${slider.value}%`;
    sound.setLevel(name, Number(slider.value) / 100);
    if (playingLoops.has(name)) sound.preview(name);
  });
  button.addEventListener("click", async () => {
    const current = request;
    document.getElementById("status").textContent = `Loading ${name}…`;
    if (!await sound.unlock()) return;
    if (current !== request) return;
    if (sound.loops[name] && playingLoops.has(name)) {
      sound.stopPreview(name);
      playingLoops.delete(name);
      setLoopButton(name, false);
      document.getElementById("status").textContent = `Stopped ${name}.`;
    } else {
      sound.preview(name);
      if (sound.loops[name]) {
        playingLoops.add(name);
        setLoopButton(name, true);
      }
      document.getElementById("status").textContent = `Playing ${name}.`;
    }
  });
  row.append(label, slider, value, button);
  rows.append(row);
}
document.querySelectorAll("[data-door-sample]").forEach(button => {
  button.addEventListener("click", async () => {
    const current = request;
    document.getElementById("status").textContent = "Loading door sample…";
    if (!await sound.unlock()) return;
    if (current !== request) return;
    sound.preview("doorOpen", false);
    playDoorSample(sound.context, sound.groups.sfx, [sound.levels.doorOpen, sound.levels.doorClose],
      Number(button.dataset.doorSample));
    document.getElementById("status").textContent = `Playing ${button.textContent}.`;
  });
});
document.getElementById("stop").addEventListener("click", () => {
  request++;
  for (const name of playingLoops) {
    sound.stopPreview(name);
    setLoopButton(name, false);
  }
  playingLoops.clear();
  sound.setActive(false);
  document.getElementById("status").textContent = "Stopped.";
});
document.getElementById("export").addEventListener("click", () => {
  const output = document.getElementById("output");
  output.value = JSON.stringify(sound.levels, null, 2);
  output.focus(); output.select();
});
