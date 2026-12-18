# organoidtracker-trackmate-xml-points-tiff-stack-i914

A label only. It reads the spots of one time point from a TrackMate XML that OrganoidTracker exported, and marks
each as a point on the grid of that time point's TIFF stack. The array is `zyx` with the stack's shape; the voxel
of a spot holds the spot's ID + 1, every other voxel is 0.

Written for `zenodo-7197573-intestinal-organoid-nuclei-tracking` (Huelsz-Prince et al.): confocal time lapses of
nine intestinal organoids (positions `nd<exp>xy<pos>`), one TIFF z-stack per time point and channel, and the
manually tracked nuclei of each position as a TrackMate XML, an OrganoidTracker `.aut` and pickles.

- **URLs.** Exactly three files, in any order, told apart by their first bytes and not by their names: the one
  that starts as a TIFF is the stack, the one that starts with `<` the TrackMate XML, the one that starts with `{`
  the `.aut`.

  | file | in this dataset |
  |---|---|
  | the TrackMate XML of a position | `Tracking Data/TrackMate format/<pos>.xml` |
  | the OrganoidTracker file of the same position | `Tracking Data/OrganoidTracker format/<pos>.aut` |
  | the stack of one time point | `Microscopy images/<pos>/<pos>t<NNN>c<C>.tif` |

  **Bind the stack with the url the raw is bound with**, so the label has the raw's grid. One label is one time
  point. A zip member (`<zip url>::<member>`) is read like a plain url; a glob url is expanded and must then
  stand for one file. Any other set of files raises, showing how each url starts and where the `.aut` is.
- **The time point is the stack's.** A stack is named `<pos>t<NNN>c<C>.tif`, and the spots marked are those of
  `<SpotsInFrame frame="NNN">`: OrganoidTracker numbers a time point by its file, so frame 1 is `t001` (measured,
  below). There is no param for it. A stack named otherwise is not read. The XML and the `.aut` must be named
  after the stack's position (`<pos>.xml`, `<pos>.aut`); files of two positions raise, since every position's
  spots fit every position's stack and nothing else would tell.
- **The document.** `<TrackMate>` holding `<Model spatialunits="pixel">` with `<AllSpots>`, one
  `<SpotsInFrame frame="n">` of `<Spot ID FRAME POSITION_X POSITION_Y POSITION_Z .../>` per time point, and
  `<Settings><ImageData width height nslices pixelwidth pixelheight voxeldepth .../>`. It is parsed as a stream:
  the spots of the one frame are kept, of the others their number and highest ID. `spatialunits` must be
  `pixel`: the positions then count pixels and planes. TrackMate's own files (calibrated units, frames from 0)
  are refused with what the document says; none was seen. `ImageData`'s `nslices`, `height` and `width` must be
  the stack's planes, rows and columns. A DOCTYPE, another root, a frame without a whole number or a spot of the
  frame without three plain numbers raises.
- **Where a spot is marked.**

  | the spot | on the stack |
  |---|---|
  | `POSITION_X` − offset x | column `x` |
  | `POSITION_Y` − offset y | row `y`, from the first stored row of a page |
  | `POSITION_Z` − offset z | plane `z`, the 0-based page |

  each rounded to the nearest whole number (`floor(v + 0.5)`: a voxel's centre is at its index).
- **The image offset, and why the `.aut` is read.** OrganoidTracker keeps, per time point, how far a stack is
  shifted against the positions (`image_offsets` in the `.aut`: `x`, `y`, `z`, `_time_point_number`; a time
  point not listed has none), and its TrackMate export writes the positions without it. Eight of the nine
  positions have no offsets. `nd799xy08` has x 190, y 120, z −3 for time points 116 to 326: as the XML writes
  them, its spots lie 190 columns, 120 rows and 3 planes off the nuclei there, and for time points 116 to 135
  every one of them is still inside the stack, so nothing but the `.aut` shows it. The snippet therefore needs
  the `.aut` for every label. It also checks that the `.aut` is the XML's own: its positions at the time point
  must be the frame's spots, number for number, and its `image_resolution` the `ImageData` calibration.
- **Values.** A marked voxel holds the spot's `ID` + 1. The IDs of a file count from 0 over all its frames (the
  background is 0, so the ID itself cannot be painted), which makes a label's ids a run such as 32..61 for
  frame 2. `TRACK_ID` is not painted: the export puts every edge of a position into one `<Track TRACK_ID="1">`,
  so it names nothing. To get from a label id k to the lineage, follow the `<Edge SPOT_SOURCE_ID
  SPOT_TARGET_ID>` of spot k − 1. Two spots that round to one voxel mark it once, with the lower id (none do in
  this dataset). `NAME` (the ID again), `POSITION_T`, `QUALITY` (−1), `RADIUS` (3) and `VISIBILITY` are not used.
