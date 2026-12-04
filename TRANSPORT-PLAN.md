# Midnight transport simulation

Design agreed 2026-12-01; initial-release deferrals added 2026-12-03.
Progress updated 2026-12-03.

**Release status: NOT READY.** Traffic is disabled for public sessions. The
fixed-tick, contact and rendering work is an internal prototype. Enable the
initial traffic scope only after its must-have release gates pass. Keep deferred
capabilities unavailable until their own prerequisites pass.

**Initial vehicle scope:** The full originally listed vehicle set, with a
48-actor performance target. The target is not approved for release until the
safety and performance gates pass. Scheduled transit service remains deferred.

## How to track

- `[x]` means the specific task is complete; `[ ]` means it is still open.
- Prototype tasks can be complete while the corresponding release task remains
  open. Progress notes do not count as acceptance.
- Check a release item only after its stated behavior and tests are verified.
- The deferred section is not a launch blocker only while those capabilities
  remain excluded; including one makes its prerequisites a must-have.

## Locked scope

- Desktop target: smooth 60 FPS. Mobile has no release performance guarantee.
- Midnight traffic is generally light, busier on main roads and selected
  hotspots. Base demand on road class, capacity and hotspots, not uniform
  placement or daytime counts.
- Include varied cars, rival taxis, double-decker buses, green/red minibuses,
  ambient delivery vans and motorcycles.
- All vehicles collide with the player. Use modest pushing/bounce for the player
  and directly affected neighbours; ordinary NPCs avoid contact. No damage,
  fines or repair economy.
- Use left-side driving, following gaps, signals where validated, yield rules
  elsewhere, lane changes, overtaking and physical queues. The player remains
  manual, without fines or automatic braking; NPCs account for player violations.
- Opposing-lane passing requires a predicted gap, safe return space and
  continuous collision checks. Motorcycles may filter through sufficient gaps
  and can fall, recover and remount.
- Preserve verified transit paths and stop order. Label fictional midnight
  frequencies and operating estimates as game estimates.
- Rival taxis use stands and compete for unreserved street hails.
- Route using travel-time estimates and show congestion notices. Remove the old
  congestion speed penalty; queues slow vehicles physically.
- Keep the stylized low-poly look: distinct silhouettes, simple liveries and fake
  lights; no interiors or dynamic headlights.
- Preload and prewarm release appearances before driving. A longer initial load
  is acceptable; report asset failures.
- Recover performance by reducing distant detail, then upstream admission.
  Never erase a visible vehicle or remove a nearby collider.

## Reuse and implementation constraints

| Existing code | Role |
|---|---|
| `roads.py` | Directed roads, legal exits, closures, widths and surface poses |
| `web/physics.mjs` | Fixed-step player movement, footprint checks and collision entry points |
| `web/app.mjs` | Prediction, checkpoints, pause, recovery and state application |
| `game.py` | Authoritative sessions, movement validation, orders and stand integration |
| `taxi_bays.py`, `stand_queues.py` | Bay geometry, passenger groups, queueing and boarding |
| `web/map3d.mjs`, `web/map.mjs` | 3D and 2D vehicle rendering |
| `web/spatial-grid.mjs` | Spatial-indexing pattern |
| `tools/prepare_map.py` | Offline map preparation |
| `tests/browser/performance.spec.mjs` | Frame-time and freeze regressions |

- Keep the configured player footprint and driving surfaces unchanged. Share
  vehicle dimensions between collision and art; do not mix game-scaled vehicles
  with unscaled real-world dimensions.
- Python owns traffic, passenger claims, queues and impacts. The browser predicts
  steering and contact response. Add no runtime service or large physics
  dependency without measured need.
- Advance the player and promoted nearby actors together at 60 Hz. Stagger
  behavior decisions at about 10 Hz; check immediate contact hazards every tick.
- Keep the existing roughly 0.3-second movement checkpoint cadence until
  correction and bandwidth measurements justify changing it.
