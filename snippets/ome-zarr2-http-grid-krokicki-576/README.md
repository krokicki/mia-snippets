# ome-zarr2-http-grid-krokicki-576

Reads one resolution level of an OME-Zarr v2 image (NGFF `multiscales`, Zarr v2 arrays) stored as plain objects
under an HTTP(S) URL (public `s3://` included), and presents it **with its axes in the order `c z y x`, whatever
order the store keeps them in**. With `params.grid` a level that is an offset crop of another image (a label
block inside its raw) is presented on that image's voxel grid. It never lists the store: chunk keys are computed
from `.zarray`, so it works on a bucket without a directory index.

Supersedes `ome-zarr2-http-grid-krokicki-26`, which is the same reader except for the axis order.

## What was wrong with `ome-zarr2-http-grid-krokicki-26`

It presented an array in storage order and `read` returned its block in that order. CellMap's
`jrc_choroid-plexus-2` keeps its EM `x y z` (`em/fibsem-uint8`: multiscales axes x, y, z, s0 shape
3750×3750×1794) and its segmentations `z y x` (`labels/inference/<class>_seg`, s1 shape 1794×3750×3750). Both
openings were true to the files and matched axis by axis by name, so `harness smoke` passed. But a plane of the
EM came back as rows of x and columns of y, and `harness crop` uses a block as rows of y and columns of x: every
raw crop was the transpose of the region its box names, under labels that were not. A 256×256 crop is square,
so no shape check saw it; a reviewer did (outlines at the mirror positions across the diagonal).

This reader transposes in `read`: the same EM opens as `zyx` 1794×3750×3750 and a plane is rows of y, columns
of x. Checked on the stored voxels (below): with the EM plane transposed the mitochondria and plasma-membrane
labels lie on their structures, as stored they do not.

## What it reads

- **URL.** Exactly one: a level array's directory (`…/em/fibsem-uint8/s0`, trailing slash or not) or its
  `.zarray` object (`…/s0/.zarray`). Both open the same array. **Prefer the `.zarray` form in a binding**: it is
  an object that exists and has validators, while the directory URL answers 404 to a whole-file fetch. The array
  must sit directly inside its image group, whose `.zattrs` `multiscales` names it in `datasets[].path`.
- **Which level.** A URL that is not a level says what is there instead: for an image group, its levels
  (`…/mito_seg is an image group; bind one of its levels: ['s0', …]`); for a level that does not exist, the
  levels of the group above; for a CellMap annotation crop group (`…/crop115`), the class names its `.zattrs`
  lists, each an image group of its own.
- **Axes** are named by `multiscales[].axes` (NGFF 0.4 objects or 0.3 names; a 5D image without `axes` is
  `tczyx`), which lists them in storage order, from `t c z y x` with `y` and `x` among them. The array is
  presented in the order `c z y x` (the axes it has), and `read` returns its block in that order, so
  `read({"z": k, "y": rows, "x": cols})` is always rows × columns. Only `multiscales` is read: a legacy
  top-level `axes` attribute (CellMap's N5-order `["x", "y", "z"]` beside multiscales axes z, y, x) is not, and
  on the example the multiscales names are the ones the voxels agree with. The harness has no time axis: a `t`
  axis of length 1 is dropped, a longer one needs `params.t`.
- **Voxel size.** The level's `coordinateTransformations` `scale` (then the multiscale's own, if it has one),
  converted to nm by each spatial axis's `unit` (angstrom, nanometer, micrometer, millimeter, centimeter,
  meter), per axis name. `None` when the level has no scale or a spatial axis has no unit from that list.
