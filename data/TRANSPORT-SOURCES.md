# Offline transport-route sources

Audited 2026-12-02 for the Mong Kok / Yau Ma Tei district. Route geometry and
stop-order data are separate official datasets; the game must not fetch either
service during play.

## Route geometry

- [Franchised bus lines](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638844988873_41214/FeatureServer/0)
  are available from the CSDI feature service as route geometries. The service
  exposed 2,262 features when checked. Features include route and direction
  identifiers. A bounded offline export should retain source identifiers and
  clip/use only geometries intersecting the playable district.
- [Green-minibus lines](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1697082463580_57453/FeatureServer/0)
  are available from a separate CSDI feature service; its checked export
  contained 1,164 route geometries. The bulk GeoJSON is also available from
  [CSDI](https://portal.csdi.gov.hk/csdi-webpage/file-api?dataset_id=td_rcd_1697082463580_57453&format=geojson&layer_name=GMB_ROUTE_LINE).
- These line datasets describe real route paths and directions. They do not,
  by themselves, provide ordered stop points or establish current temporary
  diversions.

## Ordered stops and service estimates

The Transport Department's [bus route information](https://data.gov.hk/en-data/dataset/hk-td-tis_23-routes-fares-geojson/resource/455c92d8-cb7e-4aec-8deb-5ef769b19037)
and [GMB route information](https://data.gov.hk/en-data/dataset/hk-td-tis_23-routes-fares-geojson/resource/ede023b4-f470-4edf-b1a0-dc6713e6021e)
provide downloadable GeoJSON stop points, not route-line geometry. The checked
files contained 56,161 bus points and 13,107 GMB points. Their route IDs,
`routeSeq`, and `stopSeq` fields preserve route/direction/stop order; each point
also has a `lastUpdateDate`. The resource pages reported a biweekly update cycle
and a last update of 19 November 2026 when audited. See the official
[route-fare GeoJSON specification](https://static.data.gov.hk/td/routes-fares-geojson/dataspec/ptroutefare_geojson_dataspec.pdf)
for field definitions.

Match geometry and stops by route ID and direction/sequence, validate that
ordered stops lie on or near their route geometry, and fail preparation with a
specific data-gap report when a match is ambiguous or missing. Do not invent a
route line or label an estimated path as a real service. Any fictional midnight
headway or dwell time must be labelled as a game estimate, not sourced as an
official timetable.

The TD's separate [GTFS headway dataset](https://data.gov.hk/en-data/dataset/hk-td-tis_11-pt-headway-en/resource/fdf96be4-830a-4b8d-95f7-d6bd7fe37b2d)
provides route, trip, stop, stop-time, frequency, and calendar records. The
resource page reported a 19 November 2026 update and biweekly updates; the
downloaded archive has no `shapes.txt`, so it does not supply route geometry.
GTFS route 1002's 48 ordered stop IDs match the bus stop feed's route 1002,
direction 1 sequence exactly. The corresponding 47-part CSDI geometry remains
an ambiguous closed cycle with interior intersections/overlaps; this
cross-check does not make it safe to include. Do not assume GTFS route IDs are
globally interchangeable with CSDI route/direction keys.

## Red minibuses

No comprehensive, verifiable red-minibus geometry and ordered-stop feed was
found in the official sources checked. The Transport Department explains that
red-minibus services and fares are not subject to its approval in the same way
as scheduled GMB services; its
[route-conversion scheme](https://www.td.gov.hk/en/transport_in_hong_kong/public_transport/minibuses/rtg/index_t.html)
lists selected routes, not a complete route/stop dataset. Per the project
decision, red minibuses may appear only as ambient vehicles; they must not be
presented as running named or verified service routes until a suitable source
is found.

## Reuse and attribution

The [DATA.GOV.HK terms](https://data.gov.hk/en/terms-and-conditions) and
[CSDI terms](https://portal.csdi.gov.hk/csdi-webpage/doc/TNC?lang=en) permit
commercial and non-commercial reproduction and distribution subject to their
conditions. They require clear source and Government/Relevant Organisation
intellectual-property attribution and impose indemnity obligations; the data is
provided as-is. Recheck the current terms before publishing or redistributing
derived packages. These Government datasets are **not relicensed as ODbL or
MIT**.

Credit the route package to © Hong Kong SAR Government, Transport Department,
DATA.GOV.HK and CSDI, as applicable. Preserve source URLs, retrieval time,
source update dates, hashes, route IDs, and route-sequence metadata in every
offline export.

## Traffic-signal locations

The local OSM extract has no `highway=traffic_signals` nodes, but an official
Transport Department source is available separately: [Traffic Aids Drawings
(2nd generation)](https://data.gov.hk/en-data/dataset/hk-td-tis_16-traffic-aids-drawings-v2/resource/0f157998-acc9-4fbd-b559-da94e4b5b221),
[Traffic Light Point resource](https://data.gov.hk/en-data/dataset/hk-td-tis_16-traffic-aids-drawings-v2/resource/eaec9681-b03a-4a81-ba29-e42aaf0dd153)
is the point-specific GML source; the preceding link is a consolidated FGDB.
The point-resource page reports monthly updates and a last update of 31 October
2026. Its [CSDI
FeatureServer](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638928986276_39755/FeatureServer/32)
layer `DTAD_TRAFFIC_LIGHT_PT` provides signal-device points and attributes
including `FEATUREID`, `REFNAME`, `ANGLE`, and `LAST_UPD_DATE`. A district-bounds
query on 3 December 2026 returned 2,244 points.

These are device locations, not junction movement groups or signal plans. No
phase timing or conflict matrix is supplied. Preserve source IDs and attributes,
map devices to road junctions only when the association is unambiguous, and use
estimated game phases only after conflict-free movements are validated. Keep
deterministic yield/conflict reservations at unmatched junctions; do not infer
signal locations from road geometry alone.

## Road-network restrictions and detector data

The TD's [Road Network (2nd Generation) FeatureServer](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer)
adds a road-centre [CENTERLINE layer](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer/10?f=pjson),
edge-sequence [TURN records](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer/11?f=pjson),
and point [VEHICLE_RESTRICTION records](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer/0?f=pjson).
These provide road IDs/direction, restricted-turn records, and posted vehicle
limits, respectively. They do not provide verified lane-centre paths, traversable
turn curves, or long-vehicle swept-clearance proof; preserve IDs and validate
any match to the local OSM graph.

The TD's [Traffic Data of Strategic / Major Roads](https://data.gov.hk/en-data/dataset/hk-td-sm_4-traffic-data-strategic-major-roads)
dataset describes raw detector speed, volume, and occupancy updated every
minute, plus processed road-segment speeds updated every two minutes. Its [raw
XML resource](https://resource.data.one.gov.hk/td/traffic-detectors/rawSpeedVol-all.xml)
returned HTTP 200 on 3 December 2026 with a payload dated 3 December and two
30-second sample periods. Earlier attempts received HTTP 403, so access must
not be assumed stable. The separate [detector-location layer](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1671693191724_92214/FeatureServer/0?f=pjson)
contains 807 points; 17 locations fall within the exact game-map bounds, and
all 17 IDs occurred in both periods of that one retrieved sample. This is
sparse point/lane speed data, not completed-route travel time; detector-to-edge
mapping, historical representativeness, and confidence/age handling remain
unvalidated. Do not fetch it during gameplay.

## Local coverage audit

The first conservative association pass matched 199 devices to 106 road nodes,
left 31 devices ambiguous, and left 2,014 unmatched. Of the unmatched devices,
1,654 have a degree-two road node within 8 m; proximity alone does not establish
a junction movement. No signal phases or movement groups are validated yet.

The offline route-package builder parsed all 56,161 bus and 13,107 GMB stop
features. Its first geometry validation accepted 240 of 596 bus lines and all
94 GMB lines; 356 bus lines were rejected for cyclic or intersecting/overlapping
multipart geometry (first rejected routes: bus 1002/1, 1006/1 and 1008/1).
The build stopped before stop-distance/outlier validation, and no package was
produced. These routes must not be silently omitted. The CSDI line-resource
pages do not publish a verified update date; the DATA.GOV.HK resource page gives
creation/publication date 2023-02-24 and biweekly frequency, which is not a
substitute for a source update date.

A separate stop-order audit classified the 356 rejects as 20 cycles, 13
branched endpoint graphs, and 323 inter-part intersection/overlap cases.
Ordered stops yield unique traversal candidates for only 4 cycles, 2 branched
routes, and 146 intersection/overlap routes; the remaining cases are ambiguous,
impossible, or outliers. Even unique nearest-stop assignments do not prove the
cycle seam or route traversal through interior crossings, so none were accepted
as verified geometry at that stage.

The builder now also supports a simple closed cycle when its first and last
stop are the same point and ID, and the intervening ordered stops select exactly
one direction. It rotates the existing geometry at the uniquely projected
terminus, without adding a route segment. Synthetic tests cover both directions
and district entry/exit. A fresh audit of the same 596 district bus features
still accepted 240 open lines and rejected 356 ambiguous geometries; none of
the rejected examples qualified as a simple cycle. This does not produce a
complete route package or validate the accepted lines' stop distances.

The local OSM extract contains 2,340 road ways (source timestamp
2026-10-26T04:10:48Z). Of these, 1,769 have a `lanes` tag, 241 have `turn:lanes`,
and 22 each have `lanes:forward` and `lanes:backward`. The OSM extract has no
`highway=traffic_signals` nodes; use the separate official point source above.
Treat lane layouts as partly mapped and partly inferred. Junction control must
use deterministic yield/conflict reservations unless signal devices have been
unambiguously associated with validated movements; no published phases exist.

A preliminary stop-to-route geometry check selected route/direction geometries
with at least one source vertex inside the playable district, then matched
15,612 bus stops and 1,214 GMB stops. Median nearest-route distances were 6.2 m
(bus) and 6.1 m (GMB), but 12 bus stops and one GMB stop were more than 100 m
from their matched geometry. Vertex selection can miss a segment crossing the
district without an interior vertex, so the exporter must use segment/bounds
intersection, report and resolve or explicitly exclude these outliers, and
cannot treat this aggregate check as approval of a route package.

On 3 December 2026 an end-to-end scoped package was built from the official
CSDI route-line layers and complete DATA.GOV.HK bus/GMB stop GeoJSON feeds. The
CSDI query used a WGS84 envelope containing the game bounds and returned 670 bus
and 100 GMB line features; the stop feeds contained 56,161 bus and 13,107 GMB
features. The stop resource pages reported a 19 November 2026 update and
biweekly frequency. The CSDI line resources do not publish a verified update
date, so the package records those dates as unpublished rather than borrowing
the stop-feed or resource creation date.

The package `data/route-package-pilot.json` explicitly selects only bus
route 1001/direction 1 and GMB route 2000977/direction 1. Both pass the existing
strict geometry, ordered-stop, stop-distance, district-section, and portal
checks: respectively 25 stops/367 vertices and 9 stops/202 vertices. Its
`route_scope` identifies 698 district-intersecting route keys in the supplied
feeds, includes 2, and enumerates the other 696 as excluded. This is a validated
two-route pilot, **not** complete transit coverage; excluded routes have not
been approved, and ambiguous or inferred geometry is not included as official.
The package retains source URLs, retrieval time, source dates, feature counts,
and SHA-256 hashes. The builder's opt-in explicit route scope makes this
incomplete pilot scope auditable while leaving the default all-district build
strict.

The first full audit applied the strict builder independently to every
district route/direction key from those feeds: 698 candidates (604 bus, 94
GMB). It accepted 206 (140 bus, 66 GMB), retaining 3,879 ordered stop
occurrences and 229,176 geometry vertices. A follow-up examined all 116 routes
first rejected for `ambiguous_stop_position`. On open paths only, equal-nearest
projections were retained as candidates and the full official ordered stop
sequence was accepted only when it had exactly one strictly monotone
assignment across both directions. Seven GMB route/direction keys met that
test: 2002815/1, 2002815/2, 2003537/1, 2003538/1, 2003570/1, 2008850/2, and
2008883/2. Their original source paths and stop points were preserved; no
geometry was altered. The other 109 stop-position cases remain ambiguous.

The previous scoped package contained 213 routes (140 bus, 73 GMB), 3,998
ordered stop occurrences, and 231,262 geometry vertices. Its 485 excluded
routes retained a per-key first strict failure: 356 `ambiguous_geometry`, 109
`ambiguous_stop_position`, 8 `missing_route_geometry`, 8
`stop_order_geometry_mismatch`, and 4 `stop_outlier`. By mode, bus had 140
accepted and 464 excluded (356 ambiguous geometries, 97 ambiguous stop
positions, 8 missing geometries, 3 stop outliers); GMB had 73 accepted and 21
excluded (12 ambiguous stop positions, 8 stop-order mismatches, 1 stop
outlier). The unscoped build then stopped at ambiguous bus route 1002/1; the
scoped package preserved full official route paths and stop order. No
ambiguous geometry was reconstructed at that stage.

The official bus [CSDI feature layer](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638844988873_41214/FeatureServer/0?f=pjson)
also exposes measured Esri polylines. Its JSON response with `returnM=true`
has SHA-256 `9355d99751cbacce172aad66d5bc2d72fac6474f6b6e39fd2446bd9561a99549`.
All 670 features' attributes and XY coordinates exactly match the retained
GeoJSON response, whose format omits M values. Measures start at zero and are
non-decreasing along the contiguous parts; three features contain flat
intervals with distinct coordinates. Overall measures were within 1% of the
projected path lengths. [Esri's geometry specification](https://developers.arcgis.com/rest/services-reference/enterprise/geometry-objects/)
defines the M coordinate in measured polylines. For recovery the builder
requires exact attribute and coordinate identity, identical measured junction
endpoints, finite strictly increasing measures, explicit terminal ID fields
matching the first and last official stops, and a unique strictly increasing
stop assignment. It retains the source path, including intersections and
overlaps; it never creates junctions, substitutes a shortest path or changes
stop-distance and boundary thresholds.

The rebuilt `data/route-package-validated-routes.json` contains 357 of 698
route keys: 284 bus and 73 GMB, with 7,580 stop occurrences and 469,481
vertices. Its 144 newly accepted bus keys use the measured traversal; all 213
earlier route records are unchanged. The other 341 keys remain explicitly
excluded with first failures: 288 `ambiguous_stop_position`, 30
`stop_order_geometry_mismatch`, 12 `stop_outlier`, 8
`missing_route_geometry`, and 3 `invalid_measured_geometry`. The last three
have non-increasing source measures and are not repaired by guessing. Route
1002/1 still fails for ambiguous stop position. The manifest
`data/route-package-validated-routes.manifest.json` pins every source hash,
including the measured response; it can be copied beside the exact downloaded
source files to reproduce the package. Changes to any pinned input fail closed.

For the 288 remaining first-failure stop-position cases, the TD
[GeoJSON data dictionary](https://static.data.gov.hk/td/routes-fares-geojson/dataspec/ptroutefare_geojson_dataspec.pdf)
defines `routeSeq` as the route direction and `stopSeq` as the stop order,
but supplies no stop-to-line measure. The downloaded bus stop feed has the
same properties on all 56,161 features and no chainage field. The independent
[CSDI bus stop layer](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638874475129_49745/FeatureServer/0?f=json)
is an unmeasured point layer with stop ID and update date, not a route-specific
linear reference.

The official [TD headway GTFS](https://static.data.gov.hk/td/pt-headway-en/gtfs.zip)
retrieved 2026-12-03T08:42:19Z has SHA-256
`b5161970654452fc133b6e3a949c68218c77c8d7505d279ede2e936ddf3ec0f6`.
Its 1,379,794 `stop_times.txt` rows include trip, stop and sequence but no
`shape_dist_traveled`; the archive contains no `shapes.txt`, and `trips.txt`
has no shape or direction field. Its
[data dictionary](https://static.data.gov.hk/td/pt-headway-en/dataspec/ptheadway_dataspec.pdf)
describes stop sequence as ordering within a trip. This supplies no independent
mapping of a stop occurrence to a repeated position on the CSDI measured line.
For example, all 16 GTFS trips for bus 1002 match its 48-stop direction-1
sequence, but the pinned measured and stop inputs still give multiple
equal-nearest candidate positions at stops 8 and 13 and no strictly increasing
assignment for the complete sequence. The first-failure label does not imply
that resolving just that first ambiguity would validate the route. No new
assignments or package coverage are justified by these sources; all exclusions
and live eligibility remain unchanged.

The previous matching audit against the 213-route package had 369.727 km of
in-graph-envelope geometry, 320.593 km matched, 594 matched stops and 60 matched
portals. The 357-route audit has 663.627 km of in-graph-envelope geometry,
578.996 km matched, 1,041 matched stops and 121 matched portals. This is offline
graph-alignment evidence only: it does not certify bus access, service
availability, or live-traffic integration.

An excluded route's recorded failure is the first error returned by the
current strict build; correcting it may expose another failure. The 357-route
package is not proof that all other routes fail for only one reason, and is
not full transit completion. Route schedules, temporary diversions, and
current service availability remain outside this package.

The offline section audit `data/transit-section-eligibility.json` checks each
packaged district interval against the matching audit. Stops are relevant only
when their projected chainage falls within that section, including its
boundaries; a stop's `in_district` flag does not attach it to every excursion
of a route. The evidence requires one directed matched run to cover the exact
interval, all interval stops matched to that run, and each required entry/exit
portal matched on it. A run may be extended to an exact boundary only when the
boundary and every intervening point sampled at up to 5 m spacing uniquely
match the same directed edge with the run's existing route history.

The matcher still records run endpoints at sample midpoints, but now separately
projects exact section boundaries and tests a connected path to an adjacent
run; it does not extrapolate beyond a directed edge endpoint. The earlier
213-route audit found 38 sampled boundary extensions (37 entries and one exit)
on the same directed edge. Another 38 nearby attempts remained unresolved: 36 projected
beyond directed-edge endpoints and two cannot establish conditional-turn
context. These sampled endpoint matches do not establish complete sections: none of the
251 sections had one connected run covering its full interval, and none had
complete graph evidence. Also, 75 had unmatched relevant stops, 154 an
unmatched entry portal, 206 an unmatched exit portal, 68 no relevant stop,
and 15 a route-level restricted-access gap whose location is unavailable. The
closest sample span covers 96.6% of GMB 2004762/2 section 1, but still misses
4.0 m at entry and ends 2.5 m before the route endpoint. The entry projection
falls beyond a directed-edge endpoint, and the final stop (20012427) has no game
road within the matcher’s 12 m bound. The section ends at the route endpoint,
so no exit portal is required; that does not waive exact route coverage or stop
matching. The OSM matcher result remains ineligible; increasing its snap
tolerance or inventing a graph connector would be unsafe. Official TD
centerline evidence added below resolves route-line alignment, but not this
section's stop/curb or vehicle-access gaps. In the 357-route audit, 75 sampled
boundary extensions are recorded; all 430 district sections still lack
complete graph evidence and none is eligible for live buses.

No section is approved for live buses. The OSM game-road matcher still does
not certify bus-specific access, and its section report still records two
conditional-turn notes globally. A separate vehicle-specific check below
resolves those two `length > 8 m` notes for public light buses only; standard
buses and any other condition remain unresolved.

### Official TD road evidence for GMB 2004762/2, section 1

On 3 December 2026, a small public-data snapshot was fetched from the
Transport Department's [Road Network (2nd Generation)](
https://data.gov.hk/en-data/dataset/hk-td-tis_15-road-network-v2) CSDI
FeatureServer. DATA.GOV.HK reported the dataset last updated 20 November 2026
with monthly updates. The [CENTERLINE layer](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer/10),
[TURN layer](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer/11),
[VEHICLE_RESTRICTION layer](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer/0),
[PROHIBITION layer](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer/5),
[PERMIT layer](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer/6),
and [BUS_ONLY_LANE layer](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer/9)
were queried in a 30 m buffered section envelope. The [current v2 file list](
https://static.data.gov.hk/td/road-network-v2/dataspec/file_list.csv) names
these source classes. The [TD GML specification](
https://www.td.gov.hk/filemanager/en/content_4421/121130%20package_rdnet_-gml_vasp.pdf)
defines `TRAVEL_DIRECTION` 1/2/3/4 as both directions/against digitized
direction/digitized direction/restricted. The CSDI v2 layer exposes that field,
but its metadata does not independently restate the code meanings; this is
geometry evidence, not a legal road-access certification.

The route interval (chainage 39,399.075–39,589.607 m) aligns with a connected
sequence of four TD centerlines, `ROUTE_ID`s 105856, 105882, 105840 and 105759,
all `TRAVEL_DIRECTION=3`. A 202-point audit at no more than 0.948 m spacing
found a maximum route-to-centerline offset of 0.042 m; the exact interval
boundaries are 0.016 m and 0.015 m from the lines, and the three consecutive
centerline endpoints meet with 0 m gaps. This resolves the route-line and
entry/endpoint alignment against this TD snapshot, which the OSM matcher could
not prove. It does not certify continuous clearance or replace the separate
game-road graph. The selected centerline features' own `LAST_UPD_DATE_V` is
8 May 2009, despite the dataset-level November 2026 update date.

The official stop point 20012427 (feed update 13 October 2026) is still 19.359 m
from the nearest centerline in that route sequence, beyond the existing 12 m
match bound. The route geometry does not establish a safe curb, boarding point,
or connection from that stop to the road. This remains a hard stop/access gap.

The two district OSM notes are exactly relation
[1446625](https://api.openstreetmap.org/api/0.6/relation/1446625/full.json),
version 4 (2023-08-29), `no_left_turn @ length > 8`, and relation
[19844736](https://api.openstreetmap.org/api/0.6/relation/19844736/full.json),
version 2 (2025-11-21), `no_right_turn @ length>8`. TD states that the legal
maximum overall length of a light bus is 7.5 m, effective 5 July 2020, in its
[PLB regulations](https://www.td.gov.hk/en/transport_in_hong_kong/public_transport/minibuses/new_regulations/index.html).
Therefore these two explicit length conditions do not apply to a compliant
GMB/public light bus; they remain unresolved for standard buses. Neither
nearby TD TURN row is treated as an exact OSM correspondence: the closest row
to relation 1446625 is 1.144 m away but its outgoing road name differs, while
the candidate for relation 19844736 has matching road names but its via point
is 5.129 m away. The size conclusion relies on the OSM conditions plus the TD
legal vehicle limit, not spatial proximity.

The buffered TD access-layer query also found a PLB prohibition on adjacent
Bute Street (`ROAD_ROUTE_ID=105825`, 07:00–10:00 and 18:00–20:00), 21.48 m from
the route-section endpoint; one vehicle-restriction record and two bus-only
lane records on other route IDs; and no permit-access sign in the envelope.
None of those records is on the four matched centerline route IDs, and missing
records do not prove permission. The nearby Bute Street restriction could
matter if a stop-access path used that road; no such path or operating-time
proof is available.

On 3 December 2026, the current official GMB JSON was independently rechecked:
its SHA-256 remains `477df618c740e36f9478af06347470cf79d7e35fbe002db37320c74381125d70`,
matching the retained package source. Stop 20012427 is named Sai Yeung Choi
Street South near Pioneer Centre, at 114.169187, 22.322290; the current CSDI
route feature 517 names the same endpoint but its line ends at approximately
114.169373003, 22.322313997. This is an offset between source geometries,
not evidence that the stop may safely be moved to the line.

The offline audit now records nearest finite game-graph segments, retaining
the graph content hash and unclamped projection fractions. The route endpoint
projects inside edge `1299968893:4:12041470180`, 0.634 m away; the stop is
19.952 m from that same nearest edge. The entry's nearest edge
`150771640:1:6370140834` is 3.466 m away but its projection falls before
the edge start (fraction -0.083), and the district graph has no incoming edge
at that start node. These nearest-edge measurements do not establish directed
route coverage, extend the game graph, fix the stop location, or prove access.
The existing eligibility and 12 m limits are unchanged.

The retained `data/source.osm.json` (SHA-256
`6fb3ca40b4500c1f430ce61eb2e3987216a1f7b2c266aa82d0cd1a751c8852d2`)
does contain the preceding one-way segment of OSM way 150771640, from node
1161864045 outside the district to node 6370140834 inside it. The source
segment crosses the district boundary, with 3.443 m inside; the official entry
point is 0.135 m from the finite source segment. The shipped game graph omits
this segment. A separate experimental graph can now include its clipped
portion; that is not proof of route coverage, stop access or vehicle
clearance. The shipped graph was not changed.

`tools/prepare_map.py` drops a source segment whenever either endpoint is
outside the rectangular bounds, before computing the largest graph component.
Clipping this segment at the boundary would create a new, non-OSM endpoint.
An in-memory trial against `RoadIndex` shows that even this corrected finite
segment does **not** make the official entry an exact game-graph match: the
entry is 0.137 m from the clipped segment, but its projection is 0.025 m
before the segment's boundary endpoint, so the existing matcher still returns
`beyond_directed_edge_endpoint`. Extending the segment outside the district or
relaxing that check would not prove coverage.

The retained extract has 132 boundary-crossing source segments with an endpoint
already in the game graph, including 30 tagged as bridges, tunnels, or
non-ground layers; 25 source restriction relations mention their ways.
Those are candidate counts, not safe additions. The opt-in pipeline below
adds only a segment with one inside endpoint already in the retained component
and an existing graph way; entirely outside segments and disconnected ways
remain excluded. Each boundary node has a distinct way/segment-derived ID and
records the two source node IDs and clipped side; coincident synthetic nodes
are not merged. The lane preparer reconstructs the clipping from source nodes,
bounds and origin, verifies the canonical source-content hash, coordinates and
direction, and rejects altered or unused provenance. The graph also retains
the raw source-file SHA-256. Original graph edges and restriction records are
retained.

An isolated build from the retained extract added 77 boundary nodes and 92
directed edges, including the 3.44 m segment for way 150771640. All 9,487
directed edges passed lane-source verification; the existing 298 restrictions
were unchanged, and the added edge follows that way's mapped direction. No
existing road-width estimate changed, but one new unresolved close-road pair
appeared: `680332378:0:boundary-680332378-0` and
`1021370935:0:boundary-1021370935-0` are 1.6576 m apart. Their original
one-way ways diverge at OSM node 6370140272 outside the district, approximately
3.958 m and 5.237 m from the respective clipped endpoints. This explains the
source topology but does **not** prove physical clearance; the warning remains.

The initial preview changed 28 existing heights by up to 3.144 m. Rebuilding
the original graph showed this included pre-existing rebuild drift; adding
boundary leaves also changed eight existing heights by up to 1.174 m by
changing edge weights and grade constraints. Boundary leaves now use fresh
DTM/layer estimates clamped against the freshly rebuilt same-way interior
node, without changing original-node calculations. A seeded pilot rebuild
verified the official model tile SHA-256
`de2e326f041ffcb9080ee6fde5722f532f9fc1af42bbe14c2cc648fdbfc050e4`
and reproduced the original crossing, profile anchors and estimated datum
offset. The resulting clipped and unclipped fresh rebuilds have identical
existing-node heights. However, **both** still differ from the shipped
elevation at 14 existing nodes, by up to 2.346650 m; the historical producer
detail needed to explain this difference is unavailable. The shipped elevation
was built at `2026-11-27T06:59:51.540945Z` and appears in commit `16b1f8e`; its road
heights and pilot are unchanged in the later shipped version. On Ho Man Tin Hill
Road's way 509587960, the previous `2ac5692` graph contained only its junction
node 1636641378, at the same 32 m height. In the shipped graph, its ten new
segments all descend from that node at the 12% limit, ending at 25.438650 m;
the freshly rebuilt ground estimate at that endpoint is 23.092 m. This
endpoint has only ground-layer incident edges; the committed elevation
algorithm can only lower its initial estimate. The pilot anchors are over
1.78 km away by graph distance and cannot raise it to the shipped height.
The profile is consistent with preserving an earlier junction height, but
the original operation or producer inputs are not recorded, so it is not
evidence to freeze that height or to overwrite the shipped package.

The separate graph-version difference is explained by source bytes, not graph
geometry: Git's retained LF extract hashes to `6fb3ca40...` and rebuilds
version `7a3eb36ac625`; the equivalent CRLF extract hashes to
`0f2b94983b51c433cbf6aa3a4d770edb821a677a4eb40f8dee691ed37d60779b`
and reproduces shipped version `26cc699abef2` and every district field except
the download timestamp. The version remains a hash of the **exact** input
bytes; no hash validation was relaxed. To reproduce this historical unclipped
graph without changing shipped data:

```sh
.venv/bin/python - <<'PY'
from pathlib import Path
import hashlib
raw = Path("data/source.osm.json").read_bytes()
crlf = raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
assert hashlib.sha256(crlf).hexdigest() == "0f2b94983b51c433cbf6aa3a4d770edb821a677a4eb40f8dee691ed37d60779b"
with Path("historical-source-crlf.osm.json").open("xb") as source:
    source.write(crlf)
PY
.venv/bin/python -m tools.prepare_map --source historical-source-crlf.osm.json \
  --output-dir historical-graph-preview
```

This builds an isolated graph, widths and places only, not elevation or a
production bundle. The residual elevation difference and width conflict still
block production promotion.

Build a separate preview in a new or empty directory (never `data/`):

```sh
.venv/bin/python -m tools.prepare_map --clip-boundaries \
  --output-dir boundary-preview --dtm-seed data/elevation.json \
  --pilot-seed data/elevation.json
cp data/facility-source.osm.json boundary-preview/
cp -R .map-cache/landsd boundary-preview/model-source-cache
.venv/bin/python -m tools.prepare_building_models --data-dir boundary-preview \
  --cache boundary-preview/model-source-cache --source-seed data/building-models.json
.venv/bin/python -m tools.prepare_facilities --data-dir boundary-preview \
  --source boundary-preview/facility-source.osm.json
.venv/bin/python -m tools.prepare_pedestrians --data-dir boundary-preview
```

The command writes a distinct-version graph, regenerated widths, places and
elevation, and validates all lane source facts. The DTM seed must match its
own district version and the preview's origin and bounds; its hash is retained.
The pilot seed pins the source tile and crossing, not old road heights. The
model seed requires the exact recorded URLs and content hashes; the example
uses an existing cache and fails closed if its contents differ. The preview
rebuild reproduced all 25 model source hashes, generated 15 models with 19,144
triangles, 511 facility attachments, and 21,016 walking links with 156
crossings; runtime model/facility hashes and the walking geometry key matched.
Two graph rebuilds matched apart from build-time fields. This is **not** a
production bundle: transit-derived packages still reference the shipped graph
and need coordinated rebuilding and validation. `RoadMap` rejects stale
widths, places and elevation; building and facility packages also check hashes.
No shipped data or eligibility gates were changed.

The reproducible offline auditor is `tools/audit_td_transit_evidence.py`.
`data/transit-td-road-evidence.json` preserves the bounded CSDI and OSM source
records, query URLs, retrieval time, feature hashes and attribution;
`data/transit-td-road-evidence-audit.json` records the resulting measurement.
Refresh the public snapshot and reproduce the offline report with:

```sh
.venv/bin/python -m tools.audit_td_transit_evidence fetch \
  data/route-package-validated-routes.json data/transit-td-road-evidence.json
.venv/bin/python -m tools.audit_td_transit_evidence audit \
  data/route-package-validated-routes.json data/district.json \
  data/transit-td-road-evidence.json data/transit-td-road-evidence-audit.json
```

The auditor does not authorize live use.

The [CSDI terms](https://portal.csdi.gov.hk/csdi-webpage/doc/TNC?lang=en) and
[DATA.GOV.HK terms](https://data.gov.hk/en/terms-and-conditions), checked
3 December 2026, permit commercial and non-commercial reproduction subject to
clear source/IP attribution and indemnity obligations; Government data is
provided as-is. The road evidence is credited to © Hong Kong SAR Government,
Transport Department, DATA.GOV.HK and CSDI. The OSM relation records are
© OpenStreetMap contributors under ODbL 1.0.
