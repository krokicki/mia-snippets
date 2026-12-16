# ome-zarr2-http-grid-axes-krokicki-512

Reads one resolution level of an OME-Zarr v2 image (NGFF `multiscales`, Zarr v2 arrays) stored as plain objects
under an HTTP(S) URL (public `s3://` included), and **always presents it in c, z, y, x order**: `axes`, `shape`,
`voxel_size_nm` and the blocks `read` returns, whatever order the array is stored in. It is
`ome-zarr2-http-grid-krokicki-26` (same URL forms, storage, `grid`, `t`, `c`) with two additions:

- an array stored in another order (x, y, z) is **transposed by the reader**. `-26` presents such an array in
  storage order with axes `xyz`, and the crop job, which takes a block's rows for y and its columns for x, then
  reads transposed planes (`a 109x109 patch read back as [59, 109]`);
- **`axes`** names the stored dimensions where the `.zattrs` names them wrongly, and **`grid_axes`** does the
  same for the array `grid` points to.

It never lists the store: chunk keys are computed from `.zarray`, so it works on a bucket without a directory
index.

- **URL.** Exactly one: a level array's directory (`…/em/fibsem-uint8/s4`, trailing slash or not) or its
  `.zarray` object (`…/s4/.zarray`). Both open the same array. **Prefer the `.zarray` form in a binding**: it is
  an object that exists and has validators, while the directory URL answers 404 to a whole-file fetch. The array
  must sit directly inside its image group, whose `.zattrs` `multiscales` names it in `datasets[].path`.
- **Which level.** A URL that is not a level says what is there instead: for an image group, its levels
  (`… is an image group; bind one of its levels: ['s0', …]`); for a level that does not exist, the levels of the
  group above; for a CellMap annotation crop group, the class names its `.zattrs` lists.
- **Dimension names** come from `multiscales[].axes` (NGFF 0.4 objects or 0.3 names; a 5D image without `axes`
  is `tczyx`), one of `t c z y x` per stored dimension with `y` and `x` among them, or from `params.axes`. The
  harness has no time axis: a `t` dimension of length 1 is dropped, a longer one needs `params.t`.
- **Presented order.** The dimensions that are left, in the order `c`, `z`, `y`, `x`. A `read` gets its block
  from the chunks in storage order and transposes it (a copy; an array stored in c, z, y, x order is returned as
  it is). An int in the region drops its axis, as in numpy, so `{"z": 5, "y": slice, "x": slice}` is always
  rows × columns = y × x.
- **Voxel size.** The level's `coordinateTransformations` `scale` (then the multiscale's own, if it has one),
  converted to nm by each spatial dimension's `unit` (angstrom, nanometer, micrometer, millimeter, centimeter,
  meter). `None` when the level has no scale or a spatial dimension has no unit from that list. Scale,
  translation and unit belong to the **stored dimension** they are listed for, by position: renaming a dimension
  with `axes` moves its scale with it.
