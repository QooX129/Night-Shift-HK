import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const root = new URL("../", import.meta.url);
const read = path => readFileSync(new URL(path, root), "utf8");
const replaceOnce = (text, before, after) => {
  if (!text.includes(before) || text.indexOf(before) !== text.lastIndexOf(before)) {
    throw new Error(`Expected exactly one occurrence of ${before}`);
  }
  return text.replace(before, () => after);
};

let sound = read("web/sound.mjs");
sound = replaceOnce(sound, 'import { playDoorSample } from "./door-samples.mjs?v=sound-5";\n', "");
const assetPaths = [...sound.matchAll(/"\/assets\/audio\/[^"]+\.(?:wav|mp3)"/g)].map(match => match[0]);
if (!assetPaths.length) throw new Error("No sound assets found");
for (const quotedPath of assetPaths) {
  const path = JSON.parse(quotedPath);
  const data = readFileSync(new URL(`web${path}`, root)).toString("base64");
  const type = path.endsWith(".mp3") ? "mpeg" : "wav";
  sound = replaceOnce(sound, quotedPath, JSON.stringify(`data:audio/${type};base64,${data}`));
}
sound = sound.replace(/^export /gm, "");
const door = read("web/door-samples.mjs").replace(/^export /gm, "");
let tuning = read("web/sound-tuning.mjs");
tuning = replaceOnce(tuning, 'import { GameSound, SOUND_GROUPS, SOUND_LEVELS } from "./sound.mjs?v=sound-16";\n', "");
tuning = replaceOnce(tuning, 'import { playDoorSample } from "./door-samples.mjs?v=sound-5";\n', "");
const script = [door, sound, tuning].join("\n").replaceAll("</script", "<\\/script");
const credits = `<p>Recordings: engine and skid by qubodup,
  <a href="https://creativecommons.org/licenses/by/3.0/">CC BY 3.0</a>
  (<a href="https://opengameart.org/content/car-engine-loop-96khz-4s">engine</a>,
  <a href="https://opengameart.org/content/car-tire-squeal-skid-loop">skid</a>);
  <a href="https://opengameart.org/content/rain-on-window-loop">rain</a> by alxl, CC0;
  <a href="https://opengameart.org/content/car-sound-effects-pack-low-quality">parking brake</a>, CC0.
  Fare collection: user-supplied loot-coin-small.mp3, included unchanged;
  redistribution licence has not been independently verified.
  Music: <a href="https://opengameart.org/content/lofi-hip-hop-loop">Lofi Hip Hop Loop</a>
  and <a href="https://opengameart.org/content/funky-hip-hop-lofi-jam">Funky Hip Hop Lofi Jam</a>
  by omfgdude; <a href="https://opengameart.org/content/jazz-improvisation-looped">Jazz Improvisation Looped</a>
  by Alex McCulloch (Pro Sensory), all CC0; wraparound-crossfaded and loudness-matched;
  the funky track's quiet intro/outro is trimmed.
  Other recordings have been adapted; remaining sounds are synthesized.</p>`;
const html = replaceOnce(read("web/sound-tuning.html"),
  '  <script type="module" src="/sound-tuning.mjs?v=sound-16"></script>',
  `  ${credits}\n  <script>\n${script}\n  </script>`);
const output = new URL("web/sound-tuning-local.html", root);
if (process.argv.includes("--check")) {
  if (readFileSync(output, "utf8") !== html) throw new Error("Local sound tuning page is out of date");
} else {
  writeFileSync(output, html);
  console.log(`Wrote ${fileURLToPath(output)}`);
}