- **Storage.** `.zarray` must say `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array
  reports the native one), `order` `C` or `F`, no `filters`, and a `compressor` that is `null`, `zlib`, `gzip`,
  `blosc` or `zstd`. `dimension_separator` `.` (the default) and `/` are both read. Anything else raises at
  open, naming what was found.
- **Missing chunks.** A chunk object the server answers **404** for was never written and reads as `fill_value`
  (`null` reads as 0), as in Zarr. Only 404 means that; any other status raises.
- **Reads.** `open_array` reads `.zarray` and the group's `.zattrs` (and the grid level's two, with `grid`).
  `read` fetches the chunk objects under its region, each whole, and decodes them; up to 128 MiB of decoded
  chunks are kept per array, so neighbouring planes of the same chunks cost nothing more. The transposition is
  a view of the block that was read; it costs no further request and decodes nothing more.
- **Access.** `plane` when one y-x plane of the stored level lies in at most 64 chunk objects (which decode to
  at most 128 MiB) and one plane of the presented array is at most 256 MiB; otherwise `chunk`. Both arrays of
  the example are `chunk`: a y-x plane of the EM lies in 40×40 chunk objects of 96³, one of a label level in
  15×15 of 256³. A 256×256 box costs 9 to 16 EM chunk objects and 1 to 4 per label.

## Params

- `grid` (optional): URL of a level array of another OME-Zarr v2 image, in either URL form; normally the raw
  level a label pairs with. The opened array then has the **grid level's shape on the spatial axes** (its own
  `c` axis, if any, stays). Voxel `i` of an axis lies at `scale · i + translation` (the level's
  `coordinateTransformations`, then the multiscale's, in the order listed; in nm by the axes' units), so the
  array's voxel 0 sits at grid index `(translation − grid translation) / scale`, compared axis by axis **by
  name**: the two stores may keep their axes in different orders. Inside its own extent the array returns its
  stored voxels, everywhere else its `fill_value`; a part that sticks out of the grid is cut off, and a read
  wholly outside the array costs no request. Open raises unless the two levels have the same spatial axes, the
  same scale (to 1 part in 10⁶) and a shift that is a whole number of voxels (to 10⁻⁴ voxel).
  **How to choose it:** bind the label's level that has the raw level's scale. If the pair does not fit, the
  error lists every level of both images with its scale and translation (in each image's storage order of the
  axes, which it names): take the level whose scale is the grid's. A finer label level is never resampled onto
  the grid; that would be this reader changing the data. Leave `grid` out for a label that covers its raw's
  whole extent when the error says the shift is a fraction of a voxel that both images' s0 levels starting at
  0 explain (the example: see below), and give the reason in the binding.
- `t` (optional): 0-based timepoint; the array then has no `t` axis. Needed when the image has more than one
  timepoint; the error names how many there are.
- `c` (optional): 0-based channel; the array then has no `c` axis. An index out of range names the valid range.

No param needs `harness describe`: every choice is listed by the error of a wrong one. There is no axis
override: the names come from the file, and only their order is changed.

## Known limits

- **The axis names are trusted.** A store whose `multiscales` names its axes wrongly (a volume written x y z
  under the names z, y, x) is read as it says; nothing here can tell. On the example the names were checked
  against the voxels.
- **A label 2× finer than its raw is not placed by `grid`.** In the example the labels' s0 is 4 nm with
  translation 0 and the EM's s0 is 8 nm with translation 0; the label level of the EM's scale (s1, 8 nm) then
  has translation 2 nm, a quarter of a voxel, and `grid` refuses it (`voxel 0 lies at {'z': 0.25, 'y': 0.25,
  'x': 0.25} voxels … not a whole number of voxels`, with the levels of both images). The two cover the same
  extent voxel for voxel, so they pair without `grid`, by shape; that pairing is then not checked by this
  reader.
- **Outside a placed crop, "not annotated" reads as background.** With `grid`, a label that covers a block of
  its raw returns `fill_value` (0) on the rest of the raw's grid, and a crop drawn there has an empty label
  although the structure may be in the raw.
- **Voxel centre or corner.** NGFF does not say which point of a voxel `translation` names. The placement only
  compares two levels of the same scale, so it holds under either reading as long as both images use the same
  one.
- **CellMap encodings are not interpreted.** A class array's `.zattrs` (`cellmap.annotation.annotation_type`,
  with `unknown` 255) is not read; values come back as stored, 255 included.
- **Only the `.zarray` is in the binding's `urls`.** The group's `.zattrs`, the chunk objects and the `grid`
  level are read through `io` (counted, host-checked, validators in `io.validators`) but are not prefetched, so
  an offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`) makes an
  unwritten chunk, and a URL that is no level, an error of that status instead.
