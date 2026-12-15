# dragonfly-ors-roi-i448

Reads one Dragonfly (Object Research Systems) `.ORSObject` file that holds one volume ROI, a
`CxvVolume_ROI`: a binary region of interest on a voxel grid. It returns a `zyx` uint8 mask, 1 inside the ROI
and 0 outside, over range requests through `io.open` (any URL `io` can open). Exactly one URL per array; a
dataset with one file per structure binds one label per file.

The format is not published. What follows is the layout of the nine ROI files of
`figshare-24033777-anaeramoeba-flamelloides-fib-sem` (written by Dragonfly 2022.2.0.1399), worked out from
their bytes and checked against the raw volume they annotate. Nothing here comes from Dragonfly or its
documentation.

## The file

All integers are little-endian.

| offset | size | content |
|---|---|---|
| 0 | 4 | `ORSD` |
| 4 | 8 | u64: offset of the XML document that ends the file |
| 12 | 8 | u64: `P`, the length of the property block |
| 20 | `P` | properties: NUL-terminated UTF-16BE strings, key then value (registration steps, widget values). Not used |
| 20 + `P` | 8 + n | u64 byte length, then the **32-bit runs**: pairs `(u32 first, u32 last)` |
| after it | 8 + n | u64 byte length, then the **64-bit runs**: pairs `(u64 first, u64 last)`. Absent when the 32-bit runs end at the XML |
| XML offset | to the end | `<XVision_Objects>` holding one `<CxvVolume_ROI>` |

A run is a stretch of voxels inside the ROI, first and last included, as linear indices
`i + ni * (j + nj * k)`: `i` counts along the box's `direction0`, `j` along `direction1`, `k` along
`direction2`. Runs are sorted and never touch or overlap. Indices below 2^32 are in the 32-bit block and the
rest in the 64-bit block (the figshare grid has 5.69e9 voxels; the nucleus ends below 2^32 and its file has no
64-bit block).

From the XML the snippet takes:

- `title`: the ROI's name;
- `orientationBox`: `direction{0,1,2}Spacing` in metres and `direction{0,1,2}Size` (size / spacing = the
  number of voxels `ni, nj, nk`), and the unit vectors `direction0..2` that say where the grid's axes point in
  Dragonfly's world;
- `TSize` (must be 1) and `RecordOffset` (must be `20 + P`).

A file whose XML holds anything but one `CxvVolume_ROI` (image data, a multi-ROI, several objects) is refused
with the object classes it holds. The last run of the file must lie on the grid, or the file is refused.

## What it returns

- **`axes`** `zyx`, **`dtype`** uint8 with values 0 and 1, one ROI per file: `segmentation_type: binary`.
- **`access`** `plane`. The runs of rows `j0..j1` of one plane `k` are one stretch of each block. A read finds
  it by bisection (single values probed until the range is 4096 runs, then one read) and fetches those runs
  as one range; a z slice reads plane by plane. A plane of the figshare files is 4 to 83 kB of runs on
  average. The bisection's probes land in different 1 MiB blocks of `io`'s cache until the range is narrow,
  so a first read costs a few MiB of a large file; `harness smoke` of the example (the raw and all nine
  ROIs, 374 MB of ROI files) fetched 82.6 MB. Nothing is fetched whole.
- **`voxel_size_nm`** from the box spacing (metres × 1e9), each on the axis it ends up on.
- **`title`** and **`grid`** as attributes of the array, for a person looking at it.

## Params

- **`frame`** (optional; `box` or `stored`, default `box`). How the stored grid becomes `zyx`.
  - `box`: each stored direction is put on the world axis its vector points along, reversed where the leading
    component is negative. For the figshare files `direction0 = (-0.005, -1.000, 0)` and
    `direction1 = (1.000, -0.005, 0)`, so `y = ni - 1 - i`, `x = j`, `z = k`: stored 1568 x 2040 x 1780
    (i, j, k) comes back as zyx 1780 x 1568 x 2040. Only the axis and the sign are used. The lean of the box (0.31°
    here) and its origin are not applied: the mask is the stored voxels, permuted and mirrored, never
    resampled. Refused when a direction is more than 5° from an axis or `direction2` is not along z; the error
    gives the vectors and what `stored` would return.
  - `stored`: `x = direction0`, `y = direction1`, `z = direction2`, nothing reversed.

  How to choose without any other tool: leave it absent. If smoke then says the label's shape differs from the
  raw's, or an overlay shows the mask turned against the image, try `stored`. If neither frame gives the raw's
  shape, the ROI is on another grid than the raw and cannot be bound to it.
- **`title`** (optional). The ROI's title, compared exactly with the file's. It changes nothing that is read.
  It makes a binding say which structure each URL holds, and a wrong one raises
  `title 'X' is not this file's: it holds one ROI titled '...' (ni x nj x nk voxels ...)`, which is how to
  ask a file what it is.

## Why frame `box` is the image's grid (figshare 24033777)