- **Storage.** `.zarray` must say `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array
  reports the native one), `order` `C` or `F`, no `filters`, and a `compressor` that is `null`, `zlib`, `gzip`,
  `blosc` or `zstd`. `dimension_separator` `.` (the default) and `/` are both read. Anything else raises at
  open, naming what was found.
- **Missing chunks.** A chunk object the server answers **404** for was never written and reads as `fill_value`
  (`null` reads as 0), as in Zarr. Only 404 means that; any other status raises.
- **Reads.** `open_array` reads `.zarray` and the group's `.zattrs` (and the grid level's two, with `grid`).
  `read` fetches the chunk objects under its region, each whole, and decodes them; up to 128 MiB of decoded
  chunks are kept per array, so neighbouring planes of the same chunks cost nothing more.
- **Access.** `plane` when one y-x plane (y and x as presented) lies in at most 64 chunk objects (which decode
  to at most 128 MiB) and one presented plane is at most 256 MiB; otherwise `chunk`. Both arrays of the example
  are `plane`: a 320×326 plane lies in 9 chunk objects.

## Params

- `axes` (optional): the names of the stored dimensions, one letter from `t c z y x` per dimension **in storage
  order**, used instead of the `.zattrs` names. Case is ignored. It only renames: every dimension keeps its
  length, scale, translation and unit. `axes: zyx` on an array whose `.zattrs` says x, y, z presents it as it is
  stored; `axes: xyz` on one whose `.zattrs` says z, y, x has it transposed to z, y, x.
  **How to choose it:** leave it out unless the names are wrong. They are wrong when a dimension's extent
  (length × scale) contradicts what the dataset's documentation states for the axis it is named after: here the
  Figshare record gives x, y, z = 20.9 × 20.5 × 7.0 µm, and the EM level stores 109 × 320 × 326 voxels of 64 nm
  (6.98, 20.48, 20.86 µm) under the names x, y, z, so dimension 0 is z. The numbers are in the snippet's own
  error: an `axes` that does not fit (the wrong number of letters, a letter twice, no `y` or `x`) lists every
  stored dimension, e.g. `… stores dimension 0: length 109, chunk 64, named 'x' in .zattrs, scale 64,
  translation 30, extent 6976 nanometer; dimension 1: length 320, …`. Names that are no axis letters at all
  (`row`, `col`) raise the same list without `axes`. Give the reason in the binding.
- `grid` (optional): URL of a level array of another OME-Zarr v2 image, in either URL form; normally the raw
  level a label pairs with. The opened array then has the **grid level's shape on the spatial axes** (its own
  `c` axis, if any, stays). Voxel `i` of a dimension lies at `scale · i + translation` (the level's
  `coordinateTransformations`, then the multiscale's, in the order listed; in nm by the units), so the array's
  voxel 0 sits at grid index `(translation − grid translation) / scale` on each axis. The two levels are
  compared axis by axis under the names each has, so they may be stored in different orders. Inside its own
  extent the array returns its stored voxels, everywhere else its `fill_value`; a part that sticks out of the
  grid is cut off, and a read wholly outside the array costs no request. Open raises unless the two levels have
  the same spatial axes, the same scale (to 1 part in 10⁶) and a shift that is a whole number of voxels (to 10⁻⁴
  voxel).
  **How to choose it:** bind the label's level that has the raw level's scale. If the pair does not fit, the
  error lists every level of both images with its scale and translation; take the level whose scale is the
  grid's. A finer or coarser level is never resampled onto the grid. Use `grid` also for a label that already
  has its raw's shape, so the placement is checked instead of assumed. Give the reason in the binding.
- `grid_axes` (optional, only with `grid`): the same as `axes`, for the array `grid` points to. Normally the
  `axes` that array is bound with as a raw: the grid is opened by this label's binding entry and knows nothing
  of the raw's.
- `t` (optional): 0-based timepoint; the array then has no `t` axis. Needed when the image has more than one
  timepoint; the error names how many there are.
- `c` (optional): 0-based channel; the array then has no `c` axis. An index out of range names the valid range.

**Swapped names are refused once.** With `grid` and without `axes`, the array's names are taken from its
`.zattrs` on trust. If the array then has voxels outside the grid, and would lie inside it whole with the same
letters in another order, open raises instead of cutting it off: `… is stored as [326, 320, 109], named zyx by
its .zattrs, and params.grid … is [109, 320, 326], read as zyx: by these names 67 % of the array lies outside
the grid (on ['z']), while with its dimensions named xyz it lies inside it whole …`, followed by the dimensions
of both arrays. Set `axes` to the order named there to transpose the array, or to the `.zattrs` names to keep
them and have the part outside cut off; an `axes` given by the binding is never doubted. The check is about
shapes only. It says nothing when both images are named wrongly in the same way (both arrays of the example
without any override open as 326 × 320 × 109, consistent with each other, with z and x exchanged in name).

No param needs `harness describe`: every choice is listed by the error of a wrong one.

## Known limits

- **A mirrored axis is not seen and not undone.** Names and shapes cannot tell a dimension stored back to front,
  and there is no flip param. Only an overlay of the label on the raw shows it; the example's was looked at
  (below).
- **The names are the binding's word.** `axes` is not checked against anything but the rank, and two
  dimensions of the same length and scale can be exchanged without any error.
- **Outside a placed crop, "not annotated" reads as background.** With `grid`, a label that covers a block of
  its raw returns `fill_value` (0) on the rest of the raw's grid; nothing in the array tells the two apart.
- **Voxel centre or corner.** NGFF does not say which point of a voxel `translation` names. The placement only
  compares two levels of the same scale, so it holds under either reading as long as both images use the same
  one.
- **CellMap encodings are not interpreted.** A class array's `.zattrs` (`cellmap.annotation.annotation_type`,
  with `absent` 0, `present` 1, `unknown` 255) is not read; values come back as stored, 255 included.
- **Only the `.zarray` is in the binding's `urls`.** The group's `.zattrs`, the chunk objects and the `grid`
  level are read through `io` (counted, host-checked, validators in `io.validators`) but are not prefetched, so
  an offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`) makes an
  unwritten chunk, and a URL that is no level, an error of that status instead.
