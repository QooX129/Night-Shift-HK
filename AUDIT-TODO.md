# Project Audit Todo List

## Must Fix

- [ ] **1. Docker build misses runtime modules**
  - Add all runtime Python modules to the Docker image.
  - Relevant: `Dockerfile`, `app.py`
  - Risk: The deployed container may fail at startup with `ModuleNotFoundError`.

- [ ] **2. Garage becomes inaccessible while the phone is open**
  - Close or suspend the dispatch phone before opening garage or pause dialogs.
  - Relevant: `tests/browser/game.spec.mjs`
  - Risk: The phone UI intercepts garage button clicks, blocking refuel/recovery access.

- [ ] **3. Reverse boundary drag is frame-rate inconsistent**
  - Make reverse deceleration at road boundaries symmetric and timestep-independent.
  - Relevant: `tests/physics.test.mjs`, `web/physics.mjs`
  - Risk: Reversing near a wall behaves differently at 30 Hz and 60 Hz.

- [ ] **4. Python test setup is broadly broken**
  - Repair shared RoadMap/Game fixtures used by the Python suite.
  - Relevant: `tests/test_forced_junction.py`, `taxi_bays.py`
  - Risk: 26 Python tests end in setup errors instead of testing behavior.

## Should Fix

- [ ] **5. Map-stream 3D geometry assumes initialized road indexes**
  - Initialize or guard `groundMap.roadIndex` before park, canopy and fading code uses it.
  - Relevant: `web/map3d.mjs`
  - Risk: Streamed-building or elevated-park rendering can throw `TypeError`.

- [ ] **6. Eight 3D streaming/fading unit cases share broken fixtures**
  - Create complete realistic `Map3DView` fixtures for elevation, streaming and fading tests.
  - Relevant: `tests/map-stream.test.mjs`
  - Risk: Elevated parks, roofs and building fading remain unverified.

- [ ] **7. Junction browser journeys miss deterministic junction entry**
  - Use a fixed valid route or setup sequence and make test timing deterministic.
  - Relevant: `tests/browser/game.spec.mjs`
  - Risk: Junction selection regressions may go undetected.

- [ ] **8. Junction test expectation conflicts with the UI default**
  - Align settings migration and reset tests with the documented junction-selector-off default.
  - Relevant: `web/settings.mjs`, `tests/settings.test.mjs`
  - Risk: Old preferences and browser tests can disagree with product behavior.

- [ ] **9. Speed-cap tests remain on the old 150 km/h value**
  - Update stale tests and fixtures to the supported 160 km/h cap.
  - Relevant: `tests/test_game.py`, `roads.py`
  - Risk: Speed validation may regress unnoticed.

- [ ] **10. Citizen population tests contradict the runtime limit**
  - Decide and document one local citizen cap, then align implementation and tests.
  - Relevant: `game.py`, `tests/test_orders.py`
  - Risk: Population tuning differs across tests and runtime behavior.

- [ ] **11. Citizen spawning and limiting need profiling**
  - Cache path lengths and positions where safe; recompute only locally relevant citizens.
  - Relevant: `game.py`
  - Risk: Dense crowds increase server acknowledgement latency.

- [ ] **12. Snapshot/route planning repeats expensive work**
  - Reuse route-cache keys and defer routes that are not needed in a snapshot.
  - Relevant: `game.py`
  - Risk: Route work rises near closures or after long trips.

- [ ] **13. Movement trails receive repeated server-side segment checks**
  - Preserve boundary safety while reducing redundant corridor and collision checks.
  - Relevant: `game.py`
  - Risk: High-speed movement and slow acknowledgements increase CPU cost.

- [ ] **14. Frame loop mixes simulation and UI work**
  - Throttle unchanged HUD updates and cache road previews instead of recomputing every frame.
  - Relevant: `web/app.mjs`
  - Risk: Low-end phones may miss the 30/60 Hz frame budget.

- [ ] **15. Session cleanup is activity-driven**
  - Add scheduled or more frequent cleanup for expired sessions and expose session-count metrics.
  - Relevant: `game.py`
  - Risk: Idle sessions can consume memory longer near the 200-session limit.

- [ ] **16. Network recovery has incomplete action coverage**
  - Test timeout, 409 and 500 recovery for accept, door, refuel and upgrade actions.
  - Relevant: `web/app.mjs`, `tests/browser`
  - Risk: Network failures can duplicate or lose player actions.

## Nice to Have

- [ ] **17. Add cache policy tests for static assets**
  - Cache fingerprinted assets immutably and revalidate HTML.
  - Relevant: `app.py`, `web`
  - Risk: Stale UI or unnecessary downloads.

- [ ] **18. Reduce cold-start loading work**
  - Keep a 2D skeleton immediate and prioritize nearby visual chunks.
  - Relevant: `web/app.mjs`, `web/map-stream.mjs`, `web/map3d.mjs`
  - Risk: Slow devices see a longer first-load or blank state.

- [ ] **19. Expand accessibility focus and status audits**
  - Standardize focus restore and live-status announcements across dialogs and phone tabs.
  - Relevant: `web/index.html`, `web/app.mjs`
  - Risk: Keyboard and screen-reader users lose context during transitions.