- Use bounded tick-indexed controls and idempotent tick ranges. The server replays
  each accepted range once; client pose trails are diagnostic, not collision
  authority. On acknowledgement, restore confirmed state and replay pending
  input. Smooth rendering only, never collision coordinates.
- Snapshots use stable actor IDs and include archetype, lane/road progress, pose,
  velocity, manoeuvre/boarding state, signal timing and relevant events. Send a
  bounded local interest set, not every district actor. Both views use the same
  actors and simulation time.
- Admit actors at an acknowledged future tick, outside a visibility/braking/
  closing-speed safety envelope. At capacity, suppress upstream births; never
  demote an actor that can reach the player.
- Pause and hidden-tab pause freeze traffic, signals, boarding and recovery.
  Bound prediction/catch-up and surface persistent network failures.
- Use ordered lane neighbours and a spatial hash. Avoid all-pairs scans,
  per-NPC full player-road validation, per-frame rerouting and allocation-heavy
  rendering.
- Preserve one taxi identity/collider across road, bay, queue and boarding.
  Claims and boarding must be transactional and idempotent.

## Progress checklist

### 1. Baseline and simulation ownership

- [x] Build matched Python/browser fixed-tick movement, contact, pause, replay
  and delayed-acknowledgement prototypes with shared fixtures.
- [x] Add bounded tick-indexed controls and idempotent tick-range acknowledgments.
- [x] Advance the live-session timeline only on accepted player ticks; freeze it
  on pause and hidden-tab pause.
- [x] Verify full live-session contact/replay under delay, duplicate responses,
  low rendering FPS, pause, hidden tabs and reconnect/recovery.
- [x] Measure correction frequency and prove bounded numerical drift across
  Python/browser fixtures before expanding traffic behavior.
- [x] Record reference hardware, browser, viewport, device-pixel ratio, graphics
  preset, reproducible routes and a sustained no-traffic baseline.

**Progress:** Internal tests cover duplicate requests, pause, hidden-tab freeze,
impact and bounded snapshots. A test-only session can admit and render estimated-
lane actors. Focused delayed-ack contact tests place the player near an admitted
actor; they do not prove the journey to contact. Live contact/replay is now
verified in both views with delayed acknowledgements, injected low frame rates,
hidden-tab pause, and lost-response retry. Cross-runtime replay is checked for
9,000 ticks against a shared Python fixture with a maximum numeric error of
`1e-8`. The contact runs measured 0 command-endpoint position error and maximum
per-tick contact corrections of 0.01792 m (2D) and 0.01792 m (3D); see the
recorded regression samples below.

The repeatable reference scenarios are depot-idle (fixed depot spawn, no input,
60 seconds per view) and the existing 90-frame W+A free-steering check. The
traffic-contact harness uses a fixed real-road edge and records setup separately;
it still does not validate driving the full distance to contact.

### 2. Road network, signals and traffic

- [ ] Restrict initial traffic to proven road corridors and supported vehicle
  dimensions; exclude unverified signalized movements, layered roads and bays.
- [ ] Verify long-vehicle corridor clearance with validated collider dimensions
  before admitting buses, minibuses or vans.
- [ ] Integrate authoritative public population and movement on supported roads,
  enforce the launch actor cap, and prevent ordinary NPC contact.
- [x] Prepare directed lane/turn paths from mapped data; label inferred layouts
  and report data gaps.
- [x] Implement offline swept corridor-clearance estimates for supplied vehicle
  envelopes without changing road widths.
- [x] Implement signal-location matching with unique, ambiguous and unmatched
  results.
- [x] Implement following gaps, receiving-space checks and closure handling for
  supported prototype lanes.
- [x] Bound prototype contact candidates and resolve only directly affected
  neighbours.
- [x] Cover fast mixed-size contact from a separated start in both runtimes and
  retain the rotated-curve contact regression.
- [x] Verify steering-induced contact from separated starts in both runtimes.
- [x] Verify high-speed, steering-induced rotational and curved-lane contact
  scenarios in both runtimes.

