# n5-http-transform-grid-krokicki-521

Reads one dataset of an N5 container stored as plain objects under an HTTP(S) URL (a public S3 or GCS bucket over
https included): the dataset's `attributes.json` and one object per block, `<dataset>/<x>/<y>/<z>`. What it adds
to `n5-http-krokicki-244` is the `transform` attribute that the COSEM/CellMap N5 containers write, and with it
`params.grid`: a dataset that is an offset block of another (a label inside its raw) is presented on that
dataset's voxel grid, placed by the `scale` and `translate` both state, so the two pair shape for shape. It never
lists the store: block keys are computed from `attributes.json`, so it works on a bucket with no directory index.

- **URL.** Exactly one: the dataset's directory (`…/em/fibsem-uint8/s0`, trailing slash or not) or its
  `attributes.json` (`…/s0/attributes.json`). Both open the same array. **Prefer the `attributes.json` form in a
  binding:** `harness fetch` and the prefetch of `harness stage` fetch every binding URL whole, and the directory
  is not an object (404), while `attributes.json` is one with validators. The URL names a dataset, not a group.
- **Which dataset.** A URL that is no dataset says what is there instead. For a group (`…/em/fibsem-uint8`: an
  `attributes.json` without `dimensions`) the error lists the datasets under it with their `attributes.json` URL,
  data type, shape, voxel size and translate: those the group's `multiscales` name, the `s<N>` its `scales`
  promise, and the subdirectories of a directory index where the server has one (a bucket has none). For a dataset
  that does not exist (404) it lists those of the group above.
- **Metadata.** `dimensions`, `blockSize`, `dataType` (`uint8` … `int64`, `float32`, `float64`) and `compression`
  (`raw`, `gzip` as a gzip member or a zlib stream, `bzip2`, `xz`, `zstd`, `blosc`). Anything else raises at open,
  naming what was found and what is read.
- **Axes.** N5 counts its dimensions x, y, z and stores x fastest. The array is presented reversed: `zyx` for
  three dimensions, `yx` for two. Any other number of dimensions, or an `axes` attribute (on the dataset or the
  group above it) that names them otherwise than x, y, z, raises: `n5-http-krokicki-244` reads those with its
  `axes` param. Blocks are big-endian; the array reports the native byte order.
- **Where the dataset lies.** `transform`: `{"axes": ["z", "y", "x"], "scale": […], "translate": […], "units":
  ["nm", …]}`, each list in the order of its own `axes` (read by name, so either order works), on the dataset's
  `attributes.json` or, for its `path`, in the first `multiscales` entry of the group above it. Voxel `i` of an
  axis lies at `scale · i + translate`. Units nm, µm, mm and Å are known; no `translate` is 0.
- **Voxel size.** `transform.scale` in nm. Without a transform this snippet can read, the N5 viewers' convention
  as `n5-http-krokicki-244` reads it: `pixelResolution` (`{"dimensions": [x, y, z], "unit": "nm"}`) times the
  dataset's `downsamplingFactors`, from the dataset, or the group's `pixelResolution` times the entry of its
  `scales` that a dataset named `s<N>` has. `None` when nothing states it.
- **Missing blocks.** A block object the server answers **404** for was never written and reads as 0, as in N5.
  Only 404 means that; any other status raises.
- **Edge blocks.** A block is read at the size its own header gives. One stored at the full `blockSize` past the
  array's edge (this dataset's are) is cut to the array.
- **Reads.** `open_array` reads the dataset's `attributes.json` and the group's (one directory up; absent is
  fine), the same two for `grid`, and no block. `read` fetches the block objects under its region. `blosc` and
  `zstd` blocks are fetched whole (163 KB for a 64³ EM block here, 4 KB for a 128³ label block); of a `raw`,
  `gzip`, `bzip2` or `xz` block only the start is fetched and inflated, as far as the planes a read needs. Up to
  256 MiB of decoded blocks are kept over all the arrays a process has open, most recently used first, so
  neighbouring planes cost nothing more.
