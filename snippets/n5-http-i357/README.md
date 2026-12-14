# n5-http-i357

Reads one N5 dataset stored as plain objects under an HTTP(S) URL (public `s3://` included): `attributes.json`
and one object per block. It never lists the store. Block paths are computed from `attributes.json`, so it
works on a bucket that has no directory index, where the dataset URL itself and every `<dir>/` URL answer 404.
Besides the format it offers `params.grid`: a dataset that is an offset crop of another (a label block inside
its raw) is presented on that other dataset's voxel grid, so the two pair shape-for-shape.

- **URL.** Exactly one, either the dataset directory (`…/aic_desmosome-3.n5/em/fibsem-uint8/s0`, trailing
  slash or not) or its `attributes.json` object (`…/em/fibsem-uint8/s0/attributes.json`). Both open the same
  dataset. **Prefer the `attributes.json` form in a binding:** `harness fetch` and the prefetch of
  `harness stage` fetch every binding URL whole, and the directory URL is not an object (404), while
  `attributes.json` is one with validators. The URL must be a dataset, the directory whose `attributes.json`
  has `dimensions`, not a group: of a multiscale group (`…/em/fibsem-uint8`) bind one level (`…/s0`). A group
  URL raises an error that lists the group's datasets with their scales, as its `multiscales` attribute names
  them.
- **Metadata.** `attributes.json` must give `dimensions`, `blockSize`, a `dataType` of `uint8` to `uint64`,
  `int8` to `int64`, `float32` or `float64`, and a `compression` whose `type` is `raw`, `gzip` (zlib streams
  of `useZlib` included), `bzip2`, `xz`, `blosc` (any `cname` and shuffle) or `zstd` / `zstandard`. The
  `compressionType` string of N5 before 2.0 is read too. Anything else raises at open, naming what was found
  and what is read.
- **Order of the dimensions.** N5 counts `dimensions` with the first one fastest, x, y, z for a volume. The
  array is presented in the reverse order, z, y, x, which is the order numpy reads a block's bytes in:
  `dimensions` `[3736, 3233, 12101]` is the shape `(12101, 3233, 3736)`. Nothing is transposed.
