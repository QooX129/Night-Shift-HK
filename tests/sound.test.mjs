import test from "node:test";
import assert from "node:assert/strict";
import { soundEvents } from "../web/sound.mjs";
import { DEFAULT_SETTINGS, normalizeSettings, resetSettingsCategory } from "../web/settings.mjs";

const state = {
  offers: [{ id: "one" }], phase: "pickup", boarding: null,
  fuel: 50, trips: 0, warning: "", no_route: false,
};

test("sound events follow successful transitions rather than repeated snapshots", () => {
  assert.deepEqual(soundEvents(null, state, null), []);
  const boarding = { ...state, phase: "boarding", boarding: {} };
  assert.deepEqual(soundEvents(state, boarding, "service"), ["doorOpen"]);
  assert.deepEqual(soundEvents(boarding, boarding, "move"), []);
  const onboard = { ...boarding, phase: "onboard", boarding: null };
  assert.deepEqual(soundEvents(boarding, onboard, "move"), ["doorClose", "meter"]);
  assert.deepEqual(soundEvents(onboard, onboard, "move"), []);
  const complete = { ...boarding, phase: "complete", boarding: { alighting: true }, trips: 1 };
  assert.deepEqual(soundEvents(onboard, complete, "service"), ["doorOpen", "fare"]);
  assert.deepEqual(soundEvents(complete, { ...complete, boarding: null }, "move"), ["doorClose"]);
  assert.deepEqual(soundEvents(onboard, { ...onboard, boarding: { alighting: true }, phase: "available", fuel: 0 }, "move"),
    ["doorOpen", "warning"]);
  assert.deepEqual(soundEvents({ ...complete, fuel: 0 }, { ...complete, boarding: null, fuel: 0 }, "move"),
    ["doorClose"]);
  assert.deepEqual(soundEvents(state, { ...state, command_error: "pickup_unreachable" }, "accept"), []);
  assert.deepEqual(soundEvents(state, state, "accept"), ["accepted"]);
});

test("meter beeps at trip start and fare increments without replaying snapshots", () => {
  const boarding = { ...state, phase: "boarding", boarding: {}, meter: null };
  const onboard = { ...state, phase: "onboard", active_order: "trip", meter: 29 };
  assert.deepEqual(soundEvents(boarding, onboard, "move"), ["doorClose", "meter"]);
  assert.deepEqual(soundEvents(onboard, onboard, "move"), []);
  const counted = { ...onboard, meter: 31.1 };
  assert.deepEqual(soundEvents(onboard, counted, "move"), ["meter"]);
  assert.deepEqual(soundEvents(counted, counted, "move"), []);
  assert.deepEqual(soundEvents(counted, { ...counted, fare: 50, extra_fare: 10 }, "accept"), ["accepted"]);
  assert.deepEqual(soundEvents(counted, { ...counted, meter: 29 }, "move"), []);
  assert.deepEqual(soundEvents(onboard, { ...counted, active_order: "another" }, "move"), []);
  assert.deepEqual(soundEvents(onboard, { ...counted, phase: "complete", boarding: {} }, "service"), ["doorOpen"]);
  assert.deepEqual(soundEvents({ ...boarding, boarding: { alighting: true } }, onboard, "move"), ["doorClose"]);
});

test("parking brake sounds when stopping at a pickup or destination, not on service", () => {
  for (const phase of ["pickup", "onboard"]) {
    const moving = { ...state, phase, speed: 4, service_ready: false };
    const creeping = { ...moving, speed: .5, service_ready: true };
    const stopped = { ...creeping, speed: 0 };
    assert.deepEqual(soundEvents(moving, creeping, "move"), []);
    assert.deepEqual(soundEvents(moving, stopped, "move"), ["parkingBrake"]);
    assert.deepEqual(soundEvents(creeping, stopped, "move"), ["parkingBrake"]);
    assert.deepEqual(soundEvents({ ...creeping, speed: -.1 }, stopped, "move"), ["parkingBrake"]);
    assert.deepEqual(soundEvents(stopped, stopped, "move"), []);
    assert.deepEqual(soundEvents(stopped, { ...stopped, boarding: {}, phase: "boarding" }, "service"), ["doorOpen"]);
    assert.deepEqual(soundEvents(moving, { ...moving, speed: 0 }, "move"), []);
    assert.deepEqual(soundEvents({ ...stopped, service_ready: false }, stopped, "accept"), ["accepted"]);
  }
  const street = { ...state, phase: "available", speed: 3, service_ready: false, citizens: [{ ready: false }] };
  const streetStop = { ...street, speed: 0, citizens: [{ ready: true }] };
  assert.deepEqual(soundEvents(street, streetStop, "move"), ["parkingBrake"]);
  assert.deepEqual(soundEvents(streetStop, { ...streetStop, phase: "boarding", boarding: {} }, "door"), ["doorOpen"]);
  const queueStop = { ...street, speed: 0, service_ready: true, taxi_queue: { front: true } };
  assert.deepEqual(soundEvents(street, queueStop, "move"), ["parkingBrake"]);
  assert.deepEqual(soundEvents(street, { ...queueStop, service_ready: false, taxi_queue: { front: false } }, "move"), ["parkingBrake"]);
  assert.deepEqual(soundEvents(queueStop, { ...queueStop, taxi_queue: { front: false } }, "move"), []);
  assert.deepEqual(soundEvents(street, { ...streetStop, fuel: 0 }, "move"), ["warning"]);
  assert.deepEqual(soundEvents(streetStop, { ...streetStop, paused: true }, "pause"), []);
});

test("parking brake stays silent when passengers or taxi queues become ready while already stopped", () => {
  const stopped = { ...state, phase: "available", speed: 0, citizens: [] };
  assert.deepEqual(soundEvents(stopped, { ...stopped, citizens: [{ ready: true }] }, "move"), []);
  const pickup = { ...stopped, phase: "pickup", service_ready: false };
  assert.deepEqual(soundEvents(pickup, { ...pickup, service_ready: true }, "move"), []);
  assert.deepEqual(soundEvents(stopped, {
    ...stopped, service_ready: true, taxi_queue: { front: true },
  }, "move"), []);
});

test("new offers and alerts sound once on their transitions", () => {
  const next = { ...state, offers: [...state.offers, { id: "two" }], fuel: 19, warning: "wrongway" };
  assert.deepEqual(soundEvents(state, next, "move"), ["offer", "warning"]);
  assert.deepEqual(soundEvents(next, next, "move"), []);
});

test("sound preferences validate, persist defaults for old settings, and reset independently", () => {
  const result = normalizeSettings({ language: "zh", masterVolume: -5, sfxVolume: 42, noticeVolume: "bad" });
  assert.equal(result.settings.masterVolume, 0);
  assert.equal(result.settings.sfxVolume, 40);
  assert.equal(result.settings.noticeVolume, DEFAULT_SETTINGS.noticeVolume);
  assert.equal(result.settings.ambienceVolume, DEFAULT_SETTINGS.ambienceVolume);
  const reset = resetSettingsCategory(result.settings, "sound");
  assert.equal(reset.masterVolume, DEFAULT_SETTINGS.masterVolume);
  assert.equal(reset.language, "zh");
});