- **`radius`, `radius_z`** (optional, default 0). With `radius: r` every voxel of the spot's plane within r
  pixels of its voxel is marked too, and with `radius_z: s` the mark reaches s planes up and down: the ellipsoid
  `(dy² + dx²) / r² + dz² / s² <= 1`, a disc when s is 0, a column when r is 0. A voxel in reach of several spots
  takes the nearest by that measure and the lower id of two equally near; each voxel is decided on its own, so a
  region reads as the same voxels of the whole array. A mark is the binding's choice, not the nucleus's extent,
  and the binding's `reasons` must say why.
- **Shape, dtype, voxel size.** `zyx`: tifffile's first series of the stack without its axes of length 1, which
  must be a z axis (tifffile's `Z`, or `Q`/`I` for pages that say nothing more), `Y` and `X`, as
  `tiff-zip-member-background-i679` shapes the same file. `uint16` while the file's highest ID + 1 fits (it
  does for all nine: at most 43655), `uint32` above. `voxel_size_nm` is the `.aut`'s `image_resolution`
  (`x_um`, `y_um`, `z_um`, which name their unit): 320, 320 and 2000 nm here. The stacks themselves state none.
- **Access and cost.** `plane`, and a read costs no bytes. `open_array` reads the XML (1.7 to 10 MB inflated)
  and the `.aut` (2.6 to 29 MB inflated) whole and the stack's header; in this zip all three are deflated
  members, so each is staged whole with `io.fetch` (a stack is 0.5 to 5 MB, and the raw's snippet stages the same
  member). `harness smoke` on the example binding fetched 9,222,819 bytes: the zip's directory, two stacks, the
  XML and the `.aut`. No pixel is decoded. `read`
  paints the region it is asked for from the spots held in memory.

## How the params are chosen

