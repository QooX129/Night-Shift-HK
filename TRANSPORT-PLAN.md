# Midnight transport simulation

Design agreed through questions on 2026-12-01. Planning only: no traffic system
has been implemented or benchmarked by this document.

## 1. Agreed experience and release boundary

- Desktop first, targeting smooth 60 FPS on the user's Mac. Exact hardware,
  browser, display resolution and device pixel ratio remain to be recorded.
  Mobile is optional, not a release performance guarantee.
- Midnight setting: generally light traffic, with locally energetic main roads,
  late-night hotspots and occasional congestion. Estimate demand from road class,
  capacity and selected hotspots, not uniform vehicle placement or daytime counts.
- Include differently shaped/coloured cars, rival taxis, double-decker buses,
  green and red minibuses, ambient delivery vans and motorcycles.
- All types collide with the player. Modest arcade pushing/bounce affects the
  player and immediately affected neighbours; ordinary NPC driving avoids contact.
  No damage, fines or repair economy.
- Left-side driving, following gaps, signals at mapped locations with estimated
  timing, yield rules elsewhere, lane changing, overtaking and physical queues.
- Aggressive arcade opposing-lane overtaking is allowed when a predicted gap and
  return space exist. It need not obey every marking; it must not deliberately
  ignore collision checks. Filtering motorcycles can fall and get back up.
- Real transit route paths and stop order where verified data permits, with
  fictional midnight frequencies explicitly labelled as game estimates.
- Rival taxis use stands and compete for unreserved street hails.
- Replace abstract congestion speed penalties with travel-time-based routing and
  congestion indicators. Retain the congestion-area notice.
- Match existing stylized low-poly visuals: distinct silhouettes, simple liveries,
  fake lights, no interiors or dynamic vehicle headlights.
- A somewhat longer initial loading screen is acceptable: preload and prewarm all
  release vehicle appearances before enabling driving.
- Reduce distant visual detail first, then future traffic admission/density.
  Never remove nearby collision or visibly erase a vehicle to recover performance.
- One complete public release: every agreed type and behaviour must be ready
  before activation. Internal incremental implementation/testing is not a partial
  public release.

## 2. Existing systems to extend, not replace

Inspected against the current dirty worktree; preserve unrelated in-progress work.

| Existing code | Reuse / required integration |
|---|---|
| [roads.py](roads.py) | Directed roads, legal exits, turn history, closures, widths and surface poses |
| [web/physics.mjs](web/physics.mjs) | Fixed-step player movement, footprint checks, road confinement and current queue collision entry points |
| [web/app.mjs](web/app.mjs) | Prediction, movement checkpoints, pause, recovery and state application |
| [game.py](game.py) | Authoritative sessions, movement validation, orders, citizens and stand integration |
| [taxi_bays.py](taxi_bays.py) | Bay geometry, queue positions, boarding/departure state |
| [stand_queues.py](stand_queues.py) | Persistent passenger groups, safe pavement lines and boarding animations |
| [web/map3d.mjs](web/map3d.mjs), [web/map.mjs](web/map.mjs) | Vehicle rendering in both driving views |
| [web/spatial-grid.mjs](web/spatial-grid.mjs) | Existing spatial indexing pattern; moving actors need efficient updates |
| [tools/prepare_map.py](tools/prepare_map.py) | Offline map preparation; raw query requests signal/stop nodes, but that does not prove complete usable runtime metadata |
| [tests/browser/performance.spec.mjs](tests/browser/performance.spec.mjs) | Existing frame-time and freeze tests |

Keep the current player footprint and driving surfaces unchanged. The configured
taxi footprint is game-scaled; size new vehicles consistently with it rather than
mixing full real-world bus dimensions into differently scaled gameplay geometry.
Vehicle dimensions and clearance envelopes must be shared between physics and art.

## 3. Simulation ownership and time: first technical gate

Recommended architecture, to prove with a small internal prototype:

1. Keep Python authoritative for traffic, passenger claims, queues and impacts.
   Keep browser prediction for immediate steering and contact response. Do not
   add a second runtime service or a large physics dependency by default.
2. Introduce a session simulation tick. Player and nearby vehicle movement/contact
   advance together at 60 Hz. Behaviour decisions run at a lower, staggered rate.
   Never validate a moving obstacle against a single stale checkpoint pose.
