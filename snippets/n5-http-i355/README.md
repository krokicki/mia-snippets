# n5-http-i355

Reads one dataset of an N5 container (one array; for a multiscale group, one level of it) stored as plain
objects under an HTTP(S) URL (public `s3://` included): `attributes.json` and one object per block. It never
lists the store. Block names are computed from `attributes.json`, so it works on a bucket that has no
directory index.

- **URL.** Exactly one: the dataset's directory (`…/X.n5/labels/mito_seg/s1`, trailing slash or not) or its
  `attributes.json` object (`…/X.n5/labels/mito_seg/s1/attributes.json`). Both open the same dataset.
  **Prefer the `attributes.json` form in a binding:** it is an object with validators, the directory URL is
  not (404 on S3), and `harness fetch` and the prefetch of `harness stage` fetch every binding URL whole.
  The URL must name the dataset itself, the directory whose `attributes.json` has `dimensions`. A group's URL
  (the multiscale group `…/mito_seg`, or the container) raises, and the error lists the datasets the group's
  attributes name (`multiscales[].datasets[].path`, or `scales` as `s0`, `s1`, …), each with its axes, shape,
  dtype and voxel size, so a level can be chosen from the error alone. A group that names none says so: an N5
  group cannot be listed over plain HTTP.
- **Order of the dimensions.** N5 stores an array with its first dimension varying fastest and names its
  dimensions x, y, z by convention. The array is presented **reversed**: `dimensions` `[9375, 1000, 7584]`
  (x, y, z) is shape `(7584, 1000, 9375)` with axes `zyx`. That is the order of a Zarr, HDF5 or TIFF array of
  the same volume, so an N5 label pairs with an OME-Zarr raw without a transpose.
- **Axes.** In this order: `params.axes`; the names the dataset states, `transform.axes` (COSEM/OpenOrganelle:
  listed z, y, x, the presented order, unless `transform.order` is `"F"`) or `axes` (listed in N5 order);
  else `zyx` for three dimensions and `yx` for two, by the x, y, z convention. A dataset of four dimensions
  that names no axes raises and asks for `params.axes`. Names must be distinct letters of `c z y x` with `y`
  and `x` among them; a `t` axis, or five dimensions, raises (the harness has no time axis and this snippet
  has no param that picks a timepoint).