- **Blocks.** An object `<dataset>/<i0>/<i1>/…` per block, named by its grid position in N5's order (`x/y/z`).
  Each starts with a header (mode, number of dimensions, the block's own size) followed by the compressed
  voxels, big-endian. Only mode 0 (default) is read; mode 1 (varlength, label multisets) and mode 2 (object)
  raise. The block's size is taken from its header, so both kinds of edge block are read: cut to the dataset
  (as n5-java writes) and whole with padding (as the COSEM stores have them).
- **Access.** Always `chunk`. `open_array` reads `attributes.json` only (and the grid dataset's, with `grid`).
  `read` fetches the block objects its region intersects, each whole, through `io.open` (`io.fetch` when the
  server gives no Content-Length or ignores Range), and decodes them whole, as the compressions require. A
  256×256 patch of one plane costs at most 25 objects of 64³ blocks or 9 of 128³ blocks. Up to 128 MiB of
  decoded blocks are kept per array, so neighbouring planes of the same blocks are not fetched or decoded
  again.
- **Missing blocks.** A block object the server answers **404** for is a block that was never written and
  reads as 0, as in N5. Only 404 means that; any other status raises. It is asked for once per array.
- **Axes.** The `axes` of the dataset's `transform` attribute when it has them and they are distinct letters
  of `czyx` (COSEM: `["z", "y", "x"]`); otherwise by rank, 2 → `yx`, 3 → `zyx`. Other ranks need
  `params.axes`.
- **Voxel size.** In nanometres, from the dataset's own attributes: `transform.scale` with `transform.units`
  (the COSEM / OpenOrganelle convention; its lists run in the presented order when `transform.order` is `C`,
  in N5's when it is `F`), else `pixelResolution` `{"dimensions": [x, y, z], "unit": …}` (the N5 viewer's
  convention, in N5's order). Units `nm`, `um` / `µm`, `mm` and `angstrom` (and their long names) are
  converted. `None` when neither is there, when a unit is missing or unknown (a bare `pixelResolution` list
  has none), or when a value is not a positive number. A group's attributes are not read for it.

## Params

- `grid` (optional): URL of another N5 dataset, in either URL form. The opened array then has the **grid
  dataset's shape**. Its voxel 0 sits at index `(translate − grid translate) / scale` per axis, from both
  datasets' `transform` attribute; inside its own extent it returns its stored voxels, everywhere else 0, and
  a part that sticks out of the grid is not reachable. Both datasets need `transform` with `scale`,
  `translate` and `units`, the scales must be equal and the shift a whole number of voxels; otherwise open
  raises, and the error states the scale and translate each dataset gives and the keys of its
  `attributes.json`. A read wholly outside the array's extent costs no request.
  **How to choose it:** set it on a label, to the URL of the raw it pairs with, at the level of the same
  voxel size. A label that is smaller than its raw or starts elsewhere needs it to pair at all
  (`harness smoke` reports `label … does not match raw …` without it), and a label of the raw's shape has
  its translate checked instead of assumed. The levels of one group do not all fit: the label's `s1` here is
  translated by 1008.5 voxels of the raw's `s1`, which the error says. Give the reason in the binding.
- `axes` (optional): one distinct `czyx` letter per dimension of the presented (reversed) array, when
  `transform.axes` is absent or wrong and the default by rank does not fit. The error for a rank without a
  default states the dimensions, their reversed shape and what `transform.axes` names. Give the reason in
  the binding.

No param needs `harness describe`: a wrong URL, `grid` or `axes` raises an error that says what the store
offers.

## Known limits

- **Outside a placed crop, "not annotated" reads as background.** With `grid`, a label that covers only a
  block of its raw returns 0 for the rest of the raw grid, and a harness crop drawn there gets an empty label
  although the structure may be present in the raw. Nothing in the dataset tells the two apart. Here the
  label block is 2017×1001×1868 of 12101×3233×3736 voxels, 2.6 % of the raw, so almost every random crop
  falls outside it: `harness crop --n 4` on the example binding skipped 40 draws as unlabelled and then made
  its 4 crops as drawn, all with an empty label. Restricting crops to the block is the harness's or the
  plan's work (the stage plan's `labelled` filter), not this reader's. `grid` works in both directions,
  though: binding the **raw** with `grid` = the label dataset (and the label without it) presents the raw on
  the label's grid, 2017×1001×1868, so that every crop lies in the annotated block. That binding was run as
  a test (below); whether a dataset is bound that way is the binding author's decision, with its reason.
- **Only `attributes.json` (or the directory URL) is in the binding's `urls`.** The harness knows sources
  from `urls`: `crop.json` validators and `harness stage`'s `derived_from` cover the `attributes.json`
  object, while the block objects and the `grid` dataset's `attributes.json` are read through `io` (counted,
  host-checked, validators in `io.validators`) but are not prefetched, so an offline re-stage from the cache
  cannot reach them.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`)
  makes an unwritten block an error, not 0.
- Each block object costs a HEAD and a GET, and is read and decoded whole even for one row.
- No `lz4` compression (N5 frames it the lz4-java way, which this snippet does not parse), no label
  multisets, no varlength or object blocks, no string or structured types.
- The placement and the voxel size come from the COSEM `transform` attribute (and `pixelResolution` for the
  voxel size). Other conventions (`resolution` / `offset` lists, `downsamplingFactors`, OME-NGFF
  `multiscales` transformations, a group's attributes) are not read: such a dataset opens with
  `voxel_size_nm` `None` and cannot be placed with `grid`.
- One array is one dataset: no pyramid, and no listing of a container's groups (the store has no index).

## Example

`examples/figshare-22802384-aic-desmosome-3-manual-organelles-fib-sem.yaml`: OpenOrganelle's
`aic_desmosome-3` on `janelia-cosem-datasets.s3.amazonaws.com`. The raw is `em/fibsem-uint8/s0`, `zyx`
12101×3233×3736 uint8 in blosc-zstd blocks of 64³, 4 nm isotropic; the label is
`labels/DSM-3_2-2_simple-seg/s0`, 2017×1001×1868 uint8 with ids 0 to 7 in blosc-zstd blocks of 128³, whose
`transform.translate` of (8068, 5656, 7472) nm puts its voxel 0 at index (2017, 1414, 1868) of the raw. The
label is bound with `grid` = the raw.

Tested on that data with `harness smoke` (ok, both arrays 12101×3233×3736, no warnings),
`harness describe --binding` (voxel size 4 nm on both; the label is empty on four of the five planes it
samples and has 3 ids with a median of 2 components each on the fifth, as semantic ids do) and
`harness crop --n 4`, `harness verify` and `harness preview`. The 4 crops are EM with an empty label, for the
reason given under known limits, and verify's only finding is that the issue's record block has no licence.
To see the label on the raw through the harness, the reverse binding (raw with `grid` = the label, both
2017×1001×1868) was cropped too: 4 crops from 4 draws, none rejected, and in `harness preview`'s overlays
the label outlines follow the membranes of the cell and its vesicles. Read directly, the label placed on the
raw's grid returns at raw index (z + 2017, y + 1414, x + 1868) exactly what the label dataset returns at
(z, y, x), and reads 0 across its low corner; overlaid on the EM in a yx, a zx and a zy plane, id 3 follows
the plasma membrane in all three, which is what shows that the x, y, z order, the block decoding and the
translate are right. The far edge blocks of both datasets are stored whole (64³ and 128³) and read at the
dataset's extent.

`raw`, `gzip`, zlib, `bzip2`, `xz`, `blosc` (zstd and lz4) and `zstd` blocks, all ten data types, cut and
padded edge blocks, missing blocks, a status other than 404, 2-D and 4-D datasets, `axes`, `transform` in
`C` and `F` order, `pixelResolution`, the units, `grid` placements (shifted, sticking out, a grid with its
own translate, unequal scales, a fractional shift, no transform), group URLs with and without `multiscales`,
and truncated blocks or blocks of another mode were checked against datasets written from the N5
specification over a local range server (zarr 3, the allowlisted version, writes no N5, so `blosc` is the
one compression met in files of another writer).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
