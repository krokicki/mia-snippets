# ome-zarr2-http-grid-i363

Reads one resolution level of an OME-Zarr v2 image stored as plain objects under an HTTP(S) URL (public `s3://`
included), as `ome-zarr2-http` does, and adds `params.grid`: an array that is an offset crop of another image (a
label block inside its raw, placed only by OME-NGFF `coordinateTransformations`) is presented on that other
array's voxel grid, so the two pair shape for shape. Axes, voxel size and position come from the NGFF
`multiscales` of each image group. It never lists the store.

- **URL.** Exactly one: a level array's directory (`…/em/fibsem-uint8/s2`) or its `.zarray` object
  (`…/s2/.zarray`). **Prefer the `.zarray` form in a binding**: it is an object with validators, the directory
  URL is not. The group must be the directory directly above the array, and its `.zattrs` `multiscales` must
  list the array's directory name as a dataset `path`. A URL that is the image group itself, or a directory the
  group does not list, raises with **the group's level names**, so a level is chosen from the error.
- **Axes.** From the multiscale's `axes` (NGFF 0.4 objects or 0.3 names), in storage order; names must be
  distinct letters of `t c z y x` and include `y` and `x`. A multiscale without `axes` (NGFF 0.1/0.2) is read
  as `tczyx` when the array has rank 5. The harness has no time axis: a `t` axis of length 1 is dropped, a
  longer one needs `params.t`.
- **Voxel size and position.** Index → world is the level's `coordinateTransformations` in the order written,
  followed by the multiscale's own (NGFF 0.4): `scale` multiplies, `translation` adds, `identity` does nothing,
  and a level without a translation starts at 0. Both are converted to nm by each spatial axis's `unit`
  (`angstrom`, `nanometer`, `micrometer`, `millimeter`, `centimeter`, `meter`). The voxel size is `None` when a
  scale is missing, unreadable or not positive, or a spatial axis has no unit from that list. The position is
  used only by `grid`.