**Progress:** The map has 9,395 directed edge records, not a validated lane/turn
network. Preparation emits 9,847 inferred lane segments and 22,834 connections;
22,602 estimated curves pass corridor checks and 232 remain unresolved.
Directional lane/turn evidence and junction permissions are incomplete. A
2026-12-03 district-wide clearance audit completed for all eight prototype
archetypes using the earlier placeholder dimensions and zero extra clearance. Of 22,834
turn connections, its estimated bus sweep classified 1,971 as fitting, 16,351
as not fitting, 4,280 as unproven and 232 as missing geometry; the corresponding
counts for each minibus are 4,502 / 13,369 / 4,731 / 232, and for vans are
2,724 / 13,654 / 6,224 / 232. These are sampled estimates on inferred geometry,
not validated collider dimensions, lane permissions or safety certification.
The lane-corridor counts use the whole road width, not exclusive lane width.
With taxi-relative model estimates, the same audit classifies bus turns as
3,837 fitting, 13,875 not fitting, 4,890 unproven and 232 missing geometry;
each minibus as 8,994 / 8,923 / 4,685 / 232; and vans as
9,930 / 3,954 / 8,718 / 232. These counts have the same limitations and use
zero extra clearance. Reproduce with
`.venv/bin/python tools/prepare_lane_paths.py --shared-archetypes`.

OSM has no signal nodes. The official signal-device layer has 2,244 points in
district bounds: 199 associate uniquely to 106 road nodes, 31 are ambiguous and
2,014 unmatched. No movement groups or timings are validated.

