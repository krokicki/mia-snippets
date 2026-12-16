# ome-zarr2-http-grid-repeat-krokicki-374

Reads one resolution level of an OME-Zarr v2 image (NGFF `multiscales`, Zarr v2 arrays) stored as plain objects
under an HTTP(S) URL (public `s3://` included). What it adds to a plain level reader is `params.grid`: the level
is presented on the voxel grid of a level of **another** image whose voxels are as large as its own or a whole
number of times smaller, a different number on each axis if need be. Every stored voxel is shown that many
times, nearest neighbour; nothing is interpolated, mixed or dropped. A label kept on a coarser, anisotropic grid
than its raw (here z 32 / y 64 / x 64 nm against an isotropic EM pyramid) then pairs shape for shape with a
level of the raw. It never lists the store: chunk keys are computed from `.zarray`, so it works on a bucket
without a directory index.

It reads what `ome-zarr2-http-grid-krokicki-26` reads, which places a level only on a grid of its own voxel
size and at a whole-voxel shift. This one also takes a finer grid and a sub-voxel difference between the two
images' translations, both described under `grid`.

- **URL.** Exactly one: a level array's directory (`…/em/fibsem-uint16/s2`, trailing slash or not) or its
  `.zarray` object (`…/s2/.zarray`). Both open the same array. **Prefer the `.zarray` form in a binding**: it is
  an object that exists and has validators, while the directory URL answers 404 to a whole-file fetch. The array
  must sit directly inside its image group, whose `.zattrs` `multiscales` names it in `datasets[].path`.
- **Which level.** A URL that is not a level says what is there instead: for an image group, its levels
  (`…/nuc is an image group; bind one of its levels: ['s0', 's1', …]`); for a level that does not exist, the
  levels of the group above; for a CellMap annotation crop group, the class names its `.zattrs` lists, each an
  image group of its own.
- **Axes** come from `multiscales[].axes` (NGFF 0.4 objects or 0.3 names; a 5D image without `axes` is `tczyx`),
  in storage order, from `t c z y x` with `y` and `x` among them. The harness has no time axis: a `t` axis of
  length 1 is dropped, a longer one needs `params.t`.
- **Voxel size.** The level's `coordinateTransformations` `scale` (then the multiscale's own, if it has one),
  converted to nm by each spatial axis's `unit` (angstrom, nanometer, micrometer, millimeter, centimeter,
  meter). `None` when the level has no scale or a spatial axis has no unit from that list. With `grid` it is the
  grid level's: a voxel of the presented array is a voxel of the grid.