3. Extend the ordered, idempotent command stream with acknowledged tick ranges,
   tick-indexed controls and traffic snapshot identifiers. The server replays each
   interval once, validates it and returns its authoritative tick/state.
   Treat any client pose trail as diagnostic evidence, not authoritative impacts.
4. Snapshots contain stable actor IDs, archetypes, road/lane progress, pose,
   velocity, manoeuvre/boarding state, signal phase anchor and relevant events.
   Send a bounded local interest set, not the entire district's individual actors.
5. Predict from the acknowledged snapshot; on acknowledgement restore confirmed
   state and replay unacknowledged input. Smooth only rendering, never collision
   coordinates. All views use the same predicted actors and simulation time.
6. Admit/promote actors at an acknowledged future tick before they can enter the
   interaction area. Keep enough lookahead for closing speed, braking, snapshot
   delay and camera range. No sudden collider inside the player's path.
7. Freeze simulation, signals, boarding and recovery during pause/hidden-tab pause.
   Bound network prediction/catch-up; report persistent network failure explicitly.
   Collisions are normal gameplay responses, not error dialogs.

Start by retaining the existing approximately 0.3-second checkpoint cadence.
Measure correction frequency and bandwidth before changing it. Both runtimes need
the same bounded motion/contact rules and versioned parameters. Cross-runtime
fixtures must verify equivalent decisions and bounded numerical drift; do not
assume identical floating-point execution.

Stop this prototype gate if moving contact cannot reconcile reliably. Resolve
ownership, time ordering or replay cost before adding more behaviours. Any need
for an architectural change must be documented and reviewed, not hidden behind
teleports, ignored collisions or trusted client collision reports.

## 4. Bounded simulation and rendering

These are initial engineering hypotheses, not agreed capacity guarantees:

| Layer | Initial approach |
|---|---|
| Interaction area | Size from visibility and worst-case closing/braking distance; try roughly 200-300 game metres, then measure |
| Local population | Try a 48-actor active budget, including queues and motorcycles; benchmark 24/48/72 actors |
| Motion/contact | 60 Hz for promoted local actors; use swept collision bounds/substeps where needed |
| Driving decisions | About 10 Hz, staggered; respond to immediate contact hazards every motion tick |
| Distant roads | Approximately 1 Hz aggregated flow/travel-time estimates, not individual rigid bodies |
| Congestion UI/routing | Refresh at a low rate or on material changes, never every render frame |

The safety/visibility envelope determines actor promotion, not an arbitrary circle.
If the actor budget is full, suppress upstream births before they are visible,
reduce demand and hold promotions outside the safety envelope; never demote an
actor that can hit the player. Persistent stand records and transit identities can
exist outside the active budget without live meshes or per-frame updates.

- Use road/lane ordered neighbours for following and a dynamic spatial hash for
  cross-lane candidates. Broad phase uses swept bounds; narrow phase uses oriented
  rectangles/capsules with individual length and width. Avoid all-pairs scans.
- Do not run full player road-footprint matching independently for every NPC each
  frame. NPCs follow prevalidated lane/turn paths; expensive validation is needed
  for manoeuvre generation and impact displacement.
- Cache legal lane transitions and turn curves. Route on spawn, destination
  change, closure or material blockage, not each tick. Bound route work per update.
- Reuse slots, transforms, buffers and materials. Avoid allocation-heavy scene
  traversal, sorting all actors or reconstructing a static index on every frame.
- Batch/instance common vehicle parts by archetype/material with bounded spatial
  batches for culling. Colour variation should not create a material per car.
- Near vehicles retain silhouettes and simple wheels/rider motion; distant ones
  lose minor geometry first. Fake lights and cheap contact shadows are sufficient.
- Preload all appearances, prepare bounded render pools and warm shader variants
  before driving. Yield between loading tasks; report asset failures explicitly.
- Do not introduce workers, binary protocols, custom engines or compressed model
  pipelines unless measurements show they solve the bottleneck.
- Apply adaptive quality with hysteresis: reduce distant detail, then upstream
  admission. Restore slowly. Never trade away contact correctness.

## 5. Road behaviour and collision rules

### Lanes, junctions and overtaking

- Prepare directed lane paths from existing road widths/directions/lane tags,
  clearly distinguishing inferred layouts from mapped facts.
- Check long vehicles' swept turns and usable corridor width. Do not send buses
  down unsuitable narrow connectors or change the road to make them fit.
- Group mapped signal locations into connected junction movements; estimated
  phases must not give conflicting movements permission together. Use a
  clearance interval and prevent entering a junction with no receiving space.
  Unmapped junctions use deterministic conflict reservations/yield rules.