- **`.zarray`.** `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array reports the
  native one), `order` `C` or `F`, no `filters`, `compressor` `null`, `blosc`, `zlib`, `gzip` or `zstd`,
  `dimension_separator` `/` or `.`. Anything else raises at open.
- **Reads.** `open_array` reads `.zarray` and the group's `.zattrs` (of both arrays, with `grid`) and no chunk.
  `read` fetches the chunk objects under the part of its region that lies inside the stored array, each whole,
  and keeps up to 256 MiB of decoded chunks per array. A chunk the server answers **404** for was never written
  and reads as `fill_value`. **A read that lies wholly outside a placed array's extent makes no request.**
- **Access.** `plane` when one chunk spans the whole yx plane, as in `ome-zarr2-http`, and also for an array
  placed with `grid` whose own yx plane holds at most 2²⁰ voxels (1024×1024); else `chunk`. The second case is a
  choice, made for labels: a whole plane of the presented array costs only the chunks under the array's own
  plane (25 small objects for a 300×300 block of 64³ chunks, the rest is `fill_value` at no request), and the
  harness searches a `plane` label's plane for annotations when it aims a crop, where for a `chunk` label it
  tests only the box it drew. A block that covers a few thousandths of its raw is practically never under a
  drawn box.

## Params

All optional; give a reason in the binding for each one set.

- `grid`: URL of another OME-Zarr v2 level array, in either URL form; for a label, **the level of its raw that
  has the label's voxel size**. The opened array then has the grid array's shape on every spatial axis. Its
  voxel 0 sits at index `(translation − grid translation) / scale` per spatial axis; inside its own extent it
  returns its stored voxels, everywhere else its `fill_value`, and a part that sticks out of the grid is not
  reachable. Required of the two arrays, checked at open:
  - the same spatial axes (matched by name, `t` and `c` take no part; a `c` axis keeps its own length);
  - a readable scale and translation and a known length unit on every spatial axis;
  - equal voxel sizes (to 10⁻⁶ relative). **Otherwise the error lists every level of the grid's image with its
    scale and translation and names the level that has the array's voxel size**: that is how the level is
    chosen, with no other tool. Binding the raw's full-resolution level as `grid` and reading the error is enough;
  - a shift that is a whole number of voxels (to 10⁻³ voxel); otherwise the error gives the fractional index and
    both arrays' scales and translations. Take the grid level's own translation into account when checking by
    hand: a downsampled level usually carries one (here s2 starts at 12 nm, not 0);
  - an overlap: an array that lies wholly outside the grid raises.

  Use it also for a label that already has the raw's shape, so that the translations are checked instead of
  assumed (the shift is then 0).
- `t`: 0-based timepoint; the array then has no `t` axis. Required when the array has more than one timepoint
  (the error gives the range), an error when it has no `t` axis.
- `c`: 0-based channel; the array then has no `c` axis. Without it the `c` axis stays. The error gives the
  range.

`ome-zarr2-http`'s `z` and `z_project` are not here: use that snippet for a 2D label on a plane or a projection
of a 3D raw.

## Known limits

- **Outside a placed block, "not annotated" reads as background.** With `grid`, a label that covers only a block
  of its raw returns `fill_value` (0) for the rest of the raw's grid. A crop drawn there, or one that only
  partly overlaps the block, has an empty or cut label although the raw shows the structure; nothing in the
  array tells "absent" from "not annotated". The CellMap `.zattrs` of the example's label even have a code for
  it (`unknown: 255`), which this reader does not write: it returns stored values and `fill_value` only. In the
  example the block is 300³ of 4508×3593×4541, 0.04 % of the raw. `harness crop --n 4` on it gave two crops aimed
  at a nucleus outline and two drawn anywhere with empty labels, one of which (z 3539, y 2437, x 3262) holds the corner of a nucleus. The label is
  valid only inside its block; keeping samples to it is the plan's work (the `labelled` filter of
  `harness stage`), not this reader's.
- `grid` works on any array, a raw included (the raw is then presented with the label block's shape), but the
  planes and boxes the harness records are then indices on the label's grid, not the raw's own.
- **Only `.zarray` is in the binding's `urls`.** The groups' `.zattrs`, the chunk objects and the `grid` array's
  metadata are read through `io` (counted, host-checked, validators recorded) but not prefetched by
  `harness fetch`, so an offline re-stage from the cache cannot reach them.
- The two arrays must have the same voxel size: nothing is resampled. A label at 4× the raw's voxel size pairs
  with the raw's level at that size, not with its full resolution.
- Rotations, affines and `coordinateTransformations` given by `path` are not read (`grid` then raises); the
  axes of the two images are assumed to point the same way, as their names say.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error.
- Each chunk object is read whole (a HEAD and a GET), even for one row.
- Zarr v2 only (no `zarr.json`, shards or consolidated metadata), no filters, no `lz4`/`bz2`/`lzma` compressors
  outside blosc, no pyramid (one level per array), no plates or wells, and the group must be the array's parent
  directory. `omero` channel names are not read.

## Example

`examples/figshare-24051189-jrc-mus-liver-3-fib-sem.yaml`: jrc_mus-liver-3 on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw: `em/fibsem-uint8/s2`, `zyx` 4508×3593×4541 uint8, zstd chunks of
64×128×128, 32 nm, multiscales translation [12, 12, 12] nm. Label: `labels/groundtruth/crop473/nuc/s0`, 300³
uint8, zstd chunks of 64³, 32 nm, translation [74764, 57420, 65964] nm, bound with `grid` = the raw level. The
shift is (74764 − 12, 57420 − 12, 65964 − 12) / 32 = **(2336, 1794, 2061)**, whole only because the grid
level's own 12 nm is subtracted. The label opens as `zyx` 4508×3593×4541, `plane`.

Tested on that data, the raw opened first and the label after it:

- `harness smoke`: ok, both arrays 4508×3593×4541, no warnings.
- The placed label read over z 2330–2642, y 1790–2100, x 2055–2365 equals the stored 300³ array (read through
  this snippet without `grid`: values 0, 1, 2 with 20155529 zeros, the `.zattrs` `complement_counts.absent`) at
  index (2336, 1794, 2061) voxel for voxel, and is 0 around it.
- Six reads wholly outside the block, among them the planes just below and above it and a whole plane, return
  zeros and fetch 0 bytes.
- Against the raw at that index: on planes z 2366 and 2486 the label's outline follows the nuclear envelope seen
  in the EM (a round nucleus with its nucleolus inside the outline, cytoplasm with mitochondria and ER outside).
- `harness crop --n 4` (seed `s1`): 4 crops, 26 MB fetched, two placed on an annotation after 8 skipped draws
  and two random; `harness verify` then objects only to the licence, which the issue's copy of the record does
  not carry.

Other cases were checked against stores written by zarr-python over the harness's local range server: zstd,
blosc, zlib and uncompressed chunks, `.` and `/` keys, `F` order, big-endian and multi-byte dtypes, missing
chunks, a non-zero `fill_value`, blocks sticking out of the grid on either side, a raw placed on its label's
grid, the multiscale's own scale and translation, two images in different units, `t` and `c` with `grid`, and
every error above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
