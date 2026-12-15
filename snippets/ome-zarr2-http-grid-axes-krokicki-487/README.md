# ome-zarr2-http-grid-axes-krokicki-487

Reads one resolution level of an OME-Zarr v2 image (NGFF `multiscales`, Zarr v2 arrays) stored as plain objects
under an HTTP(S) URL (public `s3://` included), and **always presents it in c, z, y, x order**, whatever order
the level is stored in: `read` transposes what it has read. It never lists the store: chunk keys are computed
from `.zarray`, so it works on a bucket without a directory index.

It supersedes `ome-zarr2-http-grid-krokicki-26` and reads what that reads, with the same `grid`, `t` and `c`.
What it adds:

- **`axes`** renames the stored dimensions where the image's `multiscales` name them wrongly. In the example
  the EM level is stored z, y, x and named x, y, z, and its label is stored x, y, z and named z, y, x.
- **z, y, x presentation.** The predecessor presented an array in storage order, so a level named (or stored)
  x, y, z reached the harness with x before y, and a 110×110 patch of it read back as `[0, 110]`. Here no array
  has x before y: a store kept x, y, z is read as z, y, x.
- **`grid_axes`** renames the dimensions of the `grid` level the same way, and the placement is compared axis by
  axis after both renamings, wherever each axis is stored.

Without `axes` an array stored in t, c, z, y, x order with right names opens exactly as it did with the
predecessor.

## What it reads

- **URL.** Exactly one: a level array's directory (`…/em/fibsem-uint8/s4`, trailing slash or not) or its
  `.zarray` object (`…/s4/.zarray`). Both open the same array. **Prefer the `.zarray` form in a binding**: it is
  an object that exists and has validators, while the directory URL answers 404 to a whole-file fetch. The array
  must sit directly inside its image group, whose `.zattrs` `multiscales` names it in `datasets[].path`.
- **Which level.** A URL that is not a level says what is there instead: for an image group, its levels
  (`…/nuc is an image group; bind one of its levels: ['s0', 's1', 's2']`); for a level that does not exist, the
  levels of the group above; for a CellMap annotation crop group, the class names its `.zattrs` lists, each an
  image group of its own.
- **Axes.** One letter per stored dimension, from `t c z y x`, each at most once, with `y` and `x` among them:
  `params.axes` if the binding gives it, else the names in `multiscales[].axes` (NGFF 0.4 objects or 0.3 names;
  a 5D image without `axes` is `tczyx`). Names that are not such letters (`depth`, `row`, `col`, or none at
  all) raise and ask for `params.axes`. The array's `axes` are those letters in c, z, y, x order. The harness
  has no time axis: a `t` dimension of length 1 is dropped, a longer one needs `params.t`.
- **Voxel size.** The level's `coordinateTransformations` `scale` (then the multiscale's own, if it has one),
  one number per stored dimension, converted to nm by that dimension's `unit` (angstrom, nanometer, micrometer,
  millimeter, centimeter, meter). Each number stays with its stored dimension and takes the letter `axes` gives
  it: scale `[10, 20, 30]` with `axes: xyz` is x 10, y 20, z 30. `None` when the level has no scale or a
  dimension named z, y or x has no unit from that list (a dimension the file lists as a channel, renamed to a
  spatial axis, has none). It is not read from the array's own `.zattrs`.
