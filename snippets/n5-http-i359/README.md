# n5-http-i359

Reads one N5 dataset (one array; in a multiscale group, one scale level such as `s4`) stored as plain objects
under an HTTP(S) URL (public `s3://` included): the dataset's `attributes.json` and one object per block. It
never lists the store. Block names are computed from `attributes.json`, so it works on a bucket that has no
directory index, where the dataset URL itself answers 404.

- **URL.** Exactly one, either the dataset directory (`…/em/fibsem-uint16/s4`, trailing slash or not) or its
  `attributes.json` (`…/em/fibsem-uint16/s4/attributes.json`). Both open the same dataset. **Prefer the
  `attributes.json` form in a binding:** `harness fetch` and the prefetch of `harness stage` fetch every
  binding URL whole, and the directory URL is not an object (404), while `attributes.json` is one with
  validators.
- **A group is not a dataset.** N5 groups have an `attributes.json` too, without `dimensions`. Bound to a
  group, the snippet raises an error that names the group's datasets, each with its shape (as presented), data
  type and voxel size. A store over https cannot be listed, so the names are the ones the group's attributes
  give: the `path`s of `multiscales[].datasets` (COSEM's layout), else `s0`, `s1`, … for each entry of
  `scales` (the N5 viewer's layout); each one's `attributes.json` is looked up (at most 12). A group whose
  attributes name nothing says so, and the dataset's path then comes from the record.
- **`attributes.json`.** `dimensions` and `blockSize` (positive integers, one per dimension), `dataType` one
  of `uint8`, `uint16`, `uint32`, `uint64`, `int8`, `int16`, `int32`, `int64`, `float32`, `float64`, and
  `compression.type` (or N5 1.x's `compressionType`). Anything else raises at open, naming what was found.
- **Axes.** N5 lists dimensions fastest first, x, y, z, and names a block `<dataset>/<x>/<y>/<z>` by its grid
  position. The array is presented with the dimensions **reversed**: `dimensions` `[469, 313, 457]` opens as
  shape `(457, 313, 469)` with axes `zyx`, which is how the same volume reads as Zarr or OME-Zarr, so a label
  stored that way pairs with it. Two dimensions are `yx`, three `zyx`; four need `params.axes`.
- **Blocks.** A block object is N5's header (big-endian: mode, number of dimensions, the block's own size per
  dimension) followed by the compressed voxels, big-endian, first dimension fastest. A block at the array's
  edge may be stored clipped to the array (n5-java) or at full size (the Python writers; the COSEM store
  here): the header says which, and the snippet takes the block's size from it. Only default-mode blocks
  (mode 0); a varlength or object block raises.
- **Compression.** `raw`, `gzip` (gzip or, with `useZlib`, zlib: told by the stream's own header), `bzip2`,
  `xz`, `lz4` (the block stream of lz4-java, which is what N5 writes; checksums are not verified), `blosc`,
  `zstd` / `zstandard`. A body that does not decode, or decodes to another length than the header's block of
  that data type, raises with the block's URL.
- **Access.** Always `chunk`. `open_array` reads `attributes.json` only (and the parent group's, when the
  dataset states no voxel size). `read` fetches the block objects its region intersects, each whole, through
  `io.open` (`io.fetch` when the server gives no Content-Length or ignores Range), because a compressed block
  cannot be entered in the middle. Up to 128 MiB of decoded blocks are kept per array, so neighbouring planes
  of the same blocks are not fetched again. A 256×256 patch of one plane of 96×96×96 blocks costs 9 to 16
  blocks.
- **Missing blocks.** A block object the server answers **404** for was never written and reads as 0 (N5 has
  no fill value). Only 404 means that; any other status raises. It is asked for once per array.
- **Voxel size**, in nm per spatial axis, from the first of these that states it with a unit it knows (nm, µm
  / um / micron, mm, m, angstrom, pm, and their long names):
  1. the dataset's `transform` (COSEM): `axes`, `scale`, `units`, looked up by axis name;
  2. the dataset's `pixelResolution` `{dimensions, unit}` in N5 order (x, y, z), multiplied by the dataset's
     `downsamplingFactors` when it has them (the N5 viewer's convention);
  3. the parent group's `attributes.json`, read only when the dataset says neither: the `transform` that its
     `multiscales` gives this dataset's `path`; else its `pixelResolution` times this dataset's
     `downsamplingFactors`, or times the entry of the group's `scales` for a dataset named `s<i>`.

  `None` when none applies: no unit (a bare `pixelResolution` list), an unknown unit, a size that is not
  positive, or a spatial axis without one.

## Params

- `axes` (optional): one letter of `czyx` per dimension, in **presented** order (the reverse of
  `attributes.json`'s `dimensions`), y and x among them. **How to choose it:** leave it out for two or three
  dimensions (`yx`, `zyx`). A dataset of four dimensions does not open without it: the error gives its
  `dimensions` as stored and as presented, and the dataset's documentation (or the group's `axes` attribute,
  which is in stored order) says which is the channel; `dimensions` x, y, z, c is `czyx`, x, y, c, z is
  `zcyx`. A value that does not fit raises the same way. There is no time axis: a dataset with one is not
  read by this snippet. Give the reason in the binding.

Which dataset (scale level) of a group to read is not a param: it is the URL. To see what a group offers, bind
the group's URL; `harness smoke` then fails with the error described above, which lists every level's shape
and voxel size. A label and the raw it pairs with must be read on the same grid.

## Known limits

- **"Not written" and background both read as 0.** N5 has no fill value and no list of written blocks.
- **Only `attributes.json` (or the directory URL) is in the binding's `urls`.** The harness knows sources
  from `urls`: `crop.json` validators and `harness stage`'s `derived_from` cover that object, while the block
  objects and the group's `attributes.json` are read through `io` (counted, host-checked, validators in
  `io.validators`) but are not prefetched, so an offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`)
  makes an unwritten block an error, not 0.
- Each block costs a HEAD and a GET and is fetched and decoded whole even for one row (about 1.2 MB gzip for
  a 96×96×96 uint16 block of this EM).
- The translation of a level (`transform.translate`) is not applied or checked: the array is the dataset's
  own voxel grid. Two arrays pair when their shapes are equal; that their scales and translations are equal
  too is the binding's to state.
- No varlength or object blocks, no `string` data type, no time axis.
- One array is one dataset: no pyramid.

## Example

`examples/figshare-26506552-jrc-mus-pancreas-1-nuclei-fib-sem.yaml`: FIB-SEM of mouse pancreatic islets on
`janelia-cosem-datasets.s3.amazonaws.com`. The raw is level `s4` of `jrc_mus-pancreas-1.n5/em/fibsem-uint16`
(`dimensions` [469, 313, 457], uint16, gzip blocks of 96×96×96, edge blocks stored at full size; opens as
z, y, x (457, 313, 469) at 54.4 × 64 × 64 nm); the label is `nuc/s0` of the OME-Zarr beside it, read by
`ome-zarr2-http`, with the same shape, scale and translation.

Tested on that data with `harness smoke`, `harness describe --binding` and `harness crop --n 4` (4 crops, none
rejected as empty or unlabelled), then `harness verify` (its only finding is that the issue's record block has
no licence) and `harness preview`. The label outlines lie on the nuclei of the EM in all four crops, which is
what shows that the block order and the reversal of x, y, z are right; planes of `s4` across z and across y
show no steps at the block borders. Levels `s0` (7312 × 5000 × 7500, 3.4 × 4 × 4 nm), `s1`, `s3` and `s5` open
and read a patch the same way, and the group URL raises the error that lists `s0` to `s5`.

Only gzip blocks, full-size edge blocks and the dataset's own `transform` were met in real data. The rest was
checked against datasets written by an encoder that follows the N5 specification, over a local range server:
every data type with every compression (for `lz4`, a stream framed as lz4-java frames it, in several parts,
stored and compressed; no file written by n5-java itself was read), clipped and full-size edge blocks, missing
blocks, two and four dimensions with `axes`, each source of the voxel size and each unit rule, the URL forms,
the group errors, and blocks with a wrong mode, rank, size, length or body.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
