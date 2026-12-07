# ome-zarr2-http-grid-krokicki-26

Reads one resolution level of an OME-Zarr v2 image (NGFF `multiscales`, Zarr v2 arrays) stored as plain objects
under an HTTP(S) URL (public `s3://` included). What it adds to a plain level reader is `params.grid`: a level
that is an offset crop of another image (a label block inside its raw) is presented on that image's voxel grid,
placed by the `scale` and `translation` that both images' `multiscales` give the two levels, so the two pair
shape for shape. It never lists the store: chunk keys are computed from `.zarray`, so it works on a bucket
without a directory index.

- **URL.** Exactly one: a level array's directory (`…/em/fibsem-uint8/s0`, trailing slash or not) or its
  `.zarray` object (`…/s0/.zarray`). Both open the same array. **Prefer the `.zarray` form in a binding**: it is
  an object that exists and has validators, while the directory URL answers 404 to a whole-file fetch. The array
  must sit directly inside its image group, whose `.zattrs` `multiscales` names it in `datasets[].path`.
- **Which level.** A URL that is not a level says what is there instead: for an image group, its levels
  (`…/crop115/mito is an image group; bind one of its levels: ['s0', …]`); for a level that does not exist, the
  levels of the group above; for a CellMap annotation crop group (`…/crop115`), the class names its `.zattrs`
  lists, each an image group of its own.
- **Axes** come from `multiscales[].axes` (NGFF 0.4 objects or 0.3 names; a 5D image without `axes` is `tczyx`),
  in storage order, from `t c z y x` with `y` and `x` among them. The harness has no time axis: a `t` axis of
  length 1 is dropped, a longer one needs `params.t`.
- **Voxel size.** The level's `coordinateTransformations` `scale` (then the multiscale's own, if it has one),
  converted to nm by each spatial axis's `unit` (angstrom, nanometer, micrometer, millimeter, centimeter,
  meter). `None` when the level has no scale or a spatial axis has no unit from that list.
- **Storage.** `.zarray` must say `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array
  reports the native one), `order` `C` or `F`, no `filters`, and a `compressor` that is `null`, `zlib`, `gzip`,
  `blosc` or `zstd`. `dimension_separator` `.` (the default) and `/` are both read. Anything else raises at
  open, naming what was found.
- **Missing chunks.** A chunk object the server answers **404** for was never written and reads as `fill_value`
  (`null` reads as 0), as in Zarr. Only 404 means that; any other status raises.
- **Reads.** `open_array` reads `.zarray` and the group's `.zattrs` (and the grid level's two, with `grid`).
  `read` fetches the chunk objects under its region, each whole, and decodes them; up to 128 MiB of decoded
  chunks are kept per array, so neighbouring planes of the same chunks cost nothing more.
- **Access.** `plane` when one y-x plane of the stored level lies in at most 64 chunk objects (which decode to
  at most 128 MiB) and one plane of the presented array is at most 256 MiB; otherwise `chunk`. A 300×300 crop in
  64³ chunks is `plane` (25 objects, what a 256×256 box inside it costs as well), also when `grid` presents it
  on a far larger plane: a whole plane then costs the crop's own chunks and the rest is filled in. The EM level
  of the example (2442×2361 in 128³ chunks, 380 objects a plane) is `chunk`.

## Params

- `grid` (optional): URL of a level array of another OME-Zarr v2 image, in either URL form; normally the raw
  level a label pairs with. The opened array then has the **grid level's shape on the spatial axes** (its own
  `c` axis, if any, stays). Voxel `i` of an axis lies at `scale · i + translation` (the level's
  `coordinateTransformations`, then the multiscale's, in the order listed; in nm by the axes' units), so the
  array's voxel 0 sits at grid index `(translation − grid translation) / scale`. Inside its own extent the array
  returns its stored voxels, everywhere else its `fill_value`; a part that sticks out of the grid (a crop
  starting at z < 0, say) is cut off, and a read wholly outside the array costs no request. Open raises unless
  the two levels have the same spatial axes, the same scale (to 1 part in 10⁶) and a shift that is a whole
  number of voxels (to 10⁻⁴ voxel).
  **How to choose it:** bind the label's level that has the raw level's scale. If the pair does not fit, the
  error lists every level of both images with its scale and translation, e.g. for `crop115/mito/s0` on
  `em/fibsem-uint8/s0`: `… has scale 2 nanometer, params.grid … has 4; … levels of …/crop115/mito …: s0: scale
  [2.0, 2.0, 2.0], translation [-1.0, 7999.0, 6399.0]; s1: scale [4.0, 4.0, 4.0], translation [0.0, 8000.0,
  6400.0]; …`: take the level whose scale is the grid's (`s1`). A finer label level (2 nm on a 4 nm raw) is
  never resampled onto the grid; that would be this reader changing the data. Use `grid` also for a label that
  already has its raw's shape, so the placement is checked instead of assumed. Give the reason in the binding.
- `t` (optional): 0-based timepoint; the array then has no `t` axis. Needed when the image has more than one
  timepoint; the error names how many there are.
- `c` (optional): 0-based channel; the array then has no `c` axis. An index out of range names the valid range.

No param needs `harness describe`: every choice is listed by the error of a wrong one.

## Known limits

- **Outside a placed crop, "not annotated" reads as background.** With `grid`, a label that covers a block of
  its raw returns `fill_value` (0) on the rest of the raw's grid, and a crop drawn there has an empty label
  although the structure may be in the raw. Nothing in the array tells the two apart; the label is valid only
  inside its block. `harness crop` aims every other crop at an annotation and finds them here because the label
  is `plane` access (it searches the whole label plane, which costs the crop's chunks); the crops in between are
  drawn anywhere in the raw. `harness describe --binding` measures the central 1024×1024 pixels of a plane and
  reports an empty label when the block lies elsewhere, as in the example.
- **Voxel centre or corner.** NGFF does not say which point of a voxel `translation` names. The placement only
  compares two levels of the same scale, so it holds under either reading as long as both images use the same
  one (CellMap's do: each coarser level's translation moves by half the difference in voxel size).
- **CellMap encodings are not interpreted.** A class array's `.zattrs` (`cellmap.annotation.annotation_type`:
  `instance_segmentation` or `semantic_segmentation`, with `absent` 0, `present` 1, `unknown` 255) is not read;
  values come back as stored, 255 included. Whether a class is instance or semantic, and whether it holds
  unknown voxels (`complement_counts` on its `s0/.zattrs`), is for the binding's author to read there.
- **Only the `.zarray` is in the binding's `urls`.** The group's `.zattrs`, the chunk objects and the `grid`
  level are read through `io` (counted, host-checked, validators in `io.validators`) but are not prefetched, so
  an offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`) makes an
  unwritten chunk, and a URL that is no level, an error of that status instead.