- Each chunk object costs a HEAD and a GET and is read whole even for one row. A plane of an array stored with
  z last (`x y z`) cuts every chunk under it, as any plane does; it is no dearer than in a `z y x` store of the
  same chunk size.
- Zarr v2 only: no `zarr.json` (v3), no shards, no consolidated metadata, no filters, no structured, string or
  object dtypes, no `lz4`/`bz2`/`lzma` compressors. Only `scale` and `translation` transformations are read
  (`identity` is skipped; a scale or translation given as a `path` leaves the level without a voxel size and
  `grid` then raises). No z plane or projection params; one array is one level.

## Example

`examples/figshare-13122509-jrc-choroid-plexus-2-organelles-fib-sem.yaml`: CellMap `jrc_choroid-plexus-2` on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw `em/fibsem-uint8/s0`, stored `x y z` 3750×3750×1794 uint8 in
zstd chunks of 96³, 8 nm, opened as `zyx` 1794×3750×3750. Labels `labels/inference/<class>_seg/s1` for mito,
er, nucleus, pm, endo and vesicle, stored `z y x` 1794×3750×3750 (uint16, uint8 or uint32) in zstd chunks of
256³, 8 nm, opened as stored.

Tested on that data:

- **The orientation, on the stored voxels** (chunk objects fetched and decoded outside this reader): the EM
  block x 1792-2303, y 1792-2303 at z 897 against `mito_seg/s1` and `pm_seg/s1` at `[897, 1792:2304,
  1792:2304]`. With the EM plane transposed to rows of y, columns of x the mitochondria are darker than their
  surroundings (mean 173.8 inside the mask, 176.5 outside) and the EM gradient on the plasma-membrane outline
  is 3.08 against 2.31 elsewhere, and in an overlay the outlines trace the organelles; with the plane as stored
  (what the superseded reader handed out) the masks show no contrast (176.8 / 176.2, gradient 2.42 / 2.32) and
  the outlines cross the structures. Shifting the labels by −3…3 voxels along y, x and −4…4 planes along z, the
  contrast of the plasma membrane peaks at no shift on all three axes: label s1 voxel (z, y, x) is EM s0 voxel
  (x, y, z) index for index, and the 2 nm translation of s1 is not an offset of the data.
- `harness smoke`: ok, raw and all six labels `[1794, 3750, 3750]`, no warnings, 4.7 MB fetched.
- `harness crop --n 8` and `harness preview`: 8 crops, 78.5 MB; in the overlays the outlines follow the
  mitochondria, the nuclear envelope, the ER and the vesicles of the EM. `harness verify` found no fault but
  `crop.json has no licence`, which is the test record's missing licence field.
- `harness describe --binding` (5 planes): ok, 165.9 MB; the label measures are those the rejected binding gave
  for the superseded reader (mito 10-19 ids a plane, endo 33-67, vesicle 91-321), as they must be: the labels
  are stored `z y x` and read as before. Only the raw changed.
- zstd with `/` keys is the only storage met on real data. Against arrays written by zarr-python over a local
  range server: an `x y z` raw and a `z y x` label of the same volume read back equal for boxes, single rows and
  columns, strided and reversed slices and whole arrays; `x y z c t` in `F` order, big-endian, `.` keys and
  micrometres as `czyx` with `t` and `c`; a 2D `x y` image as `yx`; `grid` between a `z y x` or `y x z` crop and
  an `x y z` raw in both directions, and a fractional shift refused with the levels listed; a group URL and a
  missing level answered with the levels there are.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
