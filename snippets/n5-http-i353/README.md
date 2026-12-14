# n5-http-i353

Reads one N5 dataset stored as plain objects under an HTTP(S) URL (public `s3://` included): `attributes.json`
and one object per block. It never lists the store. Block paths are computed from `attributes.json`, so it works
on a bucket that has no directory index, where the dataset URL itself answers 404. Besides the format it offers
`params.grid`: a dataset that is an offset crop of another (a label block inside its raw) is presented on that
other dataset's voxel grid, so the two pair shape-for-shape.

- **URL.** Exactly one, either the dataset directory (`…/x.n5/em/fibsem-uint8/s0`, trailing slash or not) or
  its `attributes.json` object (`…/s0/attributes.json`). Both open the same dataset. **Prefer the
  `attributes.json` form in a binding:** `harness fetch` and the prefetch of `harness stage` fetch every binding
  URL whole, and the directory URL is not an object (404), while `attributes.json` is one with validators. The
  URL must be a dataset, the directory whose `attributes.json` holds `dimensions`, not a group above it: for a
  multiscale group `em/fibsem-uint8` bind `em/fibsem-uint8/s0`. A group URL raises an error that lists the
  datasets the group's `multiscales` (or N5-viewer `scales`) attribute names, each with its scale and
  translate, so the level is chosen from that error.
- **Metadata.** `attributes.json` must give `dimensions`, `blockSize`, a `dataType` of `uint8` … `uint64`,
  `int8` … `int64`, `float32` or `float64`, and a `compression` whose `type` is `raw`, `gzip` (zlib streams
  written with `useZlib` included), `bzip2`, `xz`, `blosc` (any codec and shuffle the blosc frame names) or
  `zstandard` (N5 1.x `compressionType` is read too). Anything else (`lz4`, a `string` or `object` dataType)
  raises at open, naming what was found.
- **Axis order.** N5 lists `dimensions` with the fastest-varying first, by convention x, y, z, and names a
  block `<x>/<y>/<z>` by its grid position in that order. The array is presented with the dimensions
  **reversed** (z, y, x), which is the order of a block's voxels read row by row, as zarr and numpy show an N5
  dataset: `dimensions [5285, 1302, 6566]` is shape `(6566, 1302, 5285)`.
- **Axes.** The dataset's own `transform.axes` when they are distinct `czyx` letters (the COSEM /
  OpenOrganelle attribute; listed in presented order when `transform.order` is `C`, in N5 order when it is
  `F`); otherwise by rank, 2 → `yx`, 3 → `zyx`. A dataset of another rank that names no axes needs
  `params.axes`, and the error gives its presented shape.
- **Blocks.** Each block object starts with the N5 header (mode, number of dimensions, the block's own size,
  big-endian) followed by the compressed voxels, big-endian. The size is taken from the header, so an edge
  block cut at the dataset's border (n5-java) and one padded to `blockSize` (zarr's N5 store, as in this
  bucket) both read. Only mode 0 is read; a varlength or object block raises.
