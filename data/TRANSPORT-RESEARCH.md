# Transport source research

Primary-source audit retrieved on 2026-12-03 for the Mong Kok / Yau Ma Tei
playable bounds. This supplements [TRANSPORT-SOURCES.md](./TRANSPORT-SOURCES.md)
and distinguishes what source data proves from what still needs validation.

## Road network, turns, and vehicle restrictions

The Transport Department's [Road Network (2nd Generation) FeatureServer](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer)
exposes:

- Layer 10, [CENTERLINE](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer/10?f=pjson),
  a polyline network with route IDs, travel direction, elevation, and source
  date fields. It is road-centre geometry, not lane-centre paths.
- Layer 11, [TURN](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer/11?f=pjson),
  polyline records with edge-sequence fields and `NO_TURN`. These describe
  restricted movements; they do not establish driven turn curves, receiving-lane
  clearance, or swept envelopes for vehicles.
- Layer 0, [VEHICLE_RESTRICTION](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer/0?f=pjson),
  point records with maximum length, width, height, weight, and axle-weight
  attributes. Sign locations and limits do not prove that a particular turn or
  road corridor clears a vehicle's swept envelope.

These are useful independent road-control and restriction sources, but they do
not fill the project's lane-centre, turn-geometry, or long-vehicle-clearance
gaps. Preserve official route IDs and provenance when investigating whether
they can be matched to the local OSM road graph; do not assume the identifiers
are interchangeable.

## GTFS schedules versus route geometry

