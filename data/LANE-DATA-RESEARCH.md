# Lane-data evidence review

Reviewed 2026-12-03. No lane-preparation code or source packages were changed.

## Retained OSM coverage

`data/source.osm.json` contains 2,340 highway ways (extract timestamp
`2026-10-26T04:10:48Z`): 1,769 have `lanes`, 241 `turn:lanes`, 22 each
`lanes:forward` and `lanes:backward`, and 8 `turn:lanes:forward` plus 2
`turn:lanes:backward`.

Running the existing lane preparation and validation against the shipped
district gives 9,395 directed edges. The existing source checks accept lane
counts for 4,957 edges (4,821 from `lanes`, 68 from `lanes:forward`, 68 from
`lanes:backward`). They leave 4,438 unresolved: 2,717 forward and 1,676
backward directional counts are absent, while 45 ways use shared or reversible
lanes requiring explicit handling. Accepted OSM tags are mapped-source facts,
not a survey.

Among those 4,957 edges with accepted counts, only 619 have usable mapped turn
indications. Another 4,295 have no turn-lane tags, 24 have tags that provide no
usable indication for that direction, and 19 have malformed/mismatched
indications. No turn permission was inferred to produce these figures.

## Official TD evidence

- TD's [Road Network (2nd Generation)](https://data.gov.hk/en-data/dataset/hk-td-tis_15-road-network-v2)
  advertises road direction and restricted-turn data. Its official
  [CENTERLINE schema](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer/10?f=pjson)
  includes `TRAVEL_DIRECTION` but no lane-count or lane-assignment field.
  The official [TURN schema](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer/11?f=pjson)
  represents restricted movements using edge IDs and `NO_TURN`; it does not
  identify turn arrows by lane. Neither schema fills the OSM count gaps.
- TD's [Traffic Aids Drawings (2nd generation)](https://data.gov.hk/en-data/dataset/hk-td-tis_16-traffic-aids-drawings-v2)
  includes road-marking symbol points. The official
  [symbol-point schema](https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638928986276_39755/FeatureServer/27?f=pjson)
  provides point geometry, `REFNAME`, `RULEID`, `ANGLE`, and `FEATUREID`, but
  no road-edge or lane identifier. A bounded public query found directional
  marking codes in a box covering the playable area, so this is a possible
  future source for resolving *specific* turn-lane gaps after a defensible
  lane association.
- TD's [Transport Planning and Design Manual, Volume 3 (August 2026)](https://www.td.gov.hk/filemanager/en/content_5055/V3_08_2026.pdf),
  sections 5.3.1.1, 5.3.2.39 and 5.6.3, identifies RM 1017 as a straight-ahead
  arrow and RM 1017–1030 as regulatory directional arrows that limit individual
  lane movements. It says drivers may change lanes before the stop line, but
  must follow the lane arrow after passing it; separate traffic signs are
  required to indicate turning prohibitions.
- The TD
  [Road Users' Code, Junctions](https://www.td.gov.hk/en/road_safety/road_users_code/index/chapter_5_for_all_drivers/junctions_/index.html)
  likewise instructs drivers to follow lane-indication arrows.
- The TD
  [Traffic Data of Strategic / Major Roads](https://data.gov.hk/en-data/dataset/hk-td-sm_4-traffic-data-strategic-major-roads)
  feed contains lane-level detector measurements, as noted in the retained
  transport research, but they are sensor readings rather than a lane inventory
  or lane-to-turn assignment.

## Bounded official-arrow association check

Reviewed 2026-12-03. A reproducible public sample is saved under
`data/td-arrow-lane-evidence/`; its manifest records the exact query URLs,
retrieval time, response hashes, dataset attribution and
[DATA.GOV.HK terms](https://data.gov.hk/en/terms-and-conditions). The sample
contains one symbol point (`DTAD_RD_MARK_SYM_PT`, `OBJECTID=38`) and the 18
`DTAD_RD_MARK_LINE_C` features intersecting a 50 m square around it.

The point has `REFNAME=1017`, `RULEID=7`, `ANGLE=102.657`,
`FEATUREID=1415921`, and `ELEVATION=null`. The nearby line features comprise
eight `RM1101`, four `RM1102`, four `RM1104`, and two `RM1107` records;
15 have null `ELEVATION` and three have `A01`. Their `FEATUREID` values do
not link to the arrow's, and both layer schemas declare no relationships.
The exact coordinates and line geometries show nearby marking evidence, but
do not establish a source-defined arrow-to-lane relationship or a complete,
shared-level lane boundary.

The official
[TD Traffic Aids Drawings data dictionary](https://static.data.gov.hk/td/traffic-aids-drawings-v2/dataspec/tadrawings_dataspec.zip)
defines `RULEID` as a representation-class rule ID, `FEATUREID` as a feature
ID, and `ELEVATION` as relative level. It does not define `RULEID` as a
movement code, establish an arrow-to-lane key, or specify an `ANGLE` compass
orientation convention. The dictionary describes `ANGLE` for cartographic
representation but leaves the direction convention unresolved. The
[Transport Planning and Design Manual, Volume 3](https://www.td.gov.hk/filemanager/en/content_5055/V3_08_2026.pdf),
§5.4.2.79, describes RM 1017–1030 as directional arrows and elsewhere
identifies RM 1017 as straight-ahead; it does not document a field crosswalk
from the point layer's `REFNAME` or `RULEID` to each movement.

**Decision:** no arrow was assigned to a lane and no matching audit code was
added. The missing evidence is (1) an authoritative arrow-to-directed-lane or
approach identifier, or surveyed lane centerlines/boundaries with their
directed connectivity; (2) a documented mapping from the point fields to the
arrow's allowed movement and orientation; and (3) non-null, shared vertical
level and revision provenance for the arrow and candidate lane. Nearest-point
or estimated lane-offset matching cannot fill these gaps. This is a data
association blocker, not evidence that the arrows lack operational meaning.

## Decision

No new offline audit or lane-permission code was added. The retained official
centerline/turn sources are not lane-specific, and the public road-marking
symbols have no lane ID. Assigning a nearby symbol to an OSM lane using only
estimated lane offsets and point proximity would be a new inference, not a
source-validated resolution. The marking data may support a bounded, reproducible
join later if a matching rule can prove a unique approach lane and arrow
direction; until then the counts above remain gaps. OSM `turn:lanes` remains the
only retained source for lane-specific turn indications. Unmarked turns remain
unresolved; these findings do not certify swept paths or physical safety.