- Each chunk object costs a HEAD and a GET and is read whole even for one row.
- Zarr v2 only: no `zarr.json` (v3), no shards, no consolidated metadata, no filters, no structured, string or
  object dtypes, no `lz4`/`bz2`/`lzma` compressors. Only `scale` and `translation` transformations are read
  (`identity` is skipped; a scale or translation given as a `path` leaves the level without a voxel size and
  `grid` then raises). No z plane or projection params; one array is one level.

## Example

`examples/figshare-27075514-jrc-mus-nacc-1-fib-sem.yaml`: CellMap `jrc_mus-nacc-1` on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw `em/fibsem-uint8/s0`, `zyx` 563×2442×2361 uint8, 4 nm, zstd
chunks of 128³. Label `labels/groundtruth/crop115/mito/s1`, 300³ uint8 instance ids in zstd chunks of 64³, 4 nm,
translation `[0, 8000, 6400]` nm, bound with `grid` = the raw: it opens as 563×2442×2361 with its voxel 0 at
raw index (0, 2000, 1600).

Tested on that data with `harness smoke`, `harness crop --n 4` and `harness preview`: the placed block equals
the stored array voxel for voxel (ids 0-9, 18.5 % foreground), every voxel outside it on the planes read is 0,
and in the overlays of the two crops aimed at an annotation the outlines follow the mitochondria of the EM.
`crop115/mito/s0` (2 nm, translation `[-1, 7999, 6399]` nm, half a 4 nm voxel off) is refused on the 4 nm grid
with the levels listed; `s2` opens on the EM's `s1` (8 nm, shift (0, 1000, 800)). zstd with `/` keys is the only
storage met on real data; `zlib`, `gzip`, `blosc`, uncompressed chunks, `.` keys, `F` order, big-endian and
multi-byte dtypes, missing chunks, crops sticking out of the grid on either side, micrometre units, a
multiscale-level transformation, `t` and `c` were checked against arrays written by zarr-python over a local
range server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
