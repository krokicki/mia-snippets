# tgmm-xml-frames-tiff-stacks-track-points-tzyx-i1676

A label only. It reads a TGMM / F-TGMM tracking result (Tracking with Gaussian Mixture Models), which is one XML
document per time point named `GMEMfinalResult_frame####.xml`, and presents the whole series as ONE `tzyx` array of
instance points on the grid of the TIFF stacks that were tracked, one stack per time point. The voxel nearest a
nucleus's centroid holds the number of the nucleus's track; every other voxel is 0.

Written for `idr0146-mouse-heart-mesoderm-lightsheet` (IDR idr0146, Dominguez et al.): light-sheet time lapses of
mouse embryos with H2B-mCherry nuclei, one deflate-compressed ImageJ stack per time point and channel
(`t00000_s01.tif` ...), and the tracks as `XML_finalResult_lht.zip` (or `.tar.gz`) in the same folder.

It supersedes `tgmm-xml-points-tiff-stack-krokicki-126`, which read one document on one stack as one time point
(`zyx`, against SPEC §2 for a record with time), numbered the nuclei per document and refused a `scale` other
than `1 1 1`. Its files (IDR idr0051) are read by this snippet with `m_order: yxz`; see *Checked on idr0051*.

## What the urls are

The documents and the stacks, in any order. A file is told by its name (`.tif`/`.tiff`, `.xml`, `.zip`,
`.tar.gz`/`.tgz`/`.tar`); only a plain url whose name says nothing is told by its first four bytes.

| urls | read as |
|---|---|
| `<zip url>::GMEMfinalResult_frame*.xml` (a member glob), or member urls | those documents |
| `<zip url>` | every member named `...frame<n>.xml` |
| `<tar.gz url>` | every member named `...frame<n>.xml`, in any folder of the archive |
| plain `.xml` urls, or `<dir url>/::*.xml` | those documents |
| `<dir url>/::t*_s01.tif`, or `.tif` urls or zip members | the stacks: **the urls the raw is bound with** |

A tar has no member syntax in `io`, so the archive's own url is given and nothing is chosen in it.

## Frames: which document is which stack

- **A stack's number** is the one number in which the stacks' names differ: `t00007_s01.tif` is 7. It is not
  the last run of digits (`s01` is the channel) and not the place in the sorted names. The raw's reader
  (`tiff-zip-frames-hdf5-time-axis-i1254`) orders its frames by the same number, so frame i of the label is
  frame i of the raw when both are bound with the same stacks. Names that differ in more than one number (two
  channels in one glob, `t*.tif`) or in more than numbers are refused with the names. One stack alone has the
  number of its `t<n>` field.
- **A document's number** is the one its name ends in: `...frame0012.xml` is 12 (TGMM writes that name).
- **Frame n is the document `frame<n>` on the stack numbered n**: frame0000 is t00000 (measured below). Stacks
  and documents must be one to one. A stack without a document, or a document without a stack, is refused with
  both sets of numbers: a time point without a document is not known to be empty. Bind the stacks that have
  documents, and the raw with the same ones. A document with no element is an empty frame.

## Where a nucleus is marked

The centroid is the attribute `m`, three numbers. **`m` counts voxels of the stack, from 0**, each rounded to
the nearest (`floor(m + 0.5)`: a voxel's centre is at its index). The attribute `scale` (`1 1 4` in idr0146,
`1 1 1` in idr0051) is the ratio of the voxels' sizes along x, y and z, which TGMM uses for distances; it is not
a unit of `m` and is not applied (measured: with the third number divided by 4 the points miss the nuclei).