The files do not name the image they were drawn on, so this was measured against `8640_2.mrc`
(1780 x 1568 x 2040 zyx, as `mrc-http-3` returns it) on planes z = 100, 300, 600, 900, 1179, 1500, 1679:

- Of the four in-plane orientations with the raw's shape, only `y = ni - 1 - i, x = j` puts the nucleus ROI
  on the nucleus (z = 300, 600, 900): mean grey 37 to 39 inside against 92 to 95 outside; the other three give
  48 to 141 inside.
- z is not reversed: the `Symbiont_membranes` ROI lies on dark membrane with `z = k` (mean grey under the mask
  38 to 56 on the seven planes, `Plasma_membrane` 71 to 85, plane means about 90 to 112) and not with
  `z = nk - 1 - k` (53 to 94).
- The grid is the image's, voxel for voxel. Shifting each of those two masks by up to ±14 voxels in y and x,
  the darkest position over a whole plane is the unshifted one on 10 of the 14 plane and ROI pairs and at most
  2 voxels away on the rest. By quadrant, 39 of the 44 quadrants that hold mask are darkest within one voxel of
  the unshifted position; the other five are three quadrants of z = 300 (2 to 8 voxels, mostly in x) and two
  quadrants with under 1,000 mask pixels. A lean of 0.31° about the centre would move opposite corners about
  10 voxels apart, in opposite directions on every plane; nothing like that is there, so the lean in the box
  is not in the voxels. On z = 300 both masks fit the raw best 2 voxels along x; why that plane differs is
  not known, and the reader returns the voxels as stored.
- `230718_Whole_cell_volume` has a box without the lean and with an origin 4 to 7 voxels from the others'; its
  outline overlaps the `Plasma_membrane` ROI as well unshifted as at any shift, to within 6 % (best at 0 to 2
  voxels on z = 100, 600, 1179, 1679).

## The nine files

| figshare file id | file name | title in the file | voxels in the ROI | share of the grid | planes z |
|---|---|---|---|---|---|
| 42144387 | 230718_Whole_cell_volume.ORSObject | `230718_Whole_cell_volume ROI 2` | 4,318,856,875 | 75.9 % | 0..1779 |
| 42144390 | granuels.ORSObject | `granuels` | 233,195,606 | 4.10 % | 0..1779 |
| 42144393 | hydrogenosomes_clean.ORSObject | `hydrogenosomes_clean` | 209,282,399 | 3.68 % | 215..1779 |
| 42144396 | Microtubules.ORSObject | `Microtubules` | 5,232,011 | 0.09 % | 0..1779 |
| 42144399 | Nucleus.ORSObject | `Nucleus (Copied) (Copied)` | 120,919,066 | 2.12 % | 162..975 |
| 42144402 | other_prokaryotes.ORSObject | `other_prokaryotes` | 52,158,991 | 0.92 % | 219..1779 |
| 42144405 | Plasma_membrane.ORSObject | `Plasma_membrane` | 39,197,106 | 0.69 % | 0..1779 |
| 42144408 | Symbiont_clean.ORSObject | `Symbiont_clean` | 343,509,303 | 6.03 % | 51..1779 |
| 42144411 | Symbiont_membranes.ORSObject | `Symbiont_membranes` | 82,871,636 | 1.46 % | 47..1779 |

File names are those of the download's `Content-Disposition`. All nine are one `CxvVolume_ROI` on the same
1568 x 2040 x 1780 grid; `230718_Whole_cell_volume` is a ROI too, not image data. The ROIs overlap (the whole
cell holds the others; a symbiont holds its granules), so they are nine binary labels, not one label image.

## Known limits

- Only a file of one `CxvVolume_ROI`. Dragonfly's image channels, multi-ROIs, meshes and sessions are refused.
- The layout is inferred from nine files of one Dragonfly version. A file that departs from it is refused
  where the snippet can tell (magic, block lengths, XML, grid, unsorted or overlapping runs in what a read
  fetches); it is not known how other versions write a ROI.
- Voxel size is the box's, as Dragonfly held it: 67.44 x 67.44 x 70 nm for the figshare files. The raw MRC
  header says 6.744 x 6.744 x 70 nm and the record 6.7 x 6.7 x 7 nm, so the ROI's box is the record's scale
  times ten on every axis. The snippet reports what its file says and has no param to change it.
- `frame: box` uses the box only to permute and mirror axes. A ROI that really is rotated or shifted against
  its image by less than 5° is returned unrotated; the box's origin is never used. Whether a mask sits on a
  raw is the binding's to show, as above.
- Planes are found through `direction2` only: a box whose `direction2` is not the world's z is read with
  `frame: stored` or not at all.

## Example

`examples/figshare-24033777-anaeramoeba-flamelloides-fib-sem.yaml`: the raw `8640_2.mrc` through `mrc-http-3`
and the nine ROI files as nine binary labels paired with it, each with its `title`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