- **Access.** `plane` when one y-x plane of the stored dataset lies in at most 128 block objects that all fit in
  that cache, and one plane of the presented array is at most 256 MiB; otherwise `chunk`. The label of the example
  is `plane` (8 × 15 blocks of 128³, 240 MiB decoded, 0.5 MB fetched, 9 s for the first plane and nothing more
  for the other planes of the same blocks), also on the grid of its raw: a whole plane costs the label's own blocks and the rest is filled
  in. The EM (51 × 59 blocks a plane) is `chunk`.

## Params

Chosen from the binding and this snippet's own errors; nothing else is needed.

- `grid` (optional): URL of another N5 dataset, in either URL form; normally the raw dataset a label pairs with.
  The opened array then has the **grid dataset's shape**, and its voxel 0 sits at grid index
  `(translate − grid translate) / scale`, from the two datasets' `transform`. Inside its own extent the array
  returns its stored voxels, everywhere else 0 (N5 has no fill value); a part that sticks out of the grid is cut
  off, and a read wholly outside the dataset costs no request. The grid's blocks are never read. Open raises
  unless both datasets state a `transform`, with the same scale (to 1 part in 10⁶) and a shift that is a whole
  number of voxels (to 10⁻⁴ voxel), and a part of the dataset lies on the grid.
  **How to choose it:** bind the label's dataset that has the raw dataset's scale, and give the raw dataset's URL
  as `grid`. If the pair does not fit, the error lists every dataset of both multiscale groups with its scale and
  translate, e.g. for `labels/DSM-3_2-2_simple-seg/s1` on `em/fibsem-uint8/s0`: `… has scale 8 nm along z,
  params.grid … has 4 … datasets of …/DSM-3_2-2_simple-seg (nm, in the order z, y, x): s0: scale [4.0, 4.0, 4.0],
  translate [8068.0, 5656.0, 7472.0]; s1: scale [8.0, 8.0, 8.0], translate [8070.0, 5658.0, 7474.0]; …`: take the
  one whose scale is the grid's (`s0`). A dataset is never resampled onto a grid; that would be this reader
  changing the data. Use `grid` also for a label that already has its raw's shape, so the placement is checked
  instead of assumed. Without `grid` the dataset opens at its own extent. Give the reason in the binding.

## Known limits

- **Outside a placed block, "not annotated" reads as background.** With `grid`, a label that covers a block of
  its raw returns 0 on the rest of the raw's grid, and a crop drawn there has an empty label although the
  structure may be in the raw. Nothing in the array tells the two apart; the label is valid only inside its block
  (2.6 % of the raw's voxels in the example). `harness crop` aims every other crop at an annotation and finds them
  here because the label is `plane` access: it searches the whole label plane of a drawn z, which costs nothing
  outside the block's z range and the block's own objects inside it. `harness describe --binding` measures the
  central 1024 × 1024 pixels of a few planes and reports an empty label on those outside the block.
- **Coarser levels of an offset block may not fit their raw's.** COSEM's `translate` moves by half the difference
  in voxel size per level, the same for both groups, so a label level is a whole number of voxels from the raw
  level of its scale only where the block's offset divides by that voxel size: here only `s0` fits (2017, 1414
  and 1868 voxels of 4 nm); `s1` lies 1008.5 voxels of 8 nm from the EM's `s1` along z and is refused.
- **Voxel centre or corner.** `transform` does not say which point of a voxel `translate` names. The placement
  only compares two datasets of the same scale, so it holds under either reading as long as both use the same one.