Private, default-off prototypes admit estimated-lane actors on selected real-road
segments and curved pairs, with future-tick admission and safety checks. The
348 two-edge population candidates were checked with the earlier placeholder
dimensions: the prototype accepted a taxi and a motorcycle for scheduling, but
found no eligible pair for the other six archetypes. Individual estimated straight
segments were found for each archetype. These checks do not validate their
dimensions, road permissions or continuous routes. A previous scan with scaled
dimensions and a circumscribed-disk curve test found examples only for
hatchback, taxi and motorcycle. The Python and browser prototypes now prove
rectangular sweeps by bounding each vehicle tile inside a lane capsule over
subdivided time intervals. In a repeat scan of 348 pairs with an unpaused,
empty session, 207 pairs could be queued for sedan, 236 for hatchback, 72 for
bus, 142 for green minibus and 198 for van. These include nearly straight
curves; queuing is not admission or evidence of safe travel, validated roads
or verified long-vehicle turns. Matched runtime tests admit and replay a scaled
sedan, bus, both minibuses and van along one near-straight real-graph curve;
the live server also admits a sedan on that pair. Unsafe rotation remains
rejected. A 17.19-degree inferred real-road van bend exposed repeated speed
loss from using the maximum derivative of the whole curve at every step:
after 1,000 ticks the van had advanced only 37%. Both runtimes now bound each
step locally. Matched replay tests reach the end in 300 ticks, respect the
5 m/s lane-speed limit, and stop on closure; the authoritative session also
completes the bend after closure and pause. Live 2D and 3D tests also replay
the van through delayed and duplicated acknowledgements, pause and completion.
The authoritative prototype separately admits and completes selected inferred
5.25-degree bus, 13.54-degree minibus and 17.19-degree van bends. This does
not validate surveyed geometry, release dimensions or general long-vehicle
turns. The public gate remains closed.
The internal road-population
scheduler suppresses new births at 48 existing actors
without removing them; the 72-actor simulation cap remains an allocation/test
bound. The private scheduler cycles through all eight selected vehicle
archetypes using their prototype dimensions and placeholder masses. A blocked
archetype is retried across bounded scans, then yields its turn after a
candidate-count worth of failures so it cannot indefinitely block the fleet;
it remains eligible on the next cycle. Changing player position can reorder
candidates, so this is not proof every unique route was checked. Normal
admission checks still apply. This is not a validated fleet mix or collision
calibration. Static
road-pair candidates are now cached per loaded game map; each
attempt still rechecks closures, nearby roads and admission safety. The
scheduler now skips candidates whose current player/vehicle clearance fails
the same distance rule used at admission; the next-tick admission still
rechecks the latest poses. Distant routes are preferred initially, but the
bounded scan can reach nearer routes if they also pass admission clearance. If
no candidate in the scan is clear, the birth is deferred and logged. In a
fixed-session, stationary-player probe with 60 immediate attempts on the real
candidate graph, the old selection admitted 33 and rejected 27 for safety;
the clearance-aware selection admitted 44 and deferred 16. Before the fleet
rotation, extending that probe to 200 attempts still admitted only 44 and
deferred 156. With fleet rotation, the same fixed scenario reached 48 actors
in 77 attempts, including all eight archetypes; a regression test checks the
cap without removing existing actors. A conservative position bound
skips definitely blocked candidates before expensive road geometry checks.
Finished private curved-road actors can now continue onto a compatible next
curved pair at an acknowledged command boundary, keeping the same identity,
position and heading. The shortened curve is checked against road bounds,
other roads, the swept vehicle envelope and the other simulated lanes; closures,
unavailable geometry, pending admissions and unresolved contact defer the
handoff. A leader can now hand off while a follower occupies its previous
pair when both curves share the exact same directed road corridor; the
follower can subsequently hand off and queue behind the leader without
changing either identity. Different-size vehicles may share the same two
proven corridor segments while holding at most one reservation for that pair.
Real-road tests cover van/taxi in both orders, taxi/motorcycle and
bus/green-minibus handoffs. Matched runtime tests verify separation, replay,
exclusive reservations and rejection of mismatched corridors; a real-road
session test also checks closure and both handoffs. Real-graph tests complete the original and continued pairs for all
eight selected archetypes and replay the continued pair; a taxi test also
checks an occupied receiving path, closure and duplicate command. A loopback
test also replays the queued handoff on desktop and phone browsers. Desktop
and phone 2D/3D tests restore and replay the acknowledged taxi handoff after a
lost response.
This only covers compatible curved pairs: unproven junctions and routes with
no compatible successor still stop, and continuous district-wide traffic
remains unimplemented.
The private scheduler now prefers a route whose continuation is proven for
that actor in isolation within the current bounded scan, falling back to the
first otherwise-safe candidate. Admission still checks current clearance and
rechecks it on the next tick; the eventual handoff checks current conditions
again. On the fixed real-graph setup, 48 actors were admitted in 73 attempts
and 16 had a possible isolated continuation, versus 13 before this preference.
This does not guarantee continuation in traffic or cover all road geometries;
in that sample none of the six buses had an isolated continuation.
The earlier 60-attempt comparison, run under concurrent load before fleet
rotation, measured scheduler median/p95/max of 15.04/36.58/53.58 ms before
and 15.46/37.16/76.76 ms after clearance-aware selection; these runs do not
exercise normal timing or sustained driving; neither the probe nor its
measurements establish the release population or performance gate. A 20-sample
district scan measured median/p95 6.33/9.10 ms uncached versus 0.008/0.014 ms
cached (348 identical pairs); this is not an end-to-end traffic benchmark.
Neither cap establishes a safe or performance-certified release population.
Prototypes now follow multiple independently bounded straight-lane
corridors in both runtimes. Disjoint road-bounded straight and curved lanes
can also coexist: both runtimes check conservative path bounds, and a real-road
prototype test admits and moves one actor on each. Intersecting or unbounded mixed
paths and overlaps other than the matching consecutive curves above remain
rejected. Browser replay is checked on desktop and phone; this is not general
intersection handling. On
the same proven curved corridor pair, a reserved vehicle can
move despite a safely separated unreserved vehicle stopped at an endpoint, and
a following vehicle can approach a stopped leader while retaining a
conservative distance margin. Matched Python and browser-runtime tests cover
both cases and snapshot replay on one real-road curve. The reservation still
admits only one moving vehicle per curve; this is not general curved following.
This does not implement lane changes, passing or general junction traffic.
General NPC collision avoidance is not implemented. The fast mixed-size contact
regressions now start with separated vehicles and are matched across Python
and JavaScript; the steering test contrasts a non-contact straight tick with a
contacting turn. The rotated-curve test covers only its prototype scenario.
These tests do not prove general swept contacts, receiving corridors or
physical safety.

