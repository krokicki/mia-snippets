# zarr3-array-http-i714

Reads one **Zarr v3 array that stands alone**: a directory with a `zarr.json` of `node_type: array` and no
OME-Zarr image group above it, stored as plain objects under an HTTP(S) URL (a public GCS or S3 bucket over https
included). TensorStore writes such arrays; the ZAPBench release is a folder of them. Everything the snippet knows
comes from the array's own `zarr.json`. It never lists the store.

- **URL.** Exactly one: the array's directory (`…/raw`, with or without a trailing slash) or its metadata object
  (`…/raw/zarr.json`). **Prefer the `zarr.json` form in a binding**: it is an object with validators, the
  directory URL is not (on GCS and S3 it answers 404). A URL with no `zarr.json` (a Zarr v2 array, a wrong path)
  raises `FileNotFoundError`. A Zarr v3 **group** raises and lists the arrays its `zarr.json` names (consolidated
  metadata, `multiscales` datasets), if it names any; an OME-Zarr 0.5 image is read with its group's axes and
  scale by the `ome-zarr3-http-*` snippets, though one of its level arrays can be bound here as a bare array.
- **Axes.** `dimension_names`, lower-cased: distinct names from `t c z y x` that include `y` and `x`, in **any
  stored order**. The array the harness sees is always in the order `c z y x`, whatever the stored order: a
  TensorStore array stored `x, y, z` with shape `[100, 100, 288]` is presented as `zyx` `(288, 100, 100)`, and
  `read` returns its blocks in that order. Names that are missing or are not those letters raise an error that
  shows them with the shape; `params.axes` then gives the stored order.
- **Time and channel.** The harness has no time axis: `params.t` picks one timepoint, and is required when the
  array has more than one. `params.c` picks one channel; without it a `c` axis stays.
- **Voxel size.** `attributes.dimension_units`, TensorStore's convention: one string per stored axis, a number
  and a unit (`"406 nm"`, `"0.406 um"`, `"4e-9 m"`; a unit alone counts once). Units read: `pm`, `Å`/`A`, `nm`,
  `um`/`µm`, `mm`, `cm`, `m` and their long names. The entries of `t` and `c` are not used (`"0.9141 s"`).
  `voxel_size_nm` is `None` when the attribute is missing or not one entry per axis, or a spatial axis has no
  positive length in one of those units.
- **Array.** `zarr_format: 3`; `data_type` `bool`, `int8`–`int64`, `uint8`–`uint64` or `float16`–`float64`; a
  `regular` chunk grid; `chunk_key_encoding` `default` or `v2` with separator `/` or `.`; `fill_value` a number
  or boolean, or for floats `"NaN"`, `"Infinity"`, `"-Infinity"` or a hex string of the bits; no storage
  transformers. Anything else raises at open.
- **Codecs.** Either a plain chain, `[transpose …] bytes [blosc | gzip | zstd | crc32c …]` (`bytes` little or big
  endian; blosc with any inner codec and shuffle), or a single `sharding_indexed` whose inner `codecs` are such a
  chain, with `index_codecs` `[bytes]` or `[bytes, crc32c]` and the index at the `end` or the `start`. A `crc32c`
  checksum is verified. Any other codec, sharding with other codecs around it, and nested sharding raise at open,
  naming the codec. The `transpose` codec is about the bytes of a chunk only (TensorStore writes `x, y, z` arrays
  with `order [2, 1, 0]`); it does not change which axis is which.
- **Access.** `chunk`; `plane` when one chunk (an inner chunk, when sharded) spans the whole yx plane.
  `open_array` reads `zarr.json` only. `read` decodes the chunks under its region, each whole, as the format
  requires, and keeps up to 256 MiB of decoded chunks per array. An unsharded chunk is one object read whole. Of
  a shard, the index is read once and then each inner chunk needed, as the byte range the index gives. A chunk or
  shard object the server answers **404** for, and an inner chunk the index marks as missing, were never written
  and read as `fill_value`.

## Params

All optional; a binding gives a reason for each one it sets. None needs `harness describe`: a value that is
missing or does not fit raises an error that says what the array has, and `harness smoke` shows it.

- `t`: 0-based timepoint. **Required when the array has more than one timepoint**; the error gives the count
  with the stored axes, the shape and the `dimension_units` (so the time step), e.g. `…/raw has 7879 timepoints
  (stored axes xyzt, shape [2048, 1328, 72, 7879], dimension_units ['406 nm', '406 nm', '4000 nm', '0.9141 s']);
  set params.t to the one to read, from 0 to 7878`. A `t` axis of length 1 is dropped without it; an error when
  the array has no `t` axis. One binding entry per timepoint; which timepoint a label belongs to, the dataset has
  to say.
