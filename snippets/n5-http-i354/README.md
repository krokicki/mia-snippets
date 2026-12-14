# n5-http-i354

Reads one N5 dataset, which is one scale level of an N5 group, stored as plain objects under an HTTP(S) URL
(public `s3://` included): its `attributes.json` and one object per block. It never lists the store. Block
names are computed from `attributes.json`, so it works on a bucket that has no directory index, where the
dataset URL itself answers 404. Besides the format it offers `params.grid`: a label dataset is presented on
its raw's voxel grid, with its voxel size and `translate` checked against the raw's instead of assumed.

- **URL.** Exactly one, either the dataset directory (`…/jrc_cos7-11.n5/em/fibsem-uint16/s0`, trailing slash
  or not) or its `attributes.json` object. Both open the same dataset. **Prefer the `attributes.json` form in
  a binding:** `harness fetch` and the prefetch of `harness stage` fetch every binding URL whole, and the
  directory URL is not an object (404), while `attributes.json` is one with validators. No `n5://` prefix.
- **A group is not read.** The URL of an N5 group (`…/em/fibsem-uint16`, whose `attributes.json` has no
  `dimensions`) or of nothing raises an error that names the datasets under it: those its `multiscales`
  lists, else `s0`, `s1`, … as far as they answer, each with its shape as presented (`zyx …`), `dataType`
  and voxel size. That error is how a level is chosen (see Params).
- **`attributes.json`.** `dimensions` and `blockSize` (positive integers, 2 to 4 of them), `dataType` (one of
  `uint8`, `uint16`, `uint32`, `uint64`, `int8`, `int16`, `int32`, `int64`, `float32`, `float64`) and
  `compression.type` (or the older plain `compressionType`). Anything else raises at open, naming
  what was found.
- **Blocks.** Block `(i0, i1, …)` of the grid is the object `<dataset>/<i0>/<i1>/…`, in N5's dimension order
  (x first). It starts with the N5 block header, all big-endian: mode (uint16), number of dimensions
  (uint16), the block's own size per dimension (uint32 each), and in mode 1 the number of elements (uint32).
  The voxels follow, through the dataset's compression, big-endian with the first dimension fastest. The
  block's size is taken from its header, not from `blockSize`: N5 writers cut an edge block at the dataset's
  end, others (the COSEM stores) pad it to `blockSize`, and both read correctly. Mode 0, and mode 1 when it
  holds a full block; mode 2 (objects) raises.
- **Compression.** `raw`, `gzip` (a gzip or, with `useZlib`, a zlib stream; told by the stream itself),
  `bzip2`, `xz`, `zstd` / `zstandard` and `blosc`. `lz4` raises at open. A block that does not decode to
  exactly its header's size raises, naming the object.
- **Missing blocks.** A block object the server answers **404** for was never written and reads as 0, as in
  every N5 reader. Only 404 means that; any other status raises. It is asked for once per array.
- **Axes.** N5's dimensions reversed: `yx`, `zyx` or `czyx` for 2, 3 or 4 dimensions (x, y[, z[, channel]]
  stored). `dimensions` `[8750, 1200, 12664]` is the array `zyx` 12664 × 1200 × 8750. A `transform.axes`
  that names another order than that raises, because the file then contradicts the N5 convention and the
  snippet does not guess which is right.
- **Voxel size**, in nm, from the dataset's own `attributes.json`: `transform` (`axes`, `scale`, `units`, the
  COSEM / OpenOrganelle layout, in the presented order), else `pixelResolution` `{dimensions, unit}` (N5
  viewer layout, x first). Units nm, µm (`um`, `micrometer`, `micron`), mm and angstrom are converted.
  `None` when neither is there, when the unit is missing or unknown (a bare `pixelResolution` list has
  none), or when `pixelResolution` stands beside `downsamplingFactors` other than 1 (writers disagree on
  whether it is then the level's voxel size or the full resolution's).
- **`translate` is not applied to the voxels.** A dataset is an array of voxels by index, and a reader does
  not resample. Without `grid` the `transform.translate` is not looked at. With `grid` it places the array to
  the nearest voxel (below).
- **Access.** Always `chunk`. `open_array` reads `attributes.json` only (and the grid dataset's, with
  `grid`). `read` fetches the block objects its region intersects, each whole, through `io.open` (`io.fetch`
  when the server gives no Content-Length or ignores Range), and decodes each whole, as its compression
  requires. Up to 128 MiB of decoded blocks are kept per array, so neighbouring planes of the same blocks are
  not fetched again. A 256×256 patch of one plane of 96³ blocks costs 9 to 16 block objects.

## Params

- `grid` (optional): URL of another N5 dataset, in either URL form; normally the raw a label pairs with. The
  opened array then has **that dataset's shape**. Both datasets must state `transform` with `axes`, `scale`,
  `translate` and `units`, and must have the same voxel size. The array's voxel 0 sits at index
  `round((translate − grid translate) / voxel size)` per axis; inside its own extent it returns its stored
  voxels, everywhere else 0, and a part that sticks out of the grid is not reachable. A read wholly outside
  the array's extent costs no request. What is left of the shift after rounding, at most half a voxel, stays:
  level `s1` of a pyramid made by 2× downsampling is centred a quarter of its voxel off a full-resolution
  volume of the same voxel size (`translate` 2 nm against 0 at 8 nm), goes to shift 0, and its voxel `k` is
  presented at the raw's voxel `k`.
  **How to choose it:** set it on every label, to the URL of its raw. A label that is an offset crop of its
  raw needs it to pair at all (`harness smoke` reports `label … does not match raw …` without it), and a
  label of the raw's shape has its voxel size and translate checked instead of assumed. When the label's
  level has another voxel size than the raw, the error lists the levels beside it with their voxel sizes:
  bind the one that has the raw's. Give the reason in the binding.