The TD's [GTFS headway dataset](https://data.gov.hk/en-data/dataset/hk-td-tis_11-pt-headway-en/resource/fdf96be4-830a-4b8d-95f7-d6bd7fe37b2d)
links to the [official ZIP](https://static.data.gov.hk/td/pt-headway-en/gtfs.zip).
Its resource page reported a 2026-11-19 update and a biweekly update frequency.
The downloaded archive contains routes, trips, stops, stop times, frequencies,
and calendar data, but no `shapes.txt`; it supplies schedule and stop-sequence
evidence, not route geometry.

All 16 GTFS trips under route ID `1002` share the same 48-stop pattern. That
pattern matches the DATA.GOV.HK bus-stop feed's route `1002`, direction 1,
stop-for-stop and sequence-for-sequence, from stop `1074` back to `1074`.
This does not resolve the corresponding CSDI line: its
47-part MultiLineString forms a closed cycle and has eight pairwise
inter-part intersections or overlaps away from shared endpoints. The strict
route builder correctly rejects it; stop order cannot prove the path through
those intersections.

GTFS identifiers must not be joined to CSDI route identifiers by route name or
numeric resemblance alone. For example, the GTFS feed has distinct route IDs
`1006` and `8631` for the shared `102P` short name, while the CSDI bus-line
feed keys the two directions as `ROUTE_ID=1006` with `ROUTE_SEQ` 1 and 2.
Validate each cross-feed mapping with direction and endpoint/stop evidence.

## Traffic-detector measurements

The TD [Traffic Data of Strategic / Major Roads dataset](https://data.gov.hk/en-data/dataset/hk-td-sm_4-traffic-data-strategic-major-roads)
describes raw detector speed, volume, and occupancy updated every minute and
processed road-segment speeds updated every two minutes. Its [raw XML resource](https://resource.data.one.gov.hk/td/traffic-detectors/rawSpeedVol-all.xml)
is documented as last updated in 2021 on the resource page, but a retrieval on
2026-12-03 returned HTTP 200 with a payload dated 2026-12-03. The payload
contained two 30-second periods (02:03:00–02:03:30 and 02:03:30–02:04:00),
787 distinct detector IDs, and lane speed/volume/occupancy records.
Earlier research attempts received HTTP 403 from XML endpoints; access should
not be assumed stable, and the game must not fetch this feed during play.

The [official detector-location layer](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1671693191724_92214/FeatureServer/0?f=pjson)
returned 807 point features. Seventeen detector locations fall inside the exact
local map bounds; all 17 IDs occurred in both periods of the retrieved sample.
Sixteen had at least one lane marked online in each period. The [data
dictionary](https://static.data.gov.hk/td/traffic-data-strategic-major-roads/dataspec/dataspec-traffic-data-strategic-major-roads.pdf)
defines lane speed in km/h and says the `valid` flag indicates whether a
detector is online, not whether a sample is representative of a whole trip.

This is point- and lane-level speed evidence on strategic/major roads, not
completed-route travel time. The snapshot is too short to establish stable
midnight priors; detector-to-game-edge mapping, historical coverage, and
confidence/age handling remain unvalidated. Do not use it as if it measured
every local road or the travel time of a full route.

## Model dimensions are examples, not fleet archetypes

Manufacturer specifications provide model-specific examples:

| Model and source | Published overall dimensions (L × W × H) |
| --- | --- |
| [Toyota Camry HEV, Hong Kong](https://www.toyota.com.hk/en/our-vehicles/camry/?modelName=Camry) | 4,920 × 1,840 × 1,455 mm |
| [Toyota Comfort Hybrid Taxi, Hong Kong](https://www.toyota.com.hk/en/our-vehicles/taxi/) | 4,400 × 1,695 × 1,880 mm |
| [Honda Jazz Hybrid, UK](https://www.honda.co.uk/cars/new/jazz-hybrid/specifications.html) | 4,089 × 1,694 × 1,526 mm |
| [Toyota Coaster, Hong Kong](https://www.toyota.com.hk/en/our-vehicles/coaster) | 6,990 × 2,080 × 2,635 mm (one listed variant) |
| [Toyota Hiace, Hong Kong](https://www.toyota.com.hk/en/our-vehicles/hiace/) | 5,265 × 1,950 × 1,990 mm |
| [Alexander Dennis Enviro500, Hong Kong](https://www.alexander-dennis.com/site-content/uploads/2023/06/Enviro500-Hong-Kong-2023-07.pdf) | 11.3, 12.0, or 12.8 m × 2.55 m × 4.4 m |
| [Honda PCX125, UK](https://www.honda.co.uk/motorcycles/range/scooter/pcx-125/specifications.html) | 1,935 × 740 × 1,125 mm |

These specifications describe selected variants and markets, not the
distribution of vehicles actually operated in Hong Kong. The prototype uses
Camry for sedan, Jazz for hatchback, Comfort for taxi, the 11.3 m Enviro500
for bus, Coaster for both minibuses, Hiace for van and PCX125 for motorcycle.
Length and width are scaled separately to the fixed 2.61 × 1.35 game taxi,
using 2.61/4.400 and 1.35/1.695 respectively. Heights use 1.5/1.880 to
preserve the existing traffic taxi height. Motorcycle height remains 1.8
game units because it also describes the rider, not just the scooter.

These are anisotropically scaled design estimates, not measured game-world
collision envelopes. They do not establish loaded clearances, a fleet
distribution, or the sizes of every vehicle in a render category.

## Reuse conditions and remaining gates

[DATA.GOV.HK terms](https://data.gov.hk/en/terms-and-conditions) allow
commercial and non-commercial reproduction and distribution subject to source
and Government/Relevant Organisation attribution, intellectual-property
acknowledgement, indemnity, and the as-is disclaimer. [CSDI terms](https://portal.csdi.gov.hk/csdi-webpage/doc/TNC?lang=en)
likewise require source/IP acknowledgement and include indemnity and as-is
terms. These conditions do not relicense Government datasets as MIT or ODbL;
check current terms before publishing or redistributing derived packages.

No source verified here supplies traffic-signal phases or movement-conflict
matrices. Official signal points remain device locations only. The local
lane/turn paths, route geometries, full transit package, collision envelopes,
live NPC traffic, and sustained performance/release gates remain incomplete;
the public traffic gate must stay disabled.