- **Storage.** `.zarray` must say `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array
  reports the native one), `order` `C` or `F`, no `filters`, and a `compressor` that is `null`, `zlib`, `gzip`,
  `blosc` or `zstd`. `dimension_separator` `.` (the default) and `/` are both read. Anything else raises at
  open, naming what was found. Of the `grid` level only the shape and the multiscales are used.
- **Missing chunks.** A chunk object the server answers **404** for was never written and reads as `fill_value`
  (`null` reads as 0), as in Zarr. Only 404 means that; any other status raises.
- **Reads.** `open_array` reads `.zarray` and the group's `.zattrs` (and the grid level's two, with `grid`).
  `read` works out which stored voxels its region shows, fetches the chunk objects under those, each whole, and
  decodes them; up to 128 MiB of decoded chunks are kept per array, so neighbouring planes of the same chunks
  cost nothing more. A region outside the array's extent on the grid costs no request.
- **Access.** `plane` when one y-x plane of the stored level lies in at most 64 chunk objects (which decode to
  at most 128 MiB) and one plane of the presented array is at most 256 MiB; otherwise `chunk`. Both arrays of
  the example are `plane`: 26 chunk objects under a plane each.

## Params

All optional; a binding gives a reason for each one it sets. None needs `harness describe`: a value that does
not fit raises an error that lists what the images have, and `harness smoke` shows it.

- `grid`: URL of a level array of another OME-Zarr v2 image, in either URL form; normally the raw level a label
  pairs with. The opened array then has the **grid level's shape and voxel size on the spatial axes** (its own
  `c` axis, if any, stays).

  **Whole factors.** On every spatial axis the array's scale must be `k` times the grid's, `k` a whole number
  from 1 (to 1 part in 10⁶; scales compared in nm by the axes' units, or in the file's unit when both images
  name the same unknown one). `k` may differ per axis. Each stored voxel is then `k` grid voxels long and is
  returned `k` times. A grid that is coarser than the array on any axis is refused: stored voxels would have to
  be left out or merged, and which is not the reader's to decide.

  **Placement and rounding.** A coordinate is read as the **centre** of a voxel: voxel `i` of a level covers
  `scale · (i − ½) + translation` up to `scale · (i + ½) + translation` (the level's
  `coordinateTransformations`, then the multiscale's, in the order listed). The array's first voxel therefore
  begins `b = (translation − grid translation) / grid scale − (k − 1) / 2` grid voxels after the grid's first
  voxel begins. `b` is rounded to the nearest whole number `shift` (a half goes up), and grid voxel `i` shows
  stored voxel `(i − shift) // k`. That is the stored voxel which holds the grid voxel's centre, so the rule is
  plain nearest neighbour; rounding moves the array by `(b − shift) / k` of one of its own voxels. Open raises
  when that is more than **a quarter of the array's voxel** on any axis. On a finer grid (`k ≥ 2`) it never is:
  half a grid voxel is at most a quarter of the array's. On an axis of the same scale (`k = 1`) it means that a
  level up to a quarter of a voxel off the grid is taken as on it, and one nearer to half a voxel off is refused
  as lying on another grid.

  **Outside the array.** Grid voxels before `shift` or from `shift + k · length` on read as `fill_value`; a part
  of the array that sticks out of the grid is cut off. Open raises when the array lies wholly outside the grid.

  **How to choose it:** give the url of the raw level the label is to pair with, the same one the raw entry has.
  If the pair does not fit, the error says on which axis and why, then lists **every pair of levels of the two
  images that fits**, with its repeats per axis, and every level's scale and translation. For the label `s0` of
  the example on the EM's `s3`:
  `axis z: …/nuc/s0 does not lie on params.grid …/em/fibsem-uint16/s3: its voxel is 32 nanometer long, the
  grid's 64, 0.5 grid voxels: not a whole number of them. … Levels that fit, as array level on grid levels
  (repeats on z x y x x): s0 on s0 (4x8x8), s1 (2x4x4), s2 (1x2x2); s1 on s0 (8x16x16), s1 (4x8x8), s2 (2x4x4),
  s3 (1x2x2); …`. Take a pair from that list, and bind the raw at the grid level chosen. Of the grid levels one
  array level fits, the coarsest (the last named, here `s2`) repeats the least; a finer one gives more raw
  detail and no more label detail. Use `grid` also for a label that already has its raw's shape, so the
  placement is checked instead of assumed.
- `t`: 0-based timepoint; the array then has no `t` axis. Needed when the image has more than one timepoint; the
  error names how many there are.
- `c`: 0-based channel; the array then has no `c` axis. An index out of range names the valid range.

## Known limits

- **The label is as coarse as it is stored.** Repeating adds no detail: on a grid `k` times finer, borders run
  in steps of `k` voxels (2 voxels of y and x in the example).
- **Voxel centres are assumed.** NGFF 0.4 does not say which point of a voxel a coordinate names. This snippet
  reads it as the centre, which is what the two images of the example do (each coarser level's translation
  moves by half the difference in voxel size: EM 0, 4, 12, 28 nm for 8, 16, 32, 64 nm). For a pair of images
  that mean the voxel's corner instead, the placement here is `(k − 1) / 2` grid voxels early, under half of
  one of the array's voxels; with `k = 1` the two readings agree.