- Each chunk object costs a HEAD and a GET and is read whole even for one row. A plane across the chunks'
  long dimension costs the chunks it crosses: the example's label keeps all of z (109) in one chunk, so its
  first plane fetches the 9 chunk objects of the whole array (0.13 MB) and every later plane is free.
- Zarr v2 only: no `zarr.json` (v3), no shards, no consolidated metadata, no filters, no structured, string or
  object dtypes, no `lz4`/`bz2`/`lzma` compressors. Only `scale` and `translation` transformations are read
  (`identity` is skipped; a scale or translation given as a `path` leaves the level without a voxel size and
  `grid` then raises). No z plane or projection params; one array is one level. A label of another voxel size
  than its grid is refused, not repeated (`ome-zarr2-http-grid-repeat-krokicki-374` does that, in storage order).

## Example

`examples/figshare-25355689-jrc-mus-epididymis-2-nuclei-fib-sem.yaml`: CellMap `jrc_mus-epididymis-2` on
`janelia-cosem-datasets.s3.amazonaws.com`.

- Raw `em/fibsem-uint8/s4`: stored 109 × 320 × 326 uint8 in zstd chunks of 64 × 128 × 128, 64 nm, translation
  30 nm; `.zattrs` names the dimensions x, y, z, bound with `axes: zyx`. Opens as `zyx` (109, 320, 326).
- Label `labels/inference/segmentations/nuc/s0`: stored 326 × 320 × 109 uint16 in zstd chunks of 128³, 64 nm,
  translation 30 nm; `.zattrs` names the dimensions z, y, x, bound with `axes: xyz`, `grid` = the raw level and
  `grid_axes: zyx`. Opens as `zyx` (109, 320, 326), shift 0 on every axis.

Tested on that data (7.3 MB fetched for both arrays whole):

- `harness smoke`: ok, raw and label `[109, 320, 326]`, no warnings.
- `harness crop --n 4`: 4 crops of 256 × 256 on the 320 × 326 planes z 50, 76, 89 and 81, at (y, x) = (11, 18),
  (57, 53), (0, 30) and (11, 23), two of them aimed at an annotation; no errors. `harness verify` finds nothing
  wrong with them but `crop.json has no licence`: the record block of the issue carries no `license`. With a
  stand-in `license.spdx` added to the local copy of the record, the same four crops pass, 4 of 4.
- `harness preview`: in all four overlays the outlines run along the edge of the dark, elongated sperm nuclei of
  the EM, so the label is on the raw and no axis is mirrored.
- Against both arrays fetched and decoded without this snippet: the raw equals the stored array and the label
  equals the stored array transposed (2, 1, 0), voxel for voxel over the whole volume; so do a 109 × 109 box at
  rows 50..158, columns 200..308 of plane 70 and a z-y section. The EM under the label has mean 45, outside it
  119; under each of the seven mirrored placements of the label it is 122 to 130, as outside. That is the
  measure behind "not mirrored".
- The errors quoted above are those of this data: the label without `axes`, and an `axes` of two letters.

zstd with `/` keys is the only storage met on real data. Against arrays written by zarr-python (v2) over a local
range server: all six storage orders of z, y, x with a different scale on each dimension, channel and time
dimensions in several positions, `axes` overriding right, wrong and unusable `.zattrs` names, a label stored x, y, z
as an offset crop on a raw stored z, y, x (inside it, and sticking out), the swapped-names refusal and its two
ways out, `zlib`, `gzip`, `blosc` and uncompressed chunks, `.` keys, `F` order, big-endian and multi-byte dtypes,
missing chunks, micrometre units, a multiscale-level transformation, negative steps, and that a box fetches only
the chunk objects under it.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