- `c`: 0-based channel; the array then has no `c` axis. Without it the `c` axis stays and the harness draws each
  crop from one channel. Set it for a label's single channel. An index the array does not have, or `c` on an
  array without a `c` axis, raises with the stored axes and shape. A bare array has no channel names.
- `axes`: the stored order of the axes as letters, e.g. `xyzt`. Only where `dimension_names` cannot be used:
  open without it and the error shows the names and the shape (`dimension_names None for its shape [4, 5, 6]`);
  which axis is which then has to come from the dataset's documentation. It also overrides names that fit, for
  an array whose names are wrong.

## Known limits

- **A read decodes whole chunks.** A 256 × 256 patch of one plane of ZAPBench's `segmentation` (uncompressed
  64 × 64 × 8 uint64 chunks, 262 kB each) reads up to 25 of them.
- **One request per chunk**, one after the other; a whole 2048 × 1328 plane of 512 × 512 chunks is 12 objects.
- **Ranges are fetched in `io`'s 1 MiB blocks**, so a small inner chunk of a shard costs up to 1 MiB of the
  shard around it.
- **Only `zarr.json` is in the binding's `urls`.** The chunk and shard objects are read through `io` (counted,
  host-checked, validators recorded) but not prefetched by `harness fetch`.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error.
- No translation or offset is read: a bare array says where its voxels lie only by its index. Arrays that are
  crops of a larger one (ZAPBench's annotation subvolumes within `anatomy`) pair only with arrays of their own
  grid and shape.
- One timepoint per array; no groups, no multiscales; no variable-length or complex data types; no
  `lz4`/`bz2`/`lzma` codecs outside blosc; CRC-32C is computed in Python (about 0.1 s per MiB, only on chunks
  whose chain ends in `crc32c`, and on shard indexes).
- A unit string TensorStore would not write (`"4 nm nm"`, a number with no unit) gives no voxel size, not an
  error.

## Example

`examples/zapbench-zebrafish-whole-brain-lightsheet.yaml`: two pairs of ZAPBench arrays on
`storage.googleapis.com` (no directory index; no group `zarr.json` anywhere above the arrays).

- `annotations/subvolume_1/anatomy/clahe` (uint16, stored `x, y, z` `[100, 100, 288]`, chunks 64 × 64 × 32,
  `transpose [2, 1, 0]` + `bytes` + blosc zstd) with `annotations/subvolume_1/labels/rechunked` (uint64, same
  grid, `bytes` + blosc zstd, 11 of its 36 chunks never written): both presented `zyx` `(288, 100, 100)` at
  1000 × 406 × 406 nm.
- `raw` (uint16, stored `x, y, z, t` `[2048, 1328, 72, 7879]`, chunks 512 × 512 × 1 × 1) at `t: 0` with
  `segmentation` (uint64, stored `x, y, z`, uncompressed chunks 64 × 64 × 8, those outside the brain never
  written): both `zyx` `(72, 1328, 2048)` at 4000 × 406 × 406 nm.

Tested on that data with `harness smoke` (0.4 MB fetched) and `harness crop --n 4` with `harness preview`: the
segmentation's outlines lie on the tissue of the raw plane and stop at its edge. Read through this snippet, the
whole of subvolume_1's and eval_subvolume_1's (50 × 50 × 288) anatomy and labels, two whole planes of `raw`
(t 0 and t 7878) and a 256 × 256 × 8 box of `segmentation` equal zarr-python's read of the same objects in
every value, and give the record's sample statistics (subvolume_1 anatomy 182–63506, mean 9848; labels 593 ids,
87 % background, 240 of 288 z planes labelled). Drawn over a plane of the anatomy, the manual labels outline its
cell bodies. Stores written by zarr-python 3 and served by a local range server covered the rest: the stored
orders `xyzt`, `tczyx`, `ctxyz`, `xyc`, `cyx`, `zyx`, `yx`; five data types through plain, blosc, zstd, gzip,
big-endian, `crc32c`, one and two `transpose`s, shards with the index at the end and at the start, `v2` and `.`
chunk keys; missing chunks, shards and inner chunks with a non-zero and a NaN fill; a 512 MB shard read by
ranges (under 8 MB fetched for one patch); a server that ignores Range; the unit strings; and the param,
group and metadata errors.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