### 3. Congestion and routing

- [x] Remove legacy per-way congestion factors from route cost, map overlays and
  the congestion notice.
- [x] Implement the internal travel-time route-cost and congestion-notice
  prototype using measured/estimated times, age/confidence, stopped waits,
  smoothing and hysteresis.
- [x] Verify stale observations and waits expire, and that absent data is not
  represented as a measured zero-time trip.

**Progress:** Route cost now weights excess travel time by age-adjusted
confidence, and congestion hysteresis uses the same effective delay. Measured,
estimated and stopped-wait observations are covered by tests; missing evidence
falls back to free-flow without fabricating a measured sample. The private
straight-lane wait feed now tracks a chain of stopped, separated vehicles behind
a verified player-led wait, including mixed vehicle sizes; rejected commands,
duplicate acknowledgements, pause and closure preserve the wait lifecycle.
Unconnected queues, curved roads and non-traffic stops are not inferred.
Public integration remains disabled because there is no validated route travel-time feed. Sparse
detector speeds are not route travel times, and traffic lifecycle observations
remain unproven.

### 4. Rival taxis

- [ ] Verify rival-taxi lifecycle, simultaneous claims and retries on supported
  launch roads before including rival taxis in public traffic.
- [x] Preserve one taxi identity/collider through road, bay, queue, boarding and
  departure; keep full stands from blocking roads or changing player order.
- [x] Reuse stand passenger groups and boarding timing with single-consumer claims.
- [x] Order street-hail claims by authoritative tick; protect phone bookings,
  accepted/committed player orders and active boarding; make retries idempotent.
- [x] Implement cruising, stand approach/exit, occupied journeys and availability
  recovery.

When multiple rivals target the same hail, claims are resolved by taxi ID at
the authoritative tick; a losing taxi can claim its next eligible hail in
that same tick. Expired hails are not claimed; active boarding retains the
hail until completion, validates passenger proximity, and preserves the taxi's
position and road history. Streamed-out citizens release their claims.
Unreachable hails are retried after a short per-passenger cooldown, allowing
alternative claims in the meantime. These private claim tests do not establish
safe integration with road traffic. Rival taxis now travel on
the left of their directed road, and two-way stands face the direction that
keeps the mapped pavement on the left. Returning rivals yield to the player at
stand entry, and departing taxis wait when the player occupies the exit.
Rival road movement, stand entry, queue advancement and departure also check
sampled taxi footprints against the current player, rival and stand-queue
poses, including poses on different edges. Blocked road handoffs wait without
moving backwards, and blocked departures retain their trip and identity. These
checks now include streamed-in citizens and waiting stand passengers, with
conservative movement bounds through the next pedestrian update and scheduled
stand arrivals. Active citizens and stand passengers also wait for current
prototype taxi poses, and blocked scheduled arrivals are deferred until clear.
Citizens can move along verified clear paths, including bends, curb trips and
walking-network transitions, while a taxi yields. Pedestrians outside a taxi's
physical footprint may move outward from its extra safety margin; actual
overlaps can still cause deadlock. When rival traffic is enabled, pedestrian
cells wait to stream in until all their residents clear current taxi poses;
the entire cell may therefore be delayed. These checks do not prove complete
pedestrian coverage: inactive
citizens and passengers already boarding or alighting are not included.
Prototype road traffic, static obstacles and predicted vehicle movement also
remain unvalidated. Some mapped one-way stands remain on the right; their
crossing manoeuvres and integration with other road traffic are not validated.

### 5. Transit

Deferred for the initial transport release; see the nonessential work section
below.

### 6. Vehicles, rendering and motorcycles

- [x] Build internal 2D/3D renderer, instancing, prewarm and rider-animation
  prototypes.
- [ ] Validate collision dimensions and collider/visual alignment for each
  vehicle archetype selected for the initial release.