| `m_order` | first number | second | third |
|---|---|---|---|
| `xyz` (TGMM's own names) | column `x` | row `y` | plane `z`, the 0-based page |
| `yxz` | row `y` | column `x` | plane `z` |

TGMM calls the three `x y z`. On the stacks it tracked they are column, row, plane (`xyz`, idr0146). Where a
deposit's TIFFs were written with rows and columns exchanged against the tracked volumes they are row, column,
plane (`yxz`, idr0051). The files do not state which, so:

- where only one order puts every centroid of the series inside the stack, the snippet reads that one, and
  `m_order` is left out (7 of the 8 tracked series of idr0146: e.g. embryo1 side has 1004 columns and centroids
  up to a second number of 1231);
- where both do (square pages, or centroids that stay within the shorter side), the first read raises with
  the extent of the centroids, the stack's planes, rows and columns, and the two choices; the binding then sets
  `m_order`;
- where neither does, the documents are not of these stacks, and it raises with the same extents.

An element whose `m` is `-nan -nan -nan` (a mixture TGMM left without a fit; 0 to 380 a series in idr0146, at
most 1 in 2000) has no centroid: it is not marked, has no track, and is nobody's parent or child. `n_unplaced`
on the array counts them once the documents are read.

## Values: tracks

`uint32`. A marked voxel holds the nucleus's track, the same number in every frame the track runs through:

- `parent` is the `id` of an element of the document one frame before (`-1`: none); `id` is unique within a
  document (in idr0146 it is the element's place in the document, and `lineage` repeats it, so neither names a
  track by itself; in idr0051 ids have gaps). The snippet follows `parent` and does not read `lineage`;
- a nucleus is on its parent's track while it is that parent's only child;
- a nucleus begins a track when it has no parent (or its parent's id is not in the previous document), when its
  parent has two or more children (each daughter of a division begins a track; the mother's ends), and in the
  first frame bound or after a gap in the frame numbers;
- tracks are numbered from 1 in the order they begin: by frame, then by place in the document. Frame 0 of a
  series therefore holds 1..n in document order. `n_tracks` on the array is their count.

The numbers depend on the frames that are bound: bind a result whole to get its tracks whole. Two nuclei of a
frame that round to one voxel mark it once, with the lower track (none do in embryo1 side).

## Params

- **`m_order`** (`xyz` or `yxz`; optional). Leave it out. If the first read asks for it (both orders fit),
  take the order that another series of the same deposit decides by its bounds: the smoke error of a series
  bound without `m_order` names the order's evidence (the extents), and a series that opens without it has
  decided. Failing that, check on the pixels as *How the placement was checked* does: the nuclei are bright
  where the order is right. Say in `reasons` where it came from. For idr0146 embryo5 front (1746 rows by 1705
  columns, centroids up to 1645 and 1704) it is `xyz`, as the other seven series decide; for idr0051 `yxz`.
- **`radius`** (whole voxels, default 0). With `radius: r` every voxel within r voxels of a nucleus's voxel is
  marked with its track too: a ball 2r + 1 voxels across, cut at the stack's faces, a voxel in reach of several
  nuclei taking the nearest (the lower track of two equally near); each voxel is decided alone, so a region
  reads as the same voxels of the whole array. A ball is the binding's choice of mark, not the nucleus's extent
  (the fitted Gaussian, `W`, is not drawn), and it is counted in voxels, which are 4 times longer along z here.
  Nothing in the files chooses it; leave it out unless a consumer needs more than the centroid's voxel.

Neither needs `harness describe`: what does not fit is refused with what the files hold.

## Shape, voxel size, access and cost

- **Shape** `(stacks, planes, rows, columns)` from the first IFD of the first stack (the lowest number), as the
  raw's reader takes it: an ImageJ stack says `images=280` in its description, so no other IFD and no pixel is
  read, and a deflate-compressed stack is never decoded. A TIFF that is not ImageJ's is shaped as tifffile's
  first series without its axes of length 1 (which reads the IFD of every page, as the superseded snippet did).
  An ImageJ hyperstack with channels or frames, a colour page, or a file that is not zyx is refused. The other
  stacks are not opened: the raw's reader checks each against the first when it reads it.
- **Voxel size** from the same header: ImageJ's `unit` (`micron`, `microns`, `um`, `µm`, `nm`, `mm`) with
  X/YResolution and `spacing` (380.49 nm in y and x, 1521.96 nm in z for idr0146, the record's values); `None`
  where the header names no unit. The documents state none.
- **Opening** reads the zip's directory, an index page per directory glob, and one 1 MiB block of the first
  stack (1.1 to 1.5 MB), and checks the pairing by name. It reads no document; for a tar, whose members are
  not known until it is read, the pairing is checked at the first read.
- **The first read** takes every document and holds the points: the tracks need every frame up to the one
  read. Zip members that are most of their zip are taken as the whole zip (6.4 MB for embryo1 side, up to 60 MB;
  a few requests instead of one per member), otherwise each by range; a tar.gz is staged whole (42 and 69 MB)
  and read through once, nothing extracted to disk. Parsing takes 2 s (embryo1 side, 70,805 nuclei) to 20 s
  (embryo6 front, 774,172). After that a read paints its region from memory and costs no bytes: `access` is
  `plane`.
- Errors of the documents (an order that does not fit, an element that is not a nucleus) therefore come at the
  first read, which `harness smoke` makes.

## What is refused

| the files | the error says |
|---|---|
| stacks and documents not one to one | the stacks' numbers, the documents' frames, and which of each has no partner |
| stack names that differ in two numbers, or in more than numbers | the names; name one channel (`t*_s01.tif`) |
| two documents of one frame number | both urls |
| a document not named `...frame<n>.xml` | its name |
| centroids that fit the stack in both orders, without `m_order` | the centroids' extent, the stack's, and the two choices |
| centroids outside the stack (in the order given, or in both) | the same extents, and whether the other order fits |
| no element with a centroid in any document | that nothing was tracked |
| an element with `dims` other than 3, an `m` that is not three numbers, a `scale` that is not three positive numbers, an `id` or `parent` that is not a whole number, an `id` on two elements | the url, the element and the attribute |
| a file that is not XML, another root or other elements, a DOCTYPE or entity | how it starts, or the elements it holds |
| a zip or tar without such members; a file that is neither TIFF, zip nor gzip | the members, or the first bytes |
| an ImageJ hyperstack, a stack that is not zyx | its description, or tifffile's axes and shape |
| `t` that is not one index | the frames there are |

## How the placement was checked

On the pixels of embryo1 side (121 stacks of 280 planes, 1317 rows, 1004 columns), stacks t00000, t00060 and
t00120 read whole with the documents of the same number (359, 625 and 750 nuclei). The nuclei are H2B-mCherry,
so a centroid placed right lies on a bright voxel. The measure is the 3x3x3 mean of the raw at the marked
voxels, in standard deviations above the stack's mean.

| | t00000 | t00060 | t00120 |
|---|---|---|---|
| column, row, plane = `m` (`xyz`, as read) | **+11.03** | **+9.99** | **+9.07** |
| row, column, plane = `m` (`yxz`; 33, 58, 17 nuclei fall outside) | +1.05 | +1.54 | +1.35 |
| `xyz`, plane = third number / 4 (`scale` taken as a unit of m) | -0.17 | +0.48 | +0.74 |
| `xyz`, columns / rows / planes mirrored | +1.25 / +0.93 / +1.99 | +2.17 / +1.25 / +1.42 | +2.99 / +2.17 / +0.79 |
| `xyz`, one plane before / after | +10.62 / +10.64 | +9.58 / +9.52 | +8.68 / +8.75 |
| `xyz`, one row before / after | +10.97 / +10.93 | +9.95 / +9.93 | +9.02 / +9.04 |
| `xyz`, one column before / after | +10.97 / +10.99 | +9.96 / +9.94 | +9.04 / +9.05 |
| `xyz`, every number less 1 (counted from 1) | +10.38 | +9.42 | +8.54 |
| random voxels of the box the nuclei span | +0.31 | +0.29 | +0.37 |

One voxel off on any axis is lower than unshifted, equally in both directions, so the numbers count from 0; the
intensity-weighted centroid of the raw in a 7x7x7 window around each marked voxel is within 0.02 voxels of `m`
on every axis (standard errors 0.01 to 0.015), so a whole `m` is a voxel's centre.

**Frame and stack.** Stack t00000 at the nuclei of frame 0 is +11.03, at those of frames 1, 2 and 5 +8.85,
+6.68, +4.24. Stack t00060: frame 60 +9.99, frames 59 and 61 +8.84 and +9.10, frames 58 and 62 +7.46 and +7.78,
frames 55 and 65 +5.56 and +5.88. Stack t00120: frame 120 +9.07, frames 119, 118, 115 +8.62, +8.01, +7.10. The
numbering does not drift over the series.

**Through the snippet** (embryo1 side, the example binding's urls). The nonzero voxels of whole frames 0, 1, 2,
30, 60, 119 and 120 are exactly the documents' elements at `(round(m3), round(m2), round(m1))`; one value
stands for one track, followed independently from the documents (3576 tracks: 359 in frame 0, the rest begun
by nuclei without a parent or by divisions); regions (a box, a reversed and stepped plane, single voxels, an
empty slice, negative bounds) equal the same voxels of the whole frame, with and without a radius; a ball of
radius 3 in open space has 123 voxels. The raw of t00000 at the snippet's frame-0 voxels is +11.44 sd.

**Every tracked series of the deposit** was read whole through the snippet (documents and the first stack's
header):

| series | archive | shape | `m_order` | nuclei (a frame) | tracks | without centroid |
|---|---|---|---|---|---|---|
| embryo1 side | zip, 6.4 MB | 121 x 280 x 1317 x 1004 | decided `xyz` | 70,805 (359-750) | 3,576 | 0 |
| embryo2 side | zip, 19.9 MB | 121 x 279 x 1478 x 988 | decided `xyz` | 225,478 (987-2470) | 10,594 | 1 |
| embryo3 side | zip, 19.3 MB | 121 x 297 x 1441 x 1001 | decided `xyz` | 220,231 (1256-1977) | 11,323 | 77 |
| embryo4 side | zip, 28.5 MB | 121 x 519 x 1508 x 1682 | decided `xyz` | 315,372 (1878-3061) | 19,097 | 0 |
| embryo5 front | tar.gz, 42 MB | 121 x 341 x 1746 x 1705 | both fit: set `xyz` | 470,110 (1821-4469) | 24,635 | 52 |
| embryo6 front | tar.gz, 69 MB | 181 x 371 x 1891 x 2049 | decided `xyz` | 774,172 (3048-5438) | 40,776 | 380 |
| embryo7 front | zip, 60.1 MB | 151 x 341 x 2084 x 2009 | decided `xyz` | 688,143 (2942-5614) | 35,834 | 0 |
| embryo9 front | zip, 43.4 MB | 90 x 301 x 1621 x 2038 | decided `xyz` | 503,304 (4090-6381) | 31,611 | 0 |

Each has one document per stack of channel `s01` (frame0000 to the last), `dims="3"` and `scale="1 1 4"`. Only
embryo1 side was compared with pixels; the others were placed by their bounds.

### Checked on idr0051

Dataset_2 of IDR idr0051 (`GMEMfinalResult_frame0000.xml` ... at plain urls, OME-TIFF stacks
`..._t0000_reg_preview.ome.tif`, `scale="1 1 1"`), frames 0 to 2 with their three stacks: without `m_order` the
read is refused (pages of 426 by 427, both orders fit); with `m_order: yxz` the array is `tzyx (3, 264, 426,
427)` and frames 0 and 1 mark exactly the voxels the superseded snippet marks for the same document and stack.
Frame 0 has the same values too (1..134 in document order); frame 1's are tracks, not places in the document.
One document with one stack gives a series of one frame equal to the superseded snippet's `zyx` array.

## Known limits

- **Points, not shapes.** One voxel a nucleus (in a 256 x 256 crop of one plane there are few), or a ball of
  the binding's choosing. 0 means "no tracked centroid here", not "no nucleus".
- **Automatic tracks, as deposited.** The documents are TGMM's output; false divisions and broken links are in
  them, and each shows as a track that ends and tracks that begin. Tracks are split at divisions; the lineage
  tree (which track is whose daughter) stays in the documents.
- **Track numbers are of the frames bound**, not of the deposit: another choice of frames numbers differently.
- **Every document is read for any frame**, and held (about 28 bytes a nucleus).
- **The other stacks are trusted to have the first one's shape**, and the documents to be of these stacks:
  centroids outside the grid are refused, but tracks made on another grid that happens to hold them are not
  detected. The record says which view was tracked (side for embryos 1-4, front for 5-7 and 9).
- **A `.tar.gz` is taken whole**, and a tar holding two results (two members of one frame number) is refused.
- `m_order` was measured on one series of idr0146 and, by the superseded snippet, on two of idr0051. For
  another deposit whose bounds do not decide, check a frame on its pixels before trusting the labels.