- **Only the dataset's `attributes.json` is in the binding's `urls`.** The group's `attributes.json`, the block
  objects and the `grid` dataset's two documents are read through `io` (counted, host-checked, validators in
  `io.validators`) but are not prefetched, so an offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`) makes an
  unwritten block an error, not 0. (For the group's `attributes.json` alone, 403 is read as absent.)
- **A read deep in a `gzip`, `bzip2` or `xz` block pays for the block up to there**; a `blosc` or `zstd` block
  is always paid whole. The format has no index into a block.
- Default-mode blocks only: no varlength or object blocks (header mode 1, 2), no `lz4`, no string or object
  `dataType`. A gzip block of several members is read to the end of its first.
- x, y(, z) only: no channel axis and no `axes` param (`n5-http-krokicki-244` has one, and no `grid`). One dataset
  is one resolution level; no pyramid is read. Only `transform` places a dataset: `pixelResolution`, `resolution`
  with `offset`, and OME-NGFF `coordinateTransformations` state no placement this snippet reads, and `grid` then
  raises with the attributes it found.
- The id → class map of a label is not in the N5 attributes and is not read; values come back as stored.
- Each block object costs a HEAD before its first range.

## Example

`examples/figshare-22802384-aic-desmosome-3-manual-organelles-fib-sem.yaml`: COSEM `aic_desmosome-3` on
`janelia-cosem-datasets.s3.amazonaws.com`, container `aic_desmosome-3.n5`.

| object | says | presented |
|---|---|---|
| `em/fibsem-uint8/attributes.json` (a group) | `multiscales` s0 … s8, `pixelResolution` 4 nm, `axes` x, y, z | not a dataset: the error lists `s0` … `s8` |
| `em/fibsem-uint8/s0/attributes.json` | dimensions 3736 × 3233 × 12101, blockSize 64³, uint8, blosc (zstd); transform scale 4 nm, translate 0 | `zyx` 12101 × 3233 × 3736, 4 nm, `chunk` |
| `labels/DSM-3_2-2_simple-seg/s0/attributes.json` | dimensions 1868 × 1001 × 2017, blockSize 128³, uint8, blosc (zstd, bitshuffle); transform scale 4 nm, translate (z, y, x) 8068, 5656, 7472 nm | alone: `zyx` 2017 × 1001 × 1868; with `grid` = the EM `s0`: 12101 × 3233 × 3736, its voxel 0 at index (2017, 1414, 1868), `plane` |

Tested on that data:

- `harness smoke` on the example: ok, no warnings, raw and label both `[12101, 3233, 3736]`, 2.6 MB fetched.
- Against the same block objects fetched with curl and decoded by hand (N5 header, blosc): a whole label plane
  (z 3017 of the grid, ids 0, 1, 2, 3, 4, 5, 7) equals the stored plane 1000 inside the box and is 0 everywhere
  outside it, edge blocks padded to 128 cut at the array; a 300 × 300 EM patch over 30 blocks is equal; strided,
  reversed and integer reads agree with the plane.
- `harness crop --n 4` (20 MB fetched in 44 s; 22 draws skipped as unlabelled, two crops aimed at an annotation),
  `harness verify` and `harness preview`: PNGs, boxes and filters pass (verify's one complaint is `crop.json has
  no licence`, which is the issue's record block having no `license`), and in the overlays the label outlines
  follow the plasma membranes and the desmosome plaques of the EM, which is what says zyx and the placement by
  `translate` are right.
- `harness describe --binding --planes 7`: the label is empty on the six planes outside z 2017 – 4033, and on the
  one inside it (z 2593) holds 4 ids between 1 and 7 with a median of 3.5 components each (semantic ids).
- The errors: the EM group URL of the issue's draft lists its datasets; the label's `s1` on the EM's `s0` (another
  scale) and its `s3` on the EM's `s3` (252.125 voxels off) are refused with every level of both groups listed; a
  dataset that does not exist (`…/DSM-3_2-2_simple-seg/s9`) lists its siblings.

Only blosc (zstd) blocks of uint8 are met on this data. The other compressions and data types, big-endian
multi-byte values, missing blocks, a `transform` only in the group's `multiscales`, µm units, the
`pixelResolution` fallback, two dimensions, blocks sticking out of the grid on either side, the `access` rule and
every error above were checked against datasets written by hand over the harness's local range server, each
placed read compared with numpy.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