- **Voxel size.** `transform.scale` with `transform.units`, one per axis; else `pixelResolution`
  (`{"dimensions": [x, y, z], "unit": …}`) times `downsamplingFactors` where the dataset has them (the N5
  viewer's convention for a level). Units read: nm, µm (`um`, `µm`, `micron`, `micrometer`), mm, cm, m,
  angstrom, with plurals. Reported per spatial axis in nm; `None` when neither is there, or the unit is
  missing or not one of those (a bare `pixelResolution` list has no unit). When both are there, `transform`
  is taken.
- **A stored offset is not applied.** `transform.translate` (and any other offset) is ignored: `read`
  returns the stored voxels at their own index, and a label pairs with its raw index to index. Whether that is
  right is the binding's to decide and to state. In the tested dataset it is: level s1 of a label says
  translate 2 nm against the EM's translation 0, a quarter of the 8 nm voxel, which is the shift of the centre
  of 2 × 2 × 2 averaged s0 voxels and not a displacement that any whole-voxel index could remove (see the
  example). An offset of a voxel or more would have to be handled by a binding that knows it; this snippet
  has no param that places an array on another grid.
- **`attributes.json`.** `dimensions` and `blockSize` (positive integers, one length), `dataType` one of
  `uint8`, `uint16`, `uint32`, `uint64`, `int8`, `int16`, `int32`, `int64`, `float32`, `float64`, and
  `compression.type` (or the old `compressionType` string) one of `raw`, `gzip` (the stream's own header says
  whether it is gzip or zlib, so `useZlib` is not needed), `bzip2`, `xz`, `zstd`, `blosc`. Anything else
  raises at open, naming what was found.
- **Blocks.** A block's object is `<dataset>/<i0>/<i1>/…`, its block index in N5 order (`s1/<x>/<y>/<z>`).
  Each is a big-endian header (mode, number of dimensions, the size the block holds per dimension) followed
  by the compressed values, big-endian. The array reports the native byte order. A block at the array's edge
  may be stored cut there or at full `blockSize`; the header says which, and both are read. A block whose
  header or decoded length does not fit raises, naming the object. Only plain blocks (mode 0) are read.
- **Missing blocks.** A block object the server answers **404** for was never written and reads as 0 (N5 has
  no fill value). Only 404 means that; any other status raises. It is asked for once per array.
- **Access.** Always `chunk`. `open_array` reads `attributes.json` only. `read` fetches the block objects its
  region intersects, each whole (the compression cannot be entered in the middle), and returns exactly the
  region asked for. Up to 256 MiB of decoded blocks are kept per array, so neighbouring planes of the same
  blocks are not fetched again. A 256 × 256 patch of one plane of 256³ blocks costs at most 4 block objects.

## Params

- `axes` (optional): the axis letters of the presented array, one of `c z y x` per dimension, **in reversed
  N5 order** (the last N5 dimension first): `czyx` for `dimensions` `[x, y, z, c]`. **How to choose it:**
  leave it out. Set it only when open raises for a four-dimensional dataset that names no axes (the error
  gives the dimensions, forwards and reversed, to assign the letters to; which dimension is the channel is
  what the dataset's documentation or its sizes say, e.g. the one of length 2 or 3), or when the names the
  dataset states are wrong. A value that does not fit raises with the same dimensions. Give the reason in the
  binding.

There is no param for the level: the level is the dataset the URL names (`…/s0`, `…/s1`). To see which
levels a multiscale group has, bind the group's URL: `harness smoke` fails with an error that lists each
level's URL, axes, shape, dtype and voxel size. A label and the raw it pairs with must be read at the same
voxel size and shape.

## Known limits

- **One array is one dataset.** No pyramid, no group, no listing: the URL has to be known.
- **Offsets are ignored**, as above. A label whose grid starts elsewhere than its raw's is not placed.
- **"Not written" and background both read as 0.**
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`)
  makes an unwritten block an error, not 0.
- Each block object costs a HEAD and a GET and is decoded whole even for one row: 16.8 MB for a 256³ uint8
  block, 33.5 MB for uint16, 67 MB for uint32. Label blocks compress well (mito_seg s1: about 170 kB a
  block), dense image blocks do not.
- No `lz4` (N5 frames it in the lz4-java block stream, for which the allowlist has no decoder), no
  `varlength` or `object` blocks (mode 1 and 2: label multisets, strings), no `string` data type.
- No `t` axis and no more than the four axes `c z y x`.
- **Only `attributes.json` (or the directory URL) is in the binding's `urls`.** `crop.json` validators and
  `harness stage`'s `derived_from` cover that object; the block objects are read through `io` (counted,
  host-checked, validators in `io.validators`) but are not prefetched, so an offline re-stage from the cache
  cannot reach them.

## Example

`examples/figshare-13120280-jrc-hela-1-organelles-fib-sem.yaml`: the COSEM/OpenOrganelle HeLa cell
`jrc_hela-1` on `janelia-cosem-datasets.s3.amazonaws.com`. The raw is the FIB-SEM OME-Zarr level s0 (zyx
7584 × 1000 × 9375, uint8, 8 nm), read by `ome-zarr2-http`. The labels are level s1 of the six
`jrc_hela-1.n5/labels/<class>_seg` multiscales (mito, nucleus, er, endo, pm, vesicle; uint16, uint8, uint8,
uint16, uint8, uint32; 256³ gzip blocks), read by this snippet: s1 is the level on the raw's grid
(`dimensions` `[9375, 1000, 7584]`, 8 nm); s0 is 4 nm and twice the raw's shape.

Tested on that data:

- `harness smoke`: ok, raw and all six labels 7584 × 1000 × 9375, no warnings.
- `harness crop --n 4` (4 crops from 4 draws, 42 MB fetched), then `harness verify` (its only finding is that
  the issue's record block has no licence) and `harness preview`: the plasma membrane outline lies on the
  cell's edge and the ER, endosome and mitochondria outlines on those organelles, which is what shows that
  the reversed order, the block index order and the big-endian decoding are right.
- **Index-to-index pairing of s1 with the EM**, the question the 2 nm translate raises: over four 112³ boxes
  rich in mitochondria, the correlation between the EM and the `mito_seg` mask is strongest with no shift
  along each of z, y and x (mean −0.083 at 0, −0.081 to −0.071 at ±1 voxel, falling off beyond).
- **What the ids are.** Read whole at level s4 (948 × 125 × 1171), every `_seg` array holds many ids, one
  per connected object (mito 799, nucleus 9, er 157, endo 15522, pm 158, vesicle 560 at s4 and ids up to
  100307 at s1), and `harness describe --binding` finds a median of one connected component per id for
  endo and vesicle. All six are therefore bound as instance ids; the record's `semantic-ids` for nucleus and
  er came from single blocks that held one id each.
- A group URL (`…/labels/mito_seg`) raises with its five levels listed; the container's `labels` group, whose
  attributes name nothing, and a missing dataset raise saying so.

Every compression (`raw`, `gzip`, zlib, `bzip2`, `xz`, `zstd`, `blosc`) with every data type, cut and
full-size edge blocks, missing blocks, the block object names and the cache, two and four dimensions,
`params.axes`, the axis and voxel size conventions above, group errors and corrupt or mismatched blocks were
checked against containers written from the N5 specification over a local range server. Only `gzip` was
met in real data.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