- NPCs obey signals; the player remains manually controlled, without new fines
  or automatic braking. NPC collision avoidance must account for player violations.
- Same-direction lane changes reserve both the gap and swept manoeuvre.
- Opposing-lane passes predict oncoming closing speed, manoeuvre duration and
  return space, and recheck during the pass. On uncertainty, wait or abort safely;
  "aggressive" is not permission to clip through vehicles or off the road.
- Player blockages cause braking, feasible overtaking and upstream rerouting.
  Recovery of a persistently stuck NPC is allowed only outside view and outside
  the collision-relevant envelope. Do not erase congestion beside the player.

### Contacts and motorcycles

- Resolve local contacts with bounded impulses, modest restitution and limited
  depenetration. Keep moved bodies inside valid road/bay corridors.
- Use surface identity/connectivity and vertical envelopes to exclude unrelated
  flyovers/tunnels. Support grade differences on the same road; do not reuse a
  single taxi-sized distance or height threshold for all vehicle pairs.
- Test translational and rotational sweeps, including head-on relative motion
  at the player's existing maximum speed, not just endpoint overlap.
- NPC-to-NPC interactions normally use avoidance. Contact response activates for
  directly affected neighbours, with bounded solver work and residual-overlap
  checks; do not simulate district-wide pile-ups.
- Motorcycles filter only through physically sufficient gaps. An impact above a
  tuned threshold triggers an authored, non-graphic fall/get-up/remount sequence.
  The bike remains solid; the fallen rider is visual only, with no ragdoll engine.
  Resume only into a clear space; preserve the visible crash until safely recovered.

## 6. Taxi and transit lifecycles

### Rival taxis

Cruise -> approach stand -> join queue -> board real stand group -> yield at
exit -> rejoin traffic -> simplified occupied journey -> become available.
Alternatively, cruise -> claim eligible street hail -> board -> occupied journey.

- Preserve one taxi ID and one collider across road/bay ownership transitions.
  Replace current departure disappearance/replacement behaviour only where the
  new lifecycle takes responsibility. Never render or collide with the taxi twice.
- Full stand: continue cruising and retry later; no road queue for a bay slot.
  Reserve clear entry/exit gaps and preserve existing player queue order.
- Reuse current passenger groups and boarding timing. A passenger group can be
  consumed once only, by the player or the front eligible NPC taxi.
- Compete only for unreserved street hails. First eligible taxi stopped nearby
  wins; use authoritative tick ordering and a stable tie break. Show a short
  commitment cue before boarding. Never steal accepted phone bookings, committed
  player passengers or boarding groups.
- Make claims and boarding transactional/idempotent across retries and replay.
  Resolve NPC claims and player door commands on the same timeline; do not make
  network arrival order determine who appeared to stop first.

### Buses and green/red minibuses

- Verify route geometry, direction, stop order, source date and redistribution
  terms offline. Do not fetch live transport services during play.
- Preserve real paths where data permits; any missing/invalid mapping is an
  explicit preparation error/data gap, not an invented path labelled as real.
  Research red-minibus coverage separately rather than assume a uniform dataset.
- Use clearly labelled fictional midnight headways and simplified stop dwell,
  occupancy and boarding; no individually simulated bus passenger population.
- Keep each route occurrence/stop sequence, not merely a list of nearby stops.
  Define valid entry/exit portals at district boundaries; continue the service in
  aggregate outside the district rather than inventing local U-turn termini.
- Stop only at usable roadside positions, yield when merging back and allow
  realistic local queues. If a stop cannot physically fit, flag it for audit.
- Vans are ambient traffic only; no loading/parking system in this release.

## 7. Midnight demand and congestion

- Weight demand by estimated midnight road importance, capacity, service paths
  and selected late-night hotspots. Bound it by lane space, not unlimited spawns.
  Keep major-road activity without making residential streets uniformly busy.
- Measure rolling road travel times from completed local traversals and include
  ongoing waits so a standstill is not falsely reported as free flow.
- Separate traffic delay from scheduled transit dwell and player-caused impact
  recovery. Smooth noisy samples and expire stale observations.
- For distant/unobserved roads, use explicitly estimated aggregate travel times
  with confidence/age, not fabricated measured journeys or zero-time defaults.
- Feed the same travel-time model into route cost and congestion-area notice.
  Use hysteresis to avoid flicker and excessive rerouting.