- [ ] Verify no-growth behavior across driving, view switches, pause and recovery.
- [ ] Prewarm selected vehicle assets before driving; report load failures and
  dispose resources cleanly.
- [ ] Complete the initial vehicle appearance set.
- [ ] Implement safe motorcycle filtering, impact thresholds and recovery
  clearance from vehicles, static obstacles and pedestrians in both runtimes.

**Progress:** The full vehicle set is selected, but its dimensions remain
estimates. Footprints now use representative model dimensions scaled
separately by length and width to the unchanged player taxi; heights use the
existing traffic taxi height, except the motorcycle height includes its rider.
The model choices, scaling and limitations are documented in
`data/TRANSPORT-RESEARCH.md`. Each prototype archetype's 2D body and 3D body match or fit within
its supplied footprint; this does not validate real dimensions or every
visual detail. Traffic taxis now share the existing player taxi footprint;
the player footprint itself is unchanged. A prototype taxi also matches
actor-supplied override dimensions. Live prototype actors now use a stable
ID-derived palette selection in both views; this gives ambient cars, vans and
motorcycles varied colours without changing their simulation snapshots. Taxi,
bus and minibus liveries retain their fixed colours. Every prototype archetype now has static
front and rear light markers in both views; they use the existing bounded
3D detail batch and do not add dynamic lights. Passenger vehicles also have
front and rear 3D windscreens, with two rows on double-decker buses; vans have
front-only cab glazing and an opaque cargo section in both views. The minibus
roof livery and wheels no longer have coplanar visible surfaces. The 3D windows
and wheels now project slightly beyond the inset 3D body while remaining
within the collider footprint. All upright 3D parts were tested against
default and overridden dimensions at two headings. Fallen and recovering rider
poses extend beyond the bike footprint and still require separate clearance.
The window batch is sized for 72 double-deckers; the larger batch still needs
release performance measurement.
Repeated isolated renderer updates and disposal keep instance buffers and scene
resources bounded. A live prototype regression also reuses the same traffic
renderer, meshes, buffers, geometry and material across four driving,
view-switch, pause and player-recovery cycles. After the road/city builds and
one warm-up recovery, WebGL geometry, texture and program counts remained equal
across the following three cycles on the desktop test. These counts do not
measure memory bytes or establish broader no-growth behavior. When traffic is
enabled, the 3D renderer now GPU-prewarms before
gameplay for both starting views; failures are reported and fall back to 2D.
This initializes 3D during 2D startup and can increase loading time. Failed
GPU prewarm releases the partial renderer. Rider fall/get-up/remount animations
exist in both views. Matched Python and JavaScript tests check that a low-speed
vehicle push cannot advance a fallen bike's recovery even when the caller
supplies clearance; recovery resumes when that vehicle moves away. This covers
one contact scenario, not clearance from static obstacles or pedestrians.
Safe filtering and authoritative world-clearance queries are missing, so
motorcycle recovery stays disabled.

### 7. Release verification

- [ ] Pass core correctness tests for selected launch vehicles and roads:
  player contact, following/stopping, closures, pause/recovery and 2D/3D agreement.
- [ ] Verify long-vehicle turns and motorcycle events for the initial vehicle set.
- [ ] Pass localization/attribution, loading failure, prewarm/disposal and
  repeated-cycle no-growth checks for selected launch assets.
- [ ] Benchmark traffic-off/on at the intended launch actor cap on quiet roads
  and hotspots, including player contact and high-speed movement.
- [ ] Meet the performance and backend/network gates below on the recorded
  reference baseline; report distributions, not FPS alone.
- [ ] Enable public traffic only after the initial-release gates above pass.
  Keep deferred capabilities unavailable until their own later checks pass.

**Progress:** On 2026-12-03, the Python transport simulation (41 tests),
authoritative game (76 tests), browser-runtime transport (35 tests), and live
2D/3D contact replay (2 tests) passed. These are prototype regressions, not the
selected-launch correctness matrix; the live contact fixture starts near the
actor. Public traffic remains disabled and its gate was tested.

