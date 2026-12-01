import { spawnSync } from "node:child_process";
import { mkdirSync } from "node:fs";
import { resolve } from "node:path";

const [ffmpeg, sourceDirectory] = process.argv.slice(2);
if (!ffmpeg || !sourceDirectory) throw new Error("Usage: node tools/prepare-bgm.mjs <ffmpeg> <source-directory>");
const outputDirectory = resolve("web/assets/audio");
mkdirSync(outputDirectory, { recursive: true });

function run(args) {
  const result = spawnSync(ffmpeg, ["-hide_banner", "-nostdin", "-y", ...args], { encoding: "utf8" });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(result.stderr);
  return result.stderr;
}

const loudness = [];
for (const [source, name] of [["a1.ogg", "bgm-lofi"], ["b2.mp3", "bgm-jazz"], ["a4.ogg", "bgm-funky"]]) {
  const input = resolve(sourceDirectory, source);
  // Move the beginning into a wraparound crossfade, not a fade to silence.
  const trim = name === "bgm-funky" ? "atrim=start=4:end=187.5," : "";
  const filter = `[0:a]${trim}aresample=32000,asetpts=N/SR/TB,asplit=2[body][head];`
    + "[body]atrim=start_sample=64000,asetpts=PTS-STARTPTS[bodytrim];"
    + "[head]atrim=end_sample=64000,asetpts=PTS-STARTPTS[headtrim];"
    + "[bodytrim][headtrim]acrossfade=ns=64000:c1=tri:c2=tri";
  const measure = run(["-i", input, "-filter_complex", `${filter},loudnorm=print_format=json`, "-f", "null", "-"]);
  const stats = JSON.parse(measure.match(/\{\s*"input_i"[\s\S]*?\}/)[0]);
  const gain = -22 - Number(stats.input_i);
  if (Number(stats.input_tp) + gain > -2) throw new Error(`${name}: normalization would exceed -2 dBTP`);
  const output = resolve(outputDirectory, `${name}.mp3`);
  run(["-i", input, "-filter_complex", `${filter},volume=${gain}dB`,
    "-ar", "32000", "-ac", "2", "-c:a", "libmp3lame", "-b:a", "128k", "-map_metadata", "-1", output]);
  const measured = run(["-i", output, "-af", "loudnorm=print_format=json", "-f", "null", "-"]);
  const final = JSON.parse(measured.match(/\{\s*"input_i"[\s\S]*?\}/)[0]);
  if (Math.abs(Number(final.input_i) + 22) > .5 || Number(final.input_tp) > -1) {
    throw new Error(`${name}: encoded loudness/peak check failed: ${JSON.stringify(final)}`);
  }
  console.log(`${name}: ${final.input_i} LUFS, ${final.input_tp} dBTP`);
  loudness.push(Number(final.input_i));
}
if (Math.max(...loudness) - Math.min(...loudness) > .1) throw new Error("Music loudness differs by more than 0.1 LUFS");