- Remove the existing congestion multiplier from player propulsion/speed limits
  on both browser and server paths. Keep normal vehicle/slope limits and closures.
  Physical queues slow vehicles through contact/avoidance, not a second penalty.

## 8. Performance proof and acceptance

Record reference hardware before final sign-off: Mac model/chip, RAM, browser,
viewport, device pixel ratio and graphics preset. A 60 FPS target is not a promise
for every resolution or machine.

Provisional desktop gates, to confirm against the recorded baseline:

- Warm sustained driving average >= 58 FPS on a 60 Hz reference run, p95 frame
  interval <= 20 ms, p99 <= 33.4 ms. Report the full distribution, not FPS alone.
- Traffic-added browser simulation cost p95 <= 2 ms per render-frame interval,
  including multi-step catch-up, not just one cheap tick.
- No traffic-introduced main-thread task >= 50 ms during normal driving.
  Separate cold-load/prewarm work from this gate.
- Vehicle assets initially target <= 2 MiB compressed; record cold startup cost
  and peak memory rather than silently accepting an unbounded loading regression.
- Server replay, snapshot size, request latency, correction frequency and actor
  counts must remain bounded. Set numerical backend/network gates from the
  baseline/prototype before implementing the larger behaviour set.
- No monotonic actor, mesh, material or memory growth across repeated district
  loops, view switches, pause/resume and crash/recovery cycles.

Measure traffic-off and traffic-on on identical deterministic scenarios at
24/48/72 actors. Include quiet streets, a hotspot, blocked signal junction,
full stand, bus dwell, opposing pass, motorcycle filtering/fall, rain/building
streaming and high-speed movement. Run sustained real-device checks, not just
short headless samples. Existing 55-FPS desktop tests remain useful regressions,
but do not by themselves prove the new 60-FPS target.

Required correctness cases:

- Mixed-size moving collisions, high relative speed, rotations, sliding,
  chain contacts, deck separation, long-vehicle turns and clearance.
- Prediction/replay under delayed/duplicate responses, low rendering FPS,
  pause, hidden tabs and reconnect/recovery; no double impulses or boarding.
- Conflicting signals, receiving-lane blockage, pass abort, blocked-road recovery.
- Single taxi ownership across stand transitions; full-stand cruising.
- Simultaneous player/NPC hail and group claims; protected phone bookings.
- Real route stop order/boundary continuation; documented route data gaps.
- Congestion under stopped traffic and removal of the old hidden speed penalty.
- 2D/3D collision agreement, visual/collider alignment, loading errors, disposal,
  and English/Traditional Chinese UI/attribution for new notices.

## 9. Implementation sequence: internal only until complete

1. **Baseline and data audit:** record hardware; inspect usable signals, lane
   metadata and transit coverage/licences; define reproducible benchmark routes.
2. **Ownership/timeline prototype:** a few cars, variable-size moving collisions,
   replay, pause and delayed-network tests. Lock bounded correction/cost targets.
3. **Road traffic:** lane/turn paths, signals/yield, following, passing, closures,
   local/aggregate admission and travel-time congestion; remove old speed penalty.
4. **Rival taxis:** integrate current stand/passenger work and street-hail claims.
5. **Transit and appearances:** verified route packages, midnight estimates,
   dwell/merge behaviour, all car shapes, bus/minibus/van variants and prewarming.
6. **Motorcycles:** filtering, collision response, fall/get-up/remount and recovery.
7. **Full-system gate:** mixed load, networking, visual and performance tests.
   Activate the complete feature only when every agreed category passes.

Add focused tests alongside each internal step. Keep the system behind one
internal release gate, not separate publicly enabled partial vehicle categories.
When disabled, current gameplay must continue to work. Rollback must restore the
old compatible movement/congestion path together, not mix protocol versions.
Do not silently remove requested behaviour to pass performance gates.

## 10. Remaining evidence, not settled facts

- Exact reference Mac/browser/resolution and measured headroom.
- Signal grouping quality, overtaking geometry and bus-sized path feasibility.
- Available real route datasets, especially red minibuses, and their licences.
- Proven cross-runtime replay/contact stability and per-session server cost.
- Final caps/radii, signal timings, headways, crash thresholds and visual variants
  after benchmark/playtesting. Values above are provisional, not verified limits.

No whole-city individual rigid-body simulation, full pile-ups, ragdolls, damage
economy, delivery system, multiplayer or mobile FPS guarantee is included.
