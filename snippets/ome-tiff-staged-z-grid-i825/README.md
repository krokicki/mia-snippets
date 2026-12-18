# ome-tiff-staged-z-grid-i825

Reads one single-channel OME-TIFF z stack at a plain URL, **staged whole with `io.fetch`**, and presents it
**on the z planes of another OME-TIFF** (`grid`, normally the raw it pairs with). For a label volume that covers
the same depth as its raw on other z planes. Exactly one URL per array, no glob, no zip member.

Why it exists: the four label volumes of Zenodo 6560910 (simulated FISH spots in *C. elegans*) are isotropic,
`SizeZ` 99 at `PhysicalSizeZ` 0.161616 µm, and their raws are `SizeZ` 80 at 0.2 µm; `SizeX`/`SizeY` 495 at
0.161616 µm in both. Both span 16 µm (99 x 0.161616 = 15.999984, 80 x 0.2 = 16). `ome-tiff-staged-i576` reads
either file, and smoke then refuses the pair: `label 0 zyx [99, 495, 495] does not match raw 0 zyx [80, 495,
495] outside c`.

- **z planes.** With `grid`, the array has the grid file's `SizeZ` planes. Plane `k` is the stored plane
  `floor((k + 0.5) * grid PhysicalSizeZ / own PhysicalSizeZ)`: the stored plane whose slab holds the centre of
  grid plane `k`, both stacks starting at the same face (nearest neighbour, computed exactly from the decimal
  text of both headers). For 99 planes on 80: stored planes 0, 1, 3, 4, 5, 6, 8, ... 97, 98; 19 stored planes
  are not presented. A grid finer than the file repeats stored planes. Stored values are never mixed or
  interpolated, so ids stay ids.
- **y and x** are untouched: the file's own rows and columns.
- **What it checks before it places anything** (open raises otherwise, quoting `SizeX/Y/Z` and
  `PhysicalSizeX/Y/Z` with units of both files): both files state all of them, in nm, µm or mm (µm when no unit
  is given); `SizeY` and `SizeX` are equal; and on each of z, y and x the two extents (size times pixel size)
  are less than half a pixel apart, half of the smaller of the two pixel sizes. It does not shift, crop, pad or
  scale in y and x, and it does not stretch a stack to a depth it does not have.
- **What it cannot check:** that plane 0 of both files is the same face of the sample. Neither OME-XML of this
  deposit gives plane positions. It is measured for the example below.
- **Voxel size**: z is the grid file's `PhysicalSizeZ`, y and x the file's own. Without `grid`, the file's own
  three.
- **Axes** `zyx`, dtype and values as stored (apart from `drop_values`), `access` `file`.
- **Staging.** `open_array` calls `io.fetch` for the grid file (only its OME-XML is read, from the staged
  copy) and for the file itself. The grid file is the one its own reader stages, so a job that opens the raw
  too fetches it once. A staging that fails **in transit** (a dropped or cut connection, a timeout, a 5xx, a
  429) is repeated after 15 s, 60 s and 120 s; any other failure (the byte cap, a host that is not allowed, a
  404) is raised at once. Range reads are not tried: `tifffile` on a range-read stream of these files reported
  `corrupted tag list` and `OME series contains index out of range` (issue 825).
- **Reads.** Only the pages a read's `z` selects are touched, each once per read, and of a page stored in
  strips only the strips that hold the rows asked for are decoded (these files: 495 strips of one row a page,
  uncompressed); columns are cut after decoding. A tiled page is decoded whole.

## Params

- `grid` (str, optional): the plain url of the OME-TIFF whose z planes the array is presented on. **How it is
  chosen:** it is the url of the raw the label pairs with, as the binding's `raw` entry gives it. It is needed
  when smoke reports a label's z size against its raw's; whether the two files fit is decided by the snippet
  from their headers, and a pair that does not fit raises with both files' sizes (here two test files of
  40x50 pixels, the grid one plane short):

  ```
  ValueError: the two files do not cover the same extent in z: 16000 nm and 15800 nm, 199.984 nm apart, half a
  pixel or more; ome-tiff-staged-z-grid-i825 places planes of two stacks that span one depth on one y and x
  grid: <url> states SizeZ '99', SizeY '40', SizeX '50', SizeC '1', SizeT '1', PhysicalSizeZ '0.161616',
  PhysicalSizeZUnit 'µm', PhysicalSizeY '0.161616', PhysicalSizeYUnit 'µm', PhysicalSizeX '0.161616',
  PhysicalSizeXUnit 'µm'; params.grid <grid url> states SizeZ '79', SizeY '40', SizeX '50', SizeC '1', SizeT
  '1', PhysicalSizeZ '0.2', PhysicalSizeZUnit 'µm', PhysicalSizeY '0.161616', PhysicalSizeYUnit 'µm',
  PhysicalSizeX '0.161616', PhysicalSizeXUnit 'µm'
  ```

  Absent: the file's own planes, as stored.