The desktop mocked-dispatch suite now returns tick acknowledgements matching
the current movement protocol. Player boarding, delayed acknowledgements,
drop-off and route-view checks pass; 34 of 35 orders tests passed overall.
The remaining meter-divider width assertion failed (`2.19388px` versus
`1px`). These player-focused fixtures do not verify rival-taxi release roads.

Release verification remains blocked by the open Progress 2, 4 and 6 checks,
unvalidated launch vehicle dimensions and roads, and missing representative
traffic-on benchmarks at the 48-actor target and backend/network gates. Localization and attribution
for selected launch assets and the full prewarm/disposal/no-growth lifecycle
also remain unverified. Do not treat the existing traffic-off baseline or
synthetic actor measurements as release performance evidence.
Public traffic also needs an authoritative population path: the existing road
population and movement integration are guarded by internal prototype switches,
so changing the public renderer flag alone would not enable live traffic.

## Provisional performance gates

These are engineering hypotheses, not release guarantees:

| Measure | Initial target |
|---|---|
| Actor scenarios | 48-actor launch target; 24 / 72 additional scenarios; hard prototype cap is 72 traffic actors, plus player |
| Simulation | 60 Hz motion; behavior decisions about 10 Hz |
| Browser cost | Traffic simulation p95 <= 2 ms per render-frame interval, including catch-up |
| Frame time | Warm sustained mean >= 58 FPS; p95 <= 20 ms; p99 <= 33.4 ms on reference 60 Hz desktop |
| Main thread | No traffic-introduced task >= 50 ms during normal driving |
| Assets | Initially <= 2 MiB compressed; record cold startup and peak memory |
| Backend/network | Set replay, snapshot, latency and correction gates from representative baseline runs |

Current prototype budgets: 18 ticks per command, 72 buffered input ticks, 0.5 m
maximum player correction per tick and a 10 KiB transport snapshot. Synthetic
72-actor runs set provisional p95 budgets of 15 ms for transport replay and
25 ms for a full movement command; these are not release thresholds.
In the fixed 48-actor real-road setup above, the compact JSON transport snapshot
was 49,028 bytes uncompressed and 14,983 bytes gzip-compressed. Both exceed
10 KiB; the previous sparse-actor snapshot budget does not hold for this
prototype. This is not a measurement of complete HTTP response size or
sustained network traffic.

**Recorded, non-release measurements:** A short no-traffic harness run on
Mac14,7 / Apple M2 / 16 GB RAM, VS Code Electron 43.8.10, 1397x718 at DPR 1,
recorded 599 intervals: mean 16.67 ms, p95 17.50 ms and p99 17.60 ms. Short
sparse-actor runs at 24/48/72 measured transport replay p95 at 5.0/9.6/14.1 ms
and full movement command p95 at 17.1/18.6/21.8 ms; one 24-actor run had a
90 ms maximum outlier. These runs had no timed contacts or road-following
traffic. They are not sustained release evidence.

A sustained Playwright no-traffic run used Mac14,7 / Apple M2 / 16 GB RAM,
macOS 27.2.1, HeadlessChrome 156.0.8078.4, 1397x718 at DPR 1, and graphics
preset `auto`. At the fixed depot start (`x=-9.566`, `y=389.496`,
edge `150801672:2:11177945781`), with no driver input for 60 seconds per view,
2D recorded 3,599 intervals (mean 16.68 ms, p95 16.70 ms, p99 16.80 ms,
max 33.30 ms); 3D recorded 713 intervals (mean 84.17 ms, p95 100.10 ms,
p99 116.70 ms, max 150 ms). This headless run is a reproducible harness
baseline, not a release performance result or a substitute for the Electron
reference run. Re-run with
`node node_modules/@playwright/test/cli.js test -c tests/playwright-transport-baseline.config.mjs`.