- **Access.** Always `chunk`. `open_array` reads `attributes.json` only (and the grid dataset's, with `grid`).
  `read` fetches the block objects its region intersects, each whole, through `io.open` (`io.fetch` when the
  server gives no Content-Length or ignores Range), and decodes them; a compressed block cannot be entered in
  the middle. A 256×256 patch of one plane costs at most 25 objects of a 64³-blocked dataset and 9 of a
  128³-blocked one. Up to 128 MiB of decoded blocks are kept per array, so neighbouring planes of the same
  blocks are not fetched or decoded again.
- **Missing blocks.** A block object the server answers **404** for is a block that was never written and
  reads as 0, as in N5. Only 404 means that; any other status raises. It is asked for once per array.
- **Voxel size**, in nanometres. From `transform.scale` with `transform.units` when the dataset has them;
  otherwise from `pixelResolution` `{"dimensions": [...], "unit": ...}`, which is in N5 order (x, y, z) and is
  reversed. Units `nm`, `um` / `µm` / `micrometer`, `mm` and `angstrom` are converted. `None` when neither
  attribute is there, a unit is missing or is not a length this list knows (a bare `pixelResolution` list
  states none), or a value is not a positive number. No other convention (`resolution`, `downsamplingFactors`,
  OME-NGFF) is read.

## Params

Neither param needs any tool besides `harness smoke`: what a dataset offers is in the errors this snippet
raises.

- `grid` (optional): URL of another N5 dataset, in either URL form; normally the raw a label pairs with. The
  opened array then has the **grid dataset's shape**. Its voxel 0 sits at index
  `(translate − grid translate) / scale` per axis, from both datasets' `transform` attribute; inside its own
  extent it returns its stored voxels, everywhere else 0, and a part that sticks out of the grid is not
  reachable. Both datasets need `transform` `scale`, `translate` and `units`, the scales must be equal and the
  shift a whole number of voxels; otherwise open raises with both datasets' values. A read wholly outside the
  array's extent costs no request. **How to choose it:** set it on every label, to the URL of its raw, at the
  same level. A label smaller than its raw needs it to pair at all (`harness smoke` reports
  `label … does not match raw …` without it), and a label of the raw's shape has its translate checked instead
  of assumed. Coarser levels of a pair need not be placeable: here `s1` of the label is 364.5 and 86.5 voxels
  from `s1` of the raw in y and x, and open says so. Give the reason in the binding.

  The param works in the other direction too: set on the **raw**, with the label's URL, it presents the raw
  cut to the label's block (the label is then bound without `grid`), so that no crop can fall where nothing
  was annotated. See the first known limit.
- `axes` (optional): one `czyx` letter per dimension of the **presented** shape (N5's dimensions reversed),
  when the dataset's own axes or the default by rank are wrong or missing. The error for a wrong length gives
  the presented shape. Give the reason in the binding.

## Known limits

- **Outside a placed crop, "not annotated" reads as background.** With `grid` on a label that covers only a
  block of its raw, the rest of the raw's grid reads 0, and a harness crop drawn there gets an empty label
  although the structures are present in the raw. Nothing in the array tells the two apart. In the example the
  label block is 5 % of the raw's volume: of four test crops the two placed at random fell outside it, one of
  them on a cell, which it shows with an empty label, and the search for the two aimed at an annotation used
  all of its 40 skips. Whoever
  binds such a label should know that it is only valid inside its block; restricting samples to it is the
  plan's job (the `labelled` filter), or the binding's by setting `grid` on the raw instead.
- **Only `attributes.json` (or the directory URL) is in the binding's `urls`.** `crop.json` validators and
  `harness stage`'s `derived_from` cover that object, while the block objects and the `grid` dataset are read
  through `io` (counted, host-checked, validators in `io.validators`) but are not prefetched, so an offline
  re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`) makes
  an unwritten block an error, not 0.
- Each block object costs a HEAD and a GET, and is read whole even for one row.
- No `lz4` compression (N5 frames it in lz4-java's block stream) and no varlength or object blocks (label
  multisets, strings).
- No pyramid: one dataset is one resolution level. A multiscale group's levels are separate URLs.
- Placement reads only the COSEM `transform` attribute. A dataset that states its offset another way (`offset`
  with `resolution`) is not placed; the error lists what it has.

## Example

`examples/figshare-22802474-aic-desmosome-2-manual-organelles-fib-sem.yaml`: the OpenOrganelle store
`aic_desmosome-2.n5` on `janelia-cosem-datasets.s3.amazonaws.com`. Raw `em/fibsem-uint8/s0`, `zyx`
6566×1302×5285 uint8, blosc-zstd blocks of 64³; label `labels/DSM-2_WG_simple-seg_DSM-ER-KRT-PM-endo/s0`,
1584×447×3217 uint8 with values 0–5, blosc-zstd with bitshuffle, blocks of 128³; both 8 nm isotropic. The label
is bound with `grid` = the raw and opens as 6566×1302×5285 with its voxel 0 at index (3264, 729, 173).

Tested on that data with `harness smoke`, `harness crop --n 4`, `harness verify` and `harness preview`. Read
through the snippet, one label block and one raw block equal the same objects downloaded and decoded apart from
it, in the label's own index and on the raw's grid; label outlines drawn over the raw on a z plane and on a y
plane through the block follow the cell boundaries and organelles (id 4 is by far the most frequent and runs
along the cell boundaries there; the id order remains undocumented), which confirms the axis order and the
shift. Outside the binding: the raw with `grid` = the label opens as 1584×447×3217 and returns the raw's voxels
at the shifted index; `labels/er_seg/s0` (4 nm, gzip, blocks of 256³) opens as 13132×2604×10570 and reads; the
group URL `em/fibsem-uint8` raises with its levels listed. `harness verify` passed every check but
`crop.json has no licence`: the issue's record block carries no licence.

Blosc (zstd) and gzip are the compressors met on real data. `raw`, zlib, `bzip2`, `xz`, `zstandard` and
blosc-lz4, multi-byte and float dataTypes (big-endian), cut and padded edge blocks, missing blocks, ranks 2 and
4, `transform.order` `F`, `pixelResolution` and unit conversion, clipped placements and every refusal above
were checked against datasets written from the N5 specification over a local range server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
