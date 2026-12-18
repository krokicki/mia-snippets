# mat5-mcos-ctimelapse-png-zip-i716

Reads a **cTimelapse** of the Swain-lab segmentation software (github.com/pswain/segmentation-software): a MATLAB
v5 MAT-file whose one variable is a class object (`timelapseTraps`). Its curated cell outlines become instance
ids on the grid of the PNG frames the object names, one z plane per time point (`zyx`, `uint32`). With `image`
the same planes are the PNG frames themselves, so a raw and a label entry of one binding share one choice of time
points.

Written for the Edinburgh DataShare deposit 2827 (Bakker et al., DISCO: budding yeast in microfluidic traps), a
single 10.68 GB zip.

## What is decoded

MATLAB saves a class object as an opaque reference in the variable and the object's properties in the file's
*subsystem* element (MCOS, the `FileWrapper__` cell array: an object table, then one cell per saved property
value, then the class defaults). The snippet parses the MAT-file, the subsystem and that table with numpy and
zlib (no scipy), and reads of the object:

| property | use |
| --- | --- |
| `cTimepoint(t).filename{c}`, `channelNames{c}` | the image file of time point `t` in channel `c` |
| `cTimepoint(t).trapLocations(k).xcenter/ycenter`, `cTrapSize.bb_width/bb_height` | the box of trap `k`: rows `round(ycenter) ± bb_height`, columns `round(xcenter) ± bb_width` (1-based) |
| `cTimepoint(t).trapInfo(k).cell(i).segmented` | cell `i`'s outline, a sparse logical image of the trap box |
| `cTimepoint(t).trapInfo(k).cellLabel(i)` | the cell's tracking label (unique within its trap) |
| `cTimepoint(t).trapInfo(k).cellsPresent` | whether the trap holds cells at `t` (an untouched time point holds a blank template) |
| `image_rotation`, `imSize` | the software works on the frame rotated by this angle; `imSize` is that grid |
| `trapsPresent` | false: one "trap" that is the whole frame |

A label plane is painted as the software fills a cell: each outline with its holes filled (`imfill(..., 'holes')`,
4-connected background), placed at its trap's box, clipped to the frame, larger cells first so that a bud is not
covered by its mother. The plane is then turned back by `image_rotation` (multiples of 90°: the software's grid is
`rot90(frame, angle / 90)`) onto the grid of the stored PNG. **id = trap × 10000 + cellLabel**, 0 background: a
cell keeps its id through time, and ids are unique in a plane.

Checked on the deposit by the image gradient along the label boundaries (relative to the frame's mean): the
phase-contrast frames 0 and 84 score 5.7 and 5.0 in this orientation and 2.4 to 3.9 in the other three that fit
the frame (`image_rotation` 90, frame 256×512, the software's grid 512×256); BF1 position 006 time point 49 scores
2.9 unrotated and under 1.0 rotated.

## urls

1. the `...cTimelapse.mat` (a zip member, or a plain url for labels);
2. optionally the deposit's curation object, `<set>/analysis_files/*_AreaCurationObject.mat` (class
   `experimentCompareObject`). Its `curatedtimepointTraps{position}` is a (time points × traps) logical matrix of
   the pairs a person curated. With it only those traps are painted and only those time points count as outlined.
   A `*TrackingCurationObject.mat` has no such matrix and is refused: it curates tracks, not outlines.

Whether a cTimelapse needs the curation object depends on what else it holds. In `PhaseContrast/curated_area`
only the 20 curated time points hold cells, so the object alone tells them. In `BF1`/`BF2` `curated_area` every
time point holds outlines (the segmentation the curators started from), and the curation object says which were
curated (BF1 position 006: 15 of 133 time points, all 11 traps of each).

## params

- `image` (default absent: labels). A channel name of the object, e.g. `Brightfield_002` or `c1`: the planes are
  that channel's frames, read as stored (grey 8 or 16 bit PNG) from the zip the MAT-file is a member of. The
  object names files by the depositor's local path; the snippet takes the file name and finds the one member of
  the zip with it (among several, the one in the cTimelapse's own set folder). To see the channels, give any
  name the object does not have (`image: '?'`): the error lists each channel with its first and last file and
  whether the zip holds it. Channels of the bright-field sets are focal planes (`Brightfield_001..003`) and
  fluorescence; the outlines hold for every bright-field plane of a time point.
- `timepoints` (default `all`): `all` is one plane per time point of the object (empty where nothing is
  outlined), which pairs with a raw array of all the frames in name order. `outlined` keeps the time points that
  carry outlines; a list (`[1, 85, 169]`, from 1) keeps those. Give the raw and the label entry the same value.
  Any other value (`timepoints: '?'`) raises with the number of time points and the ones that carry outlines.
- `position` (required with a curation object): which of the object's positions the cTimelapse is, from 1, in the
  order of the experiment's position folders (the `dirs` of the `cExperiment.mat` beside the cTimelapse; in BF1
  `str515_GFP_006` .. `str515_GFP_010`, so `str515_GFP_006` is 1). The
  error for a missing or wrong value lists each position's (time points, traps), and a matrix that does not fit
  the cTimelapse's time points and traps is refused.

None of these needs `harness describe`: every choice is listed by the snippet's own errors.

## The zip

The deposit's zip is over 4 GiB and was written without zip64 records, so its directory keeps every member
offset modulo 2^32 (the end record says the directory starts at 2,088,404,725; it starts at 10,678,339,317). A
zip reader that adds one correction to all offsets, as the harness's does, finds only the members of the last
4 GiB (PhaseContrast); the members before fail with `bad local header`. The snippet therefore opens the zip
itself with `io.open`, reads the directory from where the end record actually is, and unwraps the offsets in
directory order (a fall is a wrap). It accepts the result only if the unwrapped directory offset equals the
directory's real position, and checks every member it reads: local header signature, size and CRC-32. A zip with
zip64 records, or whose stated directory offset is right, is read through `io` as usual.

What it asks of the host, all through `io.open` of the zip: the end record and the directory (two requests,
about 6 MB for this deposit, in every job: `io` keeps range reads for the job only), then one request per member,
its local header and data in one read as `io`'s own member reads are (the local header's extra field is not the
directory's, so the read allows 1 KiB for it and reads again only if the header is longer still). A crop job of
8 crops over both example entries is 14 requests and 20.7 MB. The retry of a request the host drops or does not
answer is `io`'s; the snippet adds none.

## Limits

- Only the cells of the traps the software tracked are outlined; a bright-field frame shows more traps than
  that (BF1 position 006: 11 traps), and the cells of the others carry no label.
- An outline is kept in its trap's box, so a cell reaching out of the box is cut at the box edge.
- `image_rotation` that is no multiple of 90°, a non-empty `imScale`, and a channel with a non-zero `offset`
  (with `image`) raise: the outlines would not be on the stored frame's grid.
- `curated_tracking` cTimelapses decode the same way, but their outlines are the software's, with curated
  tracks; no curation matrix says which outlines a person checked.
- `voxel_size_nm` is `None`: the object's `pixelSize` (0.263 in the phase-contrast object, empty in BF1) is the
  class's default for the lab's microscope, not a calibration of the files.
- The MAT-file is parsed at `open_array` (1 to 2 MB zipped; 50 MB inflated for the phase-contrast object); pixel
  data is read at `read`, one PNG per plane.