A separate loopback-only run used the same headless setup and fixed depot start,
with 48 real-road prototype actors pre-admitted in 77 scheduling attempts.
The stationary player ran for 60 seconds in each view; both renderers received
48 actors and all eight selected archetypes were present. In 2D, 1,927 frame
intervals averaged 31.14 ms (p95 83.30 ms, p99 83.40 ms); in 3D, 534 intervals
averaged 112.48 ms (p95 183.40 ms, p99 200 ms). Instrumented transport
movement, snapshot and reconstruction work per frame interval had p95
78.50 ms in 2D and 81.80 ms in 3D. The 634 command resource samples had p95
duration 122.40 ms and p50/p95 encoded response sizes 89,026/91,809 bytes;
630 movement responses had p50/p95 transport JSON sizes 42,511/44,416 bytes.
The median movement response had **zero moving traffic actors** (p95 16,
maximum 48), so this is not a sustained moving-traffic workload. This
instrumented run is not an Electron reference measurement and cannot isolate
traffic-introduced long tasks or validate driving, contact, hotspots, lifecycle
or release gates. Re-run with
`node node_modules/@playwright/test/cli.js test -c tests/playwright-transport-full.config.mjs`.

The 2D contact run measured 113 corrected unique ticks out of 228 (`49.6%`),
p95/max command endpoint position error `0 m`, and maximum per-tick correction
`0.01792 m`. The 3D run measured 111/210 corrected unique ticks (`52.9%`), the
same endpoint error and per-tick maximum. Injected render interval medians were
85.4 ms (2D) and 127.6 ms (3D), confirming the low-frame-rate cases. These
contact-rate distributions are scenario-specific; they are not population-wide
correction estimates.

## Release cautions

- Inferred lane geometry, turns, signal associations and vehicle dimensions are
  not physical or district-wide safety certification.
- Transit route-line alignment does not prove game-road access, safe curbside
  dwell or stop access. Keep unproven sections out of live traffic.
- Prototype results are regression evidence only. Re-run focused tests after
  changes and the initial-scope release matrix before enabling traffic. Run the
  deferred feature matrix before enabling each corresponding capability.
- Out of scope: whole-city individual rigid-body simulation, full pile-ups,
  damage economy, delivery system, multiplayer and mobile FPS guarantees.

## Not essential for the initial transport release — do later

These are deferred capabilities, not launch requirements. Do not enable a
deferred feature until its data, implementation and feature-specific release
checks are complete. If the initial release includes a capability below, its
prerequisites become must-have gates for that release.

- [ ] Resolve district-wide directional lane/turn evidence gaps with verified
  data; initially use only supported road segments.
- [ ] Validate signal movement groups, phases and clearance intervals, and add
  junction reservation integration; initially avoid unverified signalized
  movements or use conservative yielding.
- [ ] Implement legal lane changes and safe same/opposing-lane passing, including
  predicted gaps, swept checks, continuous rechecks and safe aborts.
- [ ] Generalize actor admission and connected-road traversal; add distant
  aggregate flow beyond the selected launch roads.
- [ ] Prove deck separation and road/bay containment before using layered roads
  or taxi bays for traffic.
- [ ] Enable public congestion routing after a validated traffic observation
  source is available.
- [ ] Build hashed offline bus/GMB route packages with ordered stops, direction,
  boundary portals, source dates and explicit errors for missing/invalid data.
- [ ] Verify transit route access, safe stopping positions, dwell and merge yields
  before allowing any route section into live traffic.
- [ ] Add clearly labelled estimated midnight headways and occupancy; keep red
  minibuses ambient-only until suitable route data is verified.
- [ ] Add broader instancing/culling work beyond the initial vehicle set.
- [ ] Expand release tests to optional signals, queues, passing, transit order
  and congestion.
- [ ] Expand population benchmarks to 24/72 actors and optional scenarios
  such as blocked signals, full stands, bus dwell, passing and motorcycle events.

**Transit progress:** 357 of 698 scoped bus/GMB route keys validate (284 bus,
73 GMB); 341 remain incomplete. Route/stop matching does not prove bus access
or safe stopping. No route section is eligible for live use. Never invent routes
or fetch live transport services during play.