- **Storage.** `.zarray` must say `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array
  reports the native one), `order` `C` or `F`, no `filters`, and a `compressor` that is `null`, `zlib`, `gzip`,
  `blosc` or `zstd`. `dimension_separator` `.` (the default) and `/` are both read. Anything else raises at
  open, naming what was found.
- **Missing chunks.** A chunk object the server answers **404** for was never written and reads as `fill_value`
  (`null` reads as 0), as in Zarr. Only 404 means that; any other status raises.
- **Reads.** `open_array` reads `.zarray` and the group's `.zattrs` (and the grid level's two, with `grid`).
  `read` turns its region into a box of the stored array, fetches the chunk objects under that box, each whole,
  decodes them and transposes the box to the presented order; up to 128 MiB of decoded chunks are kept per
  array, so neighbouring planes of the same chunks cost nothing more.
- **Access.** `plane` when one y-x plane (y and x as the array is presented) lies in at most 64 chunk objects
  which decode to at most 128 MiB, and one presented plane is at most 256 MiB; otherwise `chunk`. Both arrays of
  the example are `plane`: a plane of the EM level is 9 objects of 64×128×128 bytes, a plane of the label 9
  objects of 128³ uint16, which are the whole level.

## Params

- `axes` (optional): one letter per stored dimension of the level, in storage order, replacing the names of the
  `multiscales`. Every scale, translation and unit stays at its dimension and takes the new letter.
  **How to choose it:** leave it out unless the record says the file's names are wrong; then give the stored
  order the record states. What the file has per stored dimension is in the error of a value that does not fit
  (too few letters, say), so no other tool is needed. For the example's label, `axes: zy` raises:
  `params.axes 'zy' does not fit: it is one letter per stored dimension in storage order (3 here), each of t, c,
  z, y, x at most once, with y and x among them. …/nuc/s0 stores shape [324, 316, 110] in chunks of [128, 128,
  128]; its dimensions in storage order, as …/nuc/.zattrs multiscales has them: 0: size 324, named 'z', scale
  64, translation 30, extent 20736 nanometer; 1: size 316, named 'y', scale 64, translation 30, extent 20224
  nanometer; 2: size 110, named 'x', scale 64, translation 30, extent 7040 nanometer`. The record gives the
  volume as x, y, z = 20.8 × 20.2 × 7.1 µm, so the dimension of extent 7040 nm is z and the label is `xyz`.
  Give the reason in the binding.
- `grid` (optional): URL of a level array of another OME-Zarr v2 image, in either URL form; normally the raw
  level a label pairs with. The opened array then has the **grid level's shape on the spatial axes** (its own
  `c` axis, if any, stays). Voxel `i` of a dimension lies at `scale · i + translation` (the level's
  `coordinateTransformations`, then the multiscale's, in the order listed; in nm by the dimensions' units), so
  on each spatial axis the array's voxel 0 sits at grid index `(translation − grid translation) / scale`, both
  numbers taken from the stored dimension that carries that axis after `axes` and `grid_axes`. Inside its own
  extent the array returns its stored voxels, everywhere else its `fill_value`; a part that sticks out of the
  grid is cut off, and a read wholly outside the array costs no request. Open raises unless the two levels have
  the same spatial axes, the same scale (to 1 part in 10⁶) and a shift that is a whole number of voxels (to
  10⁻⁴ voxel).
  **How to choose it:** bind the label's level that has the raw level's scale. If the pair does not fit, the
  error lists every level of both images with its scale and translation in storage order, and says how the
  dimensions were renamed: `levels of …/nuc (axes xyz in storage order, renamed from ['z', 'y', 'x'], units
  ['nanometer']): s0: scale [64.0, 64.0, 64.0], translation [30.0, 30.0, 30.0]; s1: …`. Take the levels whose
  scales agree. A finer or coarser label level is never resampled onto the grid. Use `grid` also for a label
  that already has its raw's shape, so the placement is checked instead of assumed. Give the reason in the
  binding.
- `grid_axes` (optional, only with `grid`): as `axes`, for the grid level. **How to choose it:** the `axes`
  that level is bound with as a raw; leave it out when that raw has none. A value that does not fit lists the
  grid level's dimensions as above.
- `t` (optional): 0-based timepoint; the array then has no `t` axis. Needed when the image has more than one
  timepoint; the error names how many there are.
- `c` (optional): 0-based channel; the array then has no `c` axis. An index out of range names the valid range.

No param needs `harness describe`: every choice is listed by the error of a wrong one.

## Known limits

- **A wrong `axes` cannot be seen from the file.** The override is taken as given; the snippet checks only that
  it is a set of axis letters of the right length. Whether the 110-voxel dimension is z is the record's
  statement, and the reason in the binding has to carry it.
- **`grid` without the right `grid_axes` is placed by the grid's own names.** If those are wrong, each axis of
  the array is compared with the wrong dimension of the grid. Where the sizes differ the array comes out with a
  shape that does not pair with its raw (the example's label, bound without `grid_axes`, opens as `[324, 316,
  110]` and the harness refuses the pair); in a cube it would pass unseen. Bind `grid_axes` whenever the grid
  level is bound with `axes`.
- **Outside a placed crop, "not annotated" reads as background.** With `grid`, a label that covers a block of
  its raw returns `fill_value` (0) on the rest of the raw's grid. Nothing in the array tells the two apart.
- **Voxel centre or corner.** NGFF does not say which point of a voxel `translation` names. The placement only
  compares two levels of the same scale, so it holds under either reading as long as both images use the same
  one.
- **CellMap encodings are not interpreted.** A class group's `.zattrs` (`cellmap.annotation.annotation_type`:
  `instance_segmentation` or `semantic_segmentation`, with `absent` 0, `present` 1, `unknown` 255) is not read;
  values come back as stored, 255 included.
- **Only the `.zarray` is in the binding's `urls`.** The group's `.zattrs`, the chunk objects and the `grid`
  level are read through `io` (counted, host-checked, validators in `io.validators`) but are not prefetched, so
  an offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`) makes an
  unwritten chunk, and a URL that is no level, an error of that status instead.
