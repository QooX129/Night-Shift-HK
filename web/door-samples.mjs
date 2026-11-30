const DOOR_SAMPLES = [
  { gap: .32, noise: [[.13, .30, 1400], [.21, .46, 700]], tone: [[.16, 170, 85, .20], [.24, 110, 53, .28]] },
  { gap: .27, noise: [[.10, .684, 2600], [.16, .774, 1250]], tone: [[.12, 240, 120, .324], [.18, 165, 75, .432]] },
  { gap: .40, noise: [[.16, .28, 950], [.28, .50, 450]], tone: [[.20, 140, 65, .24], [.30, 90, 42, .34]] },
];

export function playDoorSample(context, destination, levels, variant, part = null) {
  const sample = DOOR_SAMPLES[variant], now = context.currentTime;
  for (let i = 0; i < 2; i++) {
    if (part !== null && i !== part) continue;
    const output = context.createGain();
    output.gain.value = levels[i];
    output.connect(destination);
    let remaining = 2;
    function ended(...nodes) {
      for (const node of nodes) node.disconnect();
      if (--remaining === 0) output.disconnect();
    }
    const start = now + (part === null && i ? sample.gap : 0);
    const [duration, volume, frequency] = sample.noise[i];
    const buffer = context.createBuffer(1, Math.ceil(context.sampleRate * duration), context.sampleRate);
    const samples = buffer.getChannelData(0);
    for (let j = 0; j < samples.length; j++) samples[j] = Math.random() * 2 - 1;
    const source = context.createBufferSource(), filter = context.createBiquadFilter(), gain = context.createGain();
    source.buffer = buffer;
    filter.type = "lowpass"; filter.frequency.value = frequency;
    gain.gain.setValueAtTime(.0001, start);
    gain.gain.exponentialRampToValueAtTime(volume, start + .02);
    gain.gain.exponentialRampToValueAtTime(.0001, start + duration);
    source.connect(filter).connect(gain).connect(output);
    source.start(start); source.stop(start + duration);
    source.onended = () => ended(source, filter, gain);

    const [toneDuration, from, to, toneVolume] = sample.tone[i];
    const oscillator = context.createOscillator(), envelope = context.createGain();
    oscillator.type = "triangle";
    oscillator.frequency.setValueAtTime(from, start);
    oscillator.frequency.exponentialRampToValueAtTime(to, start + toneDuration);
    envelope.gain.setValueAtTime(.0001, start);
    envelope.gain.exponentialRampToValueAtTime(toneVolume, start + .02);
    envelope.gain.exponentialRampToValueAtTime(.0001, start + toneDuration);
    oscillator.connect(envelope).connect(output);
    oscillator.start(start); oscillator.stop(start + toneDuration);
    oscillator.onended = () => ended(oscillator, envelope);
  }
}