- `radius`, `radius_z`: leave them out unless a consumer needs more than the spot's voxel. Nothing in the files
  chooses them (`RADIUS="3"` is OrganoidTracker's constant for every spot). For a mark that is about round in
  space, use the voxel size the array reports: 2000 nm planes and 320 nm pixels make `radius: 6` with
  `radius_z: 1` about 2 µm each way.

Nothing else is chosen, and nothing needs `harness describe`: the time point comes from the stack's name, and
what does not fit is refused with an error that says what the files hold.

## What is refused

| the files | the error says |
|---|---|
| a frame without spots (the last time point of eight positions) | the frames that have spots, as runs (`1-193`) |
| a stack whose time point the document has no frame for | the document's frames and those with spots |
| a spot that rounds to a voxel outside the stack | how many of the frame's spots, the first one's ID and position, the offset used and the stack's planes, rows and columns |
| urls that are not one TIFF, one XML and one JSON file | the count of each, how every url starts, where the `.aut` is |
| an XML or `.aut` not named after the stack's position | the two names and the files that go with the stack |
| an `.aut` whose positions at the time point are not the frame's spots, or whose resolution is not `ImageData`'s | both counts and how many agree, or both sizes |
| `ImageData` of another grid than the stack | both grids |
| `spatialunits` other than `pixel` | the unit and the `ImageData` attributes |
| a stack not named `<pos>t<NNN>c<C>.tif`, or not zyx | the name wanted, or tifffile's axes, shape and page count |
| another XML, a DOCTYPE, a JSON file without `positions`, `image_resolution` and `image_offsets` | the root or the elements found, or the keys the file has |

## How the placement was checked

On the pixels of 20 `c1` stacks of the nine positions, read whole. The measure is the 3×3×3 mean of the raw at
the marked voxels, in standard deviations above the stack's mean; the nuclei carry H2B-mCherry, so a spot that is
placed right lies on a bright voxel.

**Which channel holds the nuclei.** `c1`: +4.65 sd at the spots of `nd478xy09` t001 and +5.28 at t100, against
+0.30 and +0.11 on `c2` of the same time points (`c2`'s mean is 105 of 255 with no structure at the spots: not a
nuclear stain). On `c1` of t001 of the other eight positions the spots are at +3.90 to +6.21.

**Axes, origin, frame** (`nd478xy09`, `c1`):

| | t001, 31 spots | t050, 35 | t100, 41 | t193, 36 |
|---|---|---|---|---|
| as this snippet reads it | **+4.65** | **+5.24** | **+5.28** | **+4.80** |
| `POSITION_X` as row, `_Y` as column | −0.32 | +0.15 | −0.14 | −0.25 |
| columns / rows / planes mirrored | −0.21 / +0.34 / +1.13 | +0.14 / +0.38 / +1.60 | −0.23 / +0.87 / +1.66 | +0.10 / +0.14 / +0.93 |
| one plane before / after | +4.35 / +4.51 | +4.31 / +5.17 | +4.69 / +4.83 | +4.21 / +4.45 |
| the spots of the frame before / after | none / +4.42 | +5.18 / +4.68 | +4.41 / +4.08 | +4.60 / none |
| the spots three frames before / after | none / +2.06 | +4.31 / +4.30 | +2.70 / +3.51 | +4.06 / none |
| random voxels of the box the spots span | +0.88 | +0.78 | +0.58 | +0.32 |

So x is the column and y the row, the planes count from 0 (one off either way is lower), and frame n is the
stack `tNNN` = n at the start, the middle and the end of the series. A nucleus is about 20 pixels across, so one
pixel off in a row or a column does not show in this measure (+4.63 to +4.68 at t001); the intensity-weighted
centroid of the raw in a window of 11×11 pixels on three planes around each spot is within 0.2 pixels of the
position in y and x (−0.17 to +0.08 over five stacks, standard errors 0.05 to 0.08), which is what a voxel centre
at its index gives.
`POSITION_Z` is a whole number for every spot of the nine files.

**The image offset** (`nd799xy08`, `c1`; offset x 190, y 120, z −3 from time point 116):

| | t001 | t115 | t116 | t136 | t250 | t325 |
|---|---|---|---|---|---|---|
| spots | 40 | 77 | 76 | 78 | 103 | 127 |
| as the XML writes them | +4.28 | +3.84 | −0.26 | −0.29 | −0.33 | −0.39 |
| … of them outside the stack | 0 | 0 | 0 | 1 | 27 | 64 |
| less the `.aut`'s offset (as this snippet reads it) | +4.28 | +3.84 | **+3.38** | **+3.89** | **+4.55** | **+3.86** |
| less x and y only, z as written | | | +1.78 | +1.82 | +2.15 | +1.89 |
| the offset added instead | | | all but 1 outside | all outside | all outside | all outside |

**Through the snippet.** For each of the 20 stacks the nonzero voxels of the whole array are exactly the frame's
spots at `(round(Z − oz), round(Y − oy), round(X − ox))` with the values ID + 1, computed separately from the
XML and the `.aut`. Regions (a plane, boxes, a reversed and stepped region, a single voxel, an empty slice,
negative indices) equal the same voxels of the whole array with and without radii; a disc of radius 5 has 81
voxels and the ellipsoid of radius 6 and radius_z 1 has 115. `harness smoke` on the example binding passes with
the label shape `[27, 512, 512]`, the raws' own.

**Every frame of the nine positions** was opened with this snippet on a blank stack of the position's shape
(read from the header of its t001 stack) named as that time point's file, and compared with the same separate
reading:

| position | grid | frames | open | spots | a frame | refused | offset |
|---|---|---|---|---|---|---|---|
| nd410xy01 | 32×512×512 | 194 | 194 | 18719 | 67 to 113 | 0 | none |
| nd410xy12 | 32×512×512 | 216 | 215 | 14010 | 38 to 76 | 1: frame 216 holds no spot | none |
| nd478xy09 | 27×512×512 | 194 | 193 | 7337 | 30 to 45 | 1: frame 194 | none |
| nd478xy13 | 27×512×512 | 160 | 159 | 11503 | 62 to 83 | 1: frame 160 | none |
| nd799xy01 | 30×512×512 | 325 | 324 | 43655 | 72 to 173 | 1: frame 325 | none |
| nd799xy04 | 30×512×512 | 325 | 324 | 40117 | 68 to 193 | 1: frame 325 | none |
| nd799xy06 | 30×512×512 | 326 | 325 | 30114 | 51 to 158 | 1: frame 326 | none |
| nd799xy08 | 30×512×512 | 326 | 325 | 26937 | 39 to 127 | 1: frame 326 | none for 1 to 115; x 190, y 120, z −3 for 116 to 325 |
| nd799xy16 | 30×512×512 | 326 | 325 | 35104 | 41 to 163 | 1: frame 326 | none |

2384 of the 2392 frames open, with 227,496 spots; each position has as many frames as it has `c1` stacks in the
zip. No two spots of a frame share a voxel, and no frame has a spot outside its stack once the offset is
subtracted. Opening one label of the largest position takes about a second (a 10 MB XML and a 29 MB `.aut`).

## Known limits

- **A point, not a shape.** One voxel a nucleus, or a mark of the binding's choosing; the tracks hold a centre and
  no outline.
- **The tracked nuclei.** 0 means "no tracked centre here" (31 spots in the first frame of `nd478xy09`). Whether
  every nucleus of a stack was tracked was not checked.
- **Ids are spot IDs.** A nucleus has another id in the next time point's label; its lineage is in the XML's
  edges, not in the labels.
- **One time point a label.** A series is one label per time point, each bound with its own stack; the XML and
  the `.aut` are fetched once a job (`io` caches them).
- **Only what OrganoidTracker exports**: `spatialunits="pixel"`, frames numbered as the files, stacks named
  `<pos>t<NNN>c<C>.tif`, and the position's `.aut` beside the XML. A TrackMate file from TrackMate itself needs
  another snippet.
- **The names carry the pairing.** That a document and a stack are of one position, and which frame a stack is,
  is read from the file names; the grid (`ImageData`) and the `.aut`'s positions are checked, the pixels are not.