There is no param for the level: the URL names it. **How to choose the level:** bind the group URL (the
record's `…/labels/mito_seg`); `harness smoke` then fails with an error listing each level's URL, shape,
dataType and voxel size. Take the raw at the level the record's shape and voxel size name, and each label at
the level that has the raw's voxel size and dimensions.

## Known limits

- **A server that answers 403 instead of 404 for a missing key** (an S3 bucket without public `ListBucket`)
  makes an unwritten block an error, not 0. `janelia-cosem-datasets` answers 404.
- **"Not written" and "background" both read as 0.** A missing block, the part of a grid outside a placed
  label, and a label's background are all 0, and a block that failed to upload cannot be told from one that
  was never written.
- **Each block object costs a HEAD and a GET, one after the other**, and is fetched and decoded whole even
  for one row (0.7 MB gzip for a 96³ uint16 EM block of jrc_cos7-11; 0.6 KB for an empty 64³ label block).
  Wide reads are slow: the 1024×1024 window of `harness describe --binding` is 64 objects a plane at 128³
  blocks and 256 at 64³, and its 5 planes of three labels took 4 min 53 s.
- **Only `attributes.json` (or the directory URL) is in the binding's `urls`.** The harness knows sources
  from `urls`: `crop.json` validators and `harness stage`'s `derived_from` cover that object, while the block
  objects and the `grid` dataset's `attributes.json` are read through `io` (counted, host-checked, validators
  in `io.validators`) but are not prefetched, so an offline re-stage from the cache cannot reach them.
- **The sub-voxel part of `translate` is not corrected** (see `grid`): nothing is resampled.
- A dataset of 4 dimensions is taken as x, y, z, channel. No 5 dimensions, no time axis, no `lz4`, no
  varlength or object blocks, no N5 `string` data.
- A voxel size the dataset itself does not state is not looked for in its group (`pixelResolution` or
  `multiscales` of the parent).
- One array is one level: no pyramid.

## Example

`examples/figshare-13120265-jrc-cos7-11-organelles-fib-sem.yaml`: the COS-7 FIB-SEM volume jrc_cos7-11 on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw `em/fibsem-uint16/s0` (zyx 12664 × 1200 × 8750, uint16, gzip
blocks of 96³, 8 nm) with the three segmentations at their 8 nm level `s1`, each bound with `grid` = the raw:
`labels/mito_seg/s1` (uint16, 128³), `labels/er_seg/s1` (uint8, 128³) and `labels/mito-mem_seg/s1` (uint16,
64³). Their `s0` is 4 nm, twice the raw's grid, and `grid` refuses it with the list of levels.

Tested on that data:

- `harness smoke`: ok, shapes `[12664, 1200, 8750]` for the raw and all three labels, no warnings,
  7,575,151 bytes.
- **Against an independent copy.** The same EM is also an OME-Zarr (`jrc_cos7-11.zarr/recon-1/em/fibsem-uint16/s0`,
  zstd, 256³). Four regions read through this snippet and through `zarr2-http` are equal voxel for voxel: a
  256×256 patch of z 6000, a z–x slab, a 3D box, and the far corner of the last plane (z 12663, y 1100–1199,
  x 8600–8749), which lies in the padded edge blocks. That is what shows the x/y/z block naming, the reversed
  axes, the byte order and the edge handling are right.
- `harness describe --binding` (5 planes, 78.9 MB): raw p1 209, p50 232, p99 510 at z 6332. `mito_seg` has 2
  to 12 ids a plane (133 to 616), `er_seg` 1 to 3 ids a plane (3 to 107, each in up to 209 components),
  `mito-mem_seg` 16 to 76 ids a plane (16 to 616, its largest id on each plane the largest of `mito_seg`
  there). All three hold object ids, not class ids, and are bound as instance labels; the binding's reasons
  give the numbers.
- `harness crop --n 4` (4 crops from 5 draws, 1 rejected as unlabelled, 44.4 MB, 42 s), then `harness verify`
  (its only finding is that the issue's record block has no licence) and `harness preview`: the ER outlines
  follow the thin cisternae inside the cell and the mitochondrion's outline and membrane ring sit on a
  mitochondrion, none of them in the resin above the cell.

Every `dataType` with every compression (`raw`, gzip, zlib, `bzip2`, `xz`, `zstd`, `blosc`), edge blocks cut
and padded, missing blocks, 2 and 4 dimensions, both URL forms, the voxel size sources and units, the errors
for a group, a missing URL, bad metadata and corrupt or truncated blocks, and `grid` placements (a quarter
voxel, a whole-voxel offset crop sticking out of the grid, another voxel size, no transform) were checked
against datasets written by a reference encoder over a local range server (149 cases).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