- Each chunk object costs a HEAD and a GET and is read whole even for one row. A y-x plane of a level stored
  with z last (the example's label) lies across the chunks' last dimension, so one plane decodes every chunk
  under it in full: 128 voxels of z for one.
- Zarr v2 only: no `zarr.json` (v3), no shards, no consolidated metadata, no filters, no structured, string or
  object dtypes, no `lz4`/`bz2`/`lzma` compressors. Only `scale` and `translation` transformations are read
  (`identity` is skipped; a scale or translation given as a `path` leaves the level without a voxel size and
  `grid` then raises). No z plane or projection params; one array is one level.

## Example

`examples/figshare-25355719-jrc-mus-epididymis-1-nuclei-fib-sem.yaml`: CellMap `jrc_mus-epididymis-1` on
`janelia-cosem-datasets.s3.amazonaws.com`.

- Raw `em/fibsem-uint8/s4`, stored `[110, 316, 324]` uint8 in zstd chunks of 64×128×128, named x, y, z in the
  group's multiscales, bound `axes: zyx`.
- Label `labels/inference/segmentations/nuc/s0`, stored `[324, 316, 110]` uint16 in zstd chunks of 128³, named
  z, y, x, bound `axes: xyz` with `grid` = the raw level and `grid_axes: zyx`.

Both levels have scale 64 nm and translation 30 nm on every dimension. Both open as `zyx`, `[110, 316, 324]`,
64 nm on z, y and x, access `plane`.

Tested on that data:

- `harness smoke`: ok, both shapes `[110, 316, 324]`, 3.3 MB fetched.
- `harness describe --binding --planes 3`: raw middle plane p1 0, p50 135, p99 163; label planes z = 18, 55,
  91 hold the single id 1 on 5.1, 2.6 and 4.6 % of the plane, in 13, 8 and 13 components.
- `harness crop --n 16`: 16 of 16 crops (the predecessor, which has no `axes`, made 0 of 16 on these two
  levels), and `harness verify` passes all 16 once the record carries a licence; the record block of the issue has none, and with it
  as it is `crop.json has no licence` is verify's only error. In the overlays of `harness preview` the outlines
  lie on the dark sperm nuclei of the EM.
- Against zarr-python: the 27 chunk objects of the two levels, fetched with curl and opened by zarr-python, are
  equal voxel for voxel to what the snippet reads: the raw as stored, the label transposed `(2, 1, 0)`, with
  and without `grid`. 110×110 y-x patches at z = 0, 18, 55, 91 and 109 come back 110×110 from both arrays and
  equal the reference. The label holds only 0 and 1.
- That the label lies on the nuclei as bound: the EM's mean is 118 over the level and 69 under the label, and
  123 to 126 under the same label mirrored in z, y or x.

The two groups' own names agree with each other (the EM calls its 324-voxel dimension z, and so does the
label), so the label lies on the EM under the file's naming as well; what `axes` changes is which dimension is
the plane normal, 110 planes of 316×324 as the record has it instead of 324 planes of 316×110.

zstd with `/` keys is the only storage met on real data. Checked against arrays written by zarr-python over a
local range server: every storage order of z, y, x with right and wrong names; `c` and `t` dimensions anywhere
in the storage order, with `c` and `t` params; units kept with their dimension; `grid` between levels stored in
different orders with a different scale, translation and shift on each axis and a label sticking out of the
grid; `F` order, `.` keys, big-endian, `zlib`, `blosc`, uncompressed and missing chunks, read transposed; the
errors of `axes`, `grid_axes` and `grid` values that do not fit; and, without the new params on stores in
canonical order, the same arrays as `ome-zarr2-http-grid-krokicki-26` gives, with and without `grid`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