- **A placement is as good as the two translations.** The rounding accepts what the metadata says, up to a
  quarter of the array's voxel, and cannot tell a real offset from a nominal one. In the example the label's
  translations (15 / 30 / 30 nm for 32 / 64 / 64 nm voxels) are what a pyramid over 2 / 4 / 4 nm voxels would
  have and the EM's what one over 8 nm voxels has, which is where the 3 and 2 nm between them come from.
- **Outside the array, "not annotated" reads as background.** Where the grid extends past the array (the last
  two z planes and x columns of the example's EM `s0`, which is 6178 and 6250 long against 4 × 1544 and
  8 × 781), the label reads `fill_value` (0). Nothing in the array tells that apart from background.
- **CellMap encodings are not interpreted.** A class array's `.zattrs` (`cellmap.annotation.annotation_type`:
  `instance_segmentation` or `semantic_segmentation`, with `absent` 0, `unknown` 255) is not read; values come
  back as stored. Whether a class is instance or semantic is for the binding's author to read there.
- **Only the `.zarray` is in the binding's `urls`.** The group's `.zattrs`, the chunk objects and the `grid`
  level are read through `io` (counted, host-checked, validators in `io.validators`) but are not prefetched, so
  an offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`) makes an
  unwritten chunk, and a URL that is no level, an error of that status instead.
- Each chunk object costs a HEAD and a GET and is read whole even for one row.
- Zarr v2 only: no `zarr.json` (v3), no shards, no consolidated metadata, no filters, no structured, string or
  object dtypes, no `lz4`/`bz2`/`lzma` compressors. Only `scale` and `translation` transformations are read
  (`identity` is skipped; a scale or translation given as a `path` leaves the level without a voxel size and
  `grid` then raises). No z plane or projection params; one array is one level, one url.

## Example

`examples/figshare-26513119-jrc-hela-h89-1-nuclei-fib-sem.yaml`: CellMap `jrc_hela-h89-1` on
`janelia-cosem-datasets.s3.amazonaws.com`.

- Raw `em/fibsem-uint16/s2`: `zyx` 1544×250×1562 uint16, 32 nm, translation 12 nm, zstd chunks of 128³.
- Label `labels/inference/segmentations/nuc/s0`: `zyx` 1544×125×781 uint8, z 32 / y 64 / x 64 nm, translation
  15 / 30 / 30 nm, zstd chunks of 64³, bound with `grid` = the raw. It opens as 1544×250×1562 at 32 nm: repeats
  1×2×2, shift 0 on every axis, rounded by 0.094 (z) and 0.031 (y, x) of a label voxel, that is 3 and 2 nm.
  On the EM's `s1` it opens as 3089×500×3125 (repeats 2×4×4) and on `s0` as 6178×1000×6250 (4×8×8), with the
  same shift and rounding; on `s3` and coarser it is refused with the list above.
- The label holds the ids 0, 1 and 2, one per nucleus (id 2 on z 0–200, id 1 on z 396–865 of `s0`; no 255), so
  the binding reads it as `instance`. The record's `{0, 1}` is a central crop.

Tested on that data with `harness smoke`, `harness crop --n 4`, `harness verify` and `harness preview`: on the
planes compared, the label on the `s2` grid equals the stored plane with every voxel repeated 2×2, and on the
`s1` grid 4×4 with two grid planes per stored plane and 0 past the label's end; in the overlays of the crops the
outline follows the nuclear envelope of the EM. zstd with `/` keys is the only storage met on real data. `zlib`,
`gzip`, `blosc`, uncompressed chunks, `.` keys, `F` order, big-endian and multi-byte dtypes, missing chunks, a
non-zero `fill_value`, repeats that differ per axis, arrays shifted on the grid and sticking out of it on either
side, the rounding and its limit, micrometre units, a multiscale-level transformation, `t` and `c` were checked
against arrays written by zarr-python over a local range server, each read compared with a reference built voxel
by voxel.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