- `drop_values` (list of integers, optional): stored values read as 0; every other value is returned as
  stored. For a value that is no object of the label's class, such as the one id a simulation gives the whole
  body its labelled spots lie in. **How it is chosen:** from the record, where it says what a value is, or from
  this snippet's own error. An empty list, an entry that is not an integer of the file's dtype, `0`, or a value
  that is on none of 5 stored planes spread through the stack raises with the values counted on those planes,
  most pixels first, so an open with `drop_values: []` (through `harness smoke`, costing the staging of the
  file) shows what the file holds:

  ```
  ValueError: <url>: params.drop_values [] is empty. It lists stored values that are no object of the label's
  class, e.g. [1], and they are read as 0. The file's values on stored planes [0, 24, 49, 74, 98] of 99 (495x495
  pixels each), most pixels first:
    0: 1079184 pixels
    1: 145451 pixels
    2: 5 pixels
    7: 5 pixels
    ...
    ... and 168 more values from 14 to 1501, each on at most 5 pixels
  ```

  A value on a large share of the pixels, beside ids of a few pixels each, is a body or a background, not an
  instance. Integer files only. `harness describe` is not needed for either param.

## What it refuses, at open, with what the file has in the message

- a TIFF without OME-XML, as the file or as `grid`, and a file whose OME-XML tifffile does not read as an image
  held in this file;
- a file that is not a z stack of one channel with one grey page per plane (tifffile series 0 axes `ZYX`):
  channels, time points, RGB pages, a single plane. `ome-tiff-staged-i576` reads those, as stored. The `grid`
  file may have channels: only its `Pixels` sizes are read;
- a series of which some planes have no page in this file, and OME-XML whose first Image is not series 0;
- with `grid`: the cases under "What it checks" above;
- a zip member or a glob url (also as `grid`), or more than one url: the grid file is a param, not a second url.

## Known limits

- **Nearest neighbour thins small objects.** A label plane that is not presented is lost. The spots of the
  example are 7 voxels, a centre voxel and its 6 neighbours, 3 planes deep: on the raw's planes 40-43% of them
  keep all 7 voxels, 37-40% keep 6 (one end voxel lost) and 18-20% keep only their two end voxels, 1 pixel in
  each of two adjacent planes, because the plane with their centre and its 4 in-plane neighbours falls between
  two raw planes (counted on the four files). Every id is still present. A reader that kept each object's centre would have to merge stored planes,
  which this one does not do.
- Both stacks are assumed to start at the same face; a label stack flipped or shifted in z against its raw
  passes the checks. Measure it, as below.
- Both files are fetched whole in `open_array` (here 40 + 49 MB a pair) against the job's byte cap; opening a
  label alone still costs its raw. Up to four stagings, at most 195 s of waiting between them, per file.
- `drop_values` is checked on 5 planes only: a value that occurs, but on none of them, is refused. It is meant
  for values that cover much of the volume.
- Only the first image (series 0) of a file is read. Pixel sizes in units other than nm, µm and mm count as
  not stated.

## Example

`examples/zenodo-6560910-lmrg-simulated-fish-confocal.yaml`: Zenodo 6560910, LMRG image analysis study, four
simulated confocal FISH volumes `celegans_dyn-{10,90}_ceff-{0,90}_final.ics.ome.tiff` (raw, read with
`ome-tiff-staged-i576`) and their `..._label.ics.ome.tiff` (this snippet, `grid` = its raw, `drop_values: [1]`).
All eight files are classic little-endian TIFFs written by Bio-Formats 5.8.2, uncompressed, 495 one-row strips
a page, the OME-XML in page 0.

`harness smoke` on it, cold cache, from `zenodo.org` through the job's proxy, 4 min 23 s:

```
{"ok": true, "shapes": {"raw": [[80, 495, 495], [80, 495, 495], [80, 495, 495], [80, 495, 495]],
 "labels": [[80, 495, 495], [80, 495, 495], [80, 495, 495], [80, 495, 495]]}, "warnings": [], "errors": [],
 "bytes_fetched": 358026070}
```

Measured on the eight staged files, the labels through this snippet (0 bytes more). Each label file holds 99
pages and exactly the values 0..1501:

| pair | voxels holding 0 / 1 / 2..1501 | on the raw's 80 planes | raw peak against label centre |
|---|---|---|---|
| dyn-10_ceff-0 | 86.56% / 13.40% / 0.043% | 1500 of 1500 ids | median 23 nm, 76% within 100 nm (flipped: 3%) |
| dyn-10_ceff-90 | 86.73% / 13.23% / 0.043% | 1500 of 1500 ids | median 31 nm, 71% within 100 nm (flipped: 3%) |
| dyn-90_ceff-0 | 89.94% / 10.02% / 0.043% | 1500 of 1500 ids | median 31 nm, 76% within 100 nm (flipped: 2%) |
| dyn-90_ceff-90 | 89.24% / 10.72% / 0.043% | 1500 of 1500 ids | median 24 nm, 78% within 100 nm (flipped: 1%) |

- **The array equals the file.** Without params the array is `zyx [99, 495, 495]` and equals what `tifffile`
  decodes; with `grid` it is `[80, 495, 495]`, 200 nm in z, and equals stored planes
  `int((k + 0.5) * 0.2 / 0.161616)`; with `drop_values: [1]` the same with 1 as 0. 40 random 256x256 boxes 1 to
  9 planes deep, and a strided, reversed read, equal the same cut of the whole array, for each of the four
  labels. A 256x256 patch reads in 1 ms.
- **The z placement** (last column): for 400 spots of each pair, the depth of the raw's brightest plane in the
  3x3 column at the spot's centre, against the centre depth of the stored label, both measured from plane 0 with
  each file's own `PhysicalSizeZ`; over the brighter half of the spots. The two stacks start at the same face
  and are not flipped. On the presented planes, the raw's brightest plane is a plane the id is drawn on for
  88-92% of those spots.
- **Value 1 is the worm body, not a spot.** Every id from 2 to 1501 covers exactly 7 voxels in all four
  files; value 1 covers 10.0-13.4% of the volume; 99.87-100% of the voxels next to a spot hold 1; and the raw's
  mean under 1 is above its mean under 0 (5616 against 5101 in the dyn-10 pairs, 9763-9791 against 5109-5110 in
  dyn-90; 7607-7651 and 27421-27767 under the spots). The deposit does not document the values; the binding
  drops 1 because its label is `spot-instance`. Leave `drop_values` out to keep the body as id 1.
- `harness describe --binding`: every id is one connected component on each measured plane of the four labels
  (26-97 ids a plane at z 8, 24, 40 and 56; none at z 72).
- `harness crop --n 4` wrote four crops (planes 18, 26, 45 and 51 of `dyn-10_ceff-90`), after rejecting two
  boxes without a label; the overlays show the spot marks inside the brighter band of the worm. `harness
  verify` found the PNGs, boxes and checksums in order, its one error, `crop.json has no licence`, being the
  test record's (the issue's Record block carries no licence).

Tested besides, through the real loader and `IO` over the harness's local range server (24 tests, not part of
the PR, which may add one directory), on files written with `tifffile` as OME-TIFF: 99 planes on 80 against a
map computed independently, read back over int, slice, strided, reversed and empty selections; no `grid`; an
equal grid (identity); a coarser file on a finer grid (10 planes of 0.5 µm on 25 of 0.2 µm, planes repeated);
a grid file in nm, and one with channels; depths 200 nm apart refused and 38 nm apart accepted; another
`SizeX`, another `PhysicalSizeX` and a missing `PhysicalSizeZ` refused, each with both files' sizes in the
message; `drop_values` with one value, two, a bare integer, and each refused form with the counted values in
its message; uncompressed, deflate, LZW with predictor, strips of 1, 7 and 10 rows, tiled, big-endian and
BigTIFF files; that a read of rows 12-30 decodes strips 1 to 3 of that page only; the refusals above; a second
open fetches 0 bytes; a staging that fails with 503 opens after a wait of 15 s, a 404 and `BudgetExceeded` are
raised at once.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
