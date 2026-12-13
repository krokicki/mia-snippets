# ome-zarr3-http-grid-krokicki-319

Reads one resolution level of an **OME-Zarr 0.5** image, that is NGFF `multiscales` on **Zarr v3** (`zarr.json`),
stored as plain objects under an HTTP(S) URL (a public S3 bucket over https included). What it adds to a plain
level reader:

- `params.grid`: a level that is an offset crop of another image (a label block inside its raw) is presented on
  that image's voxel grid, placed by the `scale` and `translation` both images' `multiscales` give the two
  levels, so the two pair shape for shape;
- **several urls**: crops of one raw that do not overlap are one array on that grid, so that all blocks of one
  annotation are one label of their raw (the harness takes a `label_key` once per raw).

It never lists the store: chunk keys are computed from the metadata, so it works on a bucket without a directory
index. It does for Zarr v3 what `ome-zarr2-http-grid-krokicki-26` does for Zarr v2, and without `grid` it reads
what `ome-zarr3-http-krokicki-36` reads.

- **URLs.** Each is an image group (`…/crop1116/all`) or its metadata object (`…/crop1116/all/zarr.json`).
  **Prefer the `zarr.json` form in a binding**: it is an object with validators, the directory URL is not (on S3
  it answers 404). One url is one image. Several urls need `grid` and must be alike: the same axes, data type,
  fill value and, on `t` and `c`, length. A URL that is a level array (`…/all/s0`) raises and names the group to
  bind instead; a Zarr v2 store (`.zattrs`, `.zarray`) has no `zarr.json` and raises `FileNotFoundError`. A group
  without `attributes.ome.multiscales` raises and lists the keys it has; for a CellMap annotation crop group
  (`…/crop1116`) it lists the class names, each an image group next to `all`. The first multiscale of a group is
  the image.
- **Axes.** The multiscale's `axes`, in storage order: distinct names from `t c z y x` that include `y` and `x`.
  The harness has no time axis: a `t` axis of length 1 is dropped, a longer one needs `params.t`. A level whose
  `dimension_names` are the same names in another order contradicts the group and raises.
- **Voxel size.** The level's `coordinateTransformations` `scale` (then the multiscale's own, if it has one),
  converted to nm by each spatial axis's `unit` (`angstrom`, `nanometer`, `micrometer`, `millimeter`,
  `centimeter`, `meter`). `None` when a scale is missing or not positive or a spatial axis has no unit from that
  list. With several urls it is the first one's (they all have the grid's scale).
- **Level array.** `zarr_format: 3`, `node_type: array`; `data_type` `bool`, `int8`–`int64`, `uint8`–`uint64` or
  `float16`–`float64`; a `regular` chunk grid; `chunk_key_encoding` `default` or `v2` with separator `/` or `.`;
  `fill_value` a number or boolean, or for floats `"NaN"`, `"Infinity"`, `"-Infinity"` or a hex string of the
  bits; no storage transformers. Anything else raises at open. Of the `grid` level only the shape and the
  multiscales are read, so its storage may be anything.
- **Codecs.** Either a plain chain, `[transpose …] bytes [blosc | gzip | zstd | crc32c …]` (`bytes` little or big
  endian), or a single `sharding_indexed` whose inner `codecs` are such a chain, with `index_codecs` `[bytes]` or
  `[bytes, crc32c]` and the index at the `end` or the `start`. A `crc32c` checksum is verified, on the shard
  index and on chunks. Any other codec, sharding with other codecs around it, and nested sharding raise at open,
  naming the codec.
- **Reads.** `open_array` reads each image group's and its level's `zarr.json` (and the grid's two). `read`
  decodes the chunks under its region that lie inside an image, each whole, as the format requires, and keeps up
  to 256 MiB of decoded chunks per array. An unsharded chunk is one object read whole. Of a shard, the index is
  read once (its last bytes, or its first) and then each inner chunk needed, as the byte range the index gives.
  A chunk or shard object the server answers **404** for, and an inner chunk the index marks as missing, were
  never written and read as `fill_value`; so does everything outside the images, at no request.
- **Access.** `plane` when one y-x plane of the presented array lies in at most 64 chunks (inner chunks, when
  sharded) that decode to at most 256 MiB, and the plane itself is at most 256 MiB; otherwise `chunk`. With
  several urls the plane counted is the costliest one: the images that share a z plane count together. A
  400×400 crop in 64³ inner chunks is `plane` (49 a plane, what a 256×256 box inside it costs as well), also when
  `grid` presents it on a far larger plane: a whole plane then costs the crop's own chunks and the rest is
  filled in. The EM level of the example (6110×12526 in 64³ inner chunks) is `chunk`.

## Params

All optional; a binding gives a reason for each one it sets. None needs `harness describe`: a value that does not
fit raises an error that lists what the images have, and `harness smoke` shows it.

- `grid`: URL of another OME-Zarr 0.5 image, normally the raw the label pairs with. Its group or the group's
  `zarr.json` means its first level (full resolution); the URL of one of its level arrays (`…/em/fibsem-uint16/s1`
  or `…/s1/zarr.json`) means that level. The opened array then has the **grid level's shape on the spatial
  axes** (its own `c` axis, if any, stays). Voxel `i` of an axis lies at `scale · i + translation` (the level's
  `coordinateTransformations`, then the multiscale's, in the order listed; in nm by the axes' units), so voxel 0
  of each url sits at grid index `(translation − grid translation) / scale`. Inside an image the array returns
  its stored voxels, everywhere else `fill_value`; a part that sticks out of the grid (a crop starting at z < 0)
  is cut off. Open raises unless each url's level has the grid's spatial axes, the same scale (to 1 part in 10⁶)
  and a shift that is a whole number of voxels (to 10⁻⁴ voxel); when an image lies wholly outside the grid; and
  when two urls overlap on it, naming both with their extents (which of the two a voxel is read from is not the
  reader's to choose: bind them in separate entries or leave one out).
  **How to choose it:** give the raw's group url, the same one the raw entry has, when the raw is read at its
  first level. If the scales do not fit, the error lists every level of both images by index with its path,
  scale and translation, e.g. `… has scale 16 nanometer, params.grid … has 8; … levels of …/crop1116/all …: 0:
  path 's0', scale [8.0, 8.0, 8.0], translation [2800.0, 28800.0, 19200.0]; 1: path 's1', scale [16.0, …`: set
  `level` to the url level with the grid's scale, or name the grid's level array with the urls' scale. A finer
  or coarser level is never resampled onto the grid; that would be this reader changing the data. Use `grid`
  also for a label that already has its raw's shape, so the placement is checked instead of assumed.
- `level`: 0-based index into the multiscale's `datasets` of every url. Default 0, the first listed, which is
  full resolution. To see the levels, bind any index the image cannot have (`level: 99`): the error lists each
  level's path and `coordinateTransformations`.
- `t`: 0-based timepoint; the array then has no `t` axis. **Required when the image has more than one
  timepoint** (the error says how many there are); an error when the image has no `t` axis.
- `c`: 0-based channel; the array then has no `c` axis. To see the channels, bind an index the image cannot have
  (`c: 999`): the error lists every index with the name the image gives it (`omero.channels[].label`), when
  there is one per channel.

## Known limits

- **Outside a placed crop, "not annotated" reads as background.** With `grid`, labels that cover blocks of their
  raw return `fill_value` (0) on the rest of the raw's grid, and a crop drawn there has an empty label although
  the structures are in the raw. Nothing in the array tells the two apart; the label is valid only inside its
  blocks. `harness crop` aims every other crop at an annotation and finds them here because the label is `plane`
  access (it searches the whole label plane of the z it drew, which costs the crops' chunks on that plane and
  nothing elsewhere); the crops in between are drawn anywhere in the raw. A box that straddles a block's edge is
  labelled on the block's side only.
- **Voxel centre or corner.** NGFF does not say which point of a voxel `translation` names. The placement only
  compares two levels of the same scale, so it holds under either reading as long as both images use the same
  one (CellMap's do: each coarser level's translation moves by half the difference in voxel size).
- **CellMap encodings are not interpreted.** The class ids of an `all` array and the per-class arrays'
  `cellmap.annotation` attributes are not read; values come back as stored. The id-to-name map of `all` is not
  in the files this snippet reads.
- **Only the `zarr.json` objects are in the binding's `urls`.** The levels' `zarr.json`, the chunk and shard
  objects and the `grid` image are read through `io` (counted, host-checked, validators recorded) but are not
  prefetched, so an offline re-stage from the cache cannot reach them.
- **Ranges are fetched in `io`'s 1 MiB blocks**, so a small inner chunk costs up to 1 MiB of the shard around
  it, and the shard index its last (or first) block.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error.
- CRC-32C is computed in Python (no allowed dependency has it in the harness environment): unnoticeable on shard
  indexes and compressed label chunks, about 0.1 s per MiB on chunks whose codec chain ends in `crc32c` (the
  example's EM: a 256×256 patch of 64³ uint16 inner chunks takes about 2 s with its requests).
- One timepoint per array; no z plane param; one level per array; the first multiscale only; no `labels/` group
  discovery, no plates or wells; no variable-length or complex data types; no `lz4`/`bz2`/`lzma` codecs outside
  blosc; no partial shard index reads. Only `scale` and `translation` transformations are read (`identity` is
  skipped; one given as a `path` leaves the level without a voxel size, and `grid` then raises).
- OME-Zarr 0.4 and earlier (Zarr v2) are not read; nor is a Zarr v3 group that keeps `multiscales` outside
  `attributes.ome`.

## Example

`examples/jrc-mus-cortex-2-cellmap-fib-sem-organelles.yaml`: CellMap `jrc_mus-cortex-2` on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw `em/fibsem-uint16`, level `s0`: `zyx` 7452×6110×12526 uint16,
8 nm, 1024³ shards of 64³ inner chunks (bytes, zstd, crc32c; index bytes, crc32c). Label: the two ground-truth
crops `labels/groundtruth/crop1116/all` and `crop1117/all`, level `s0` of each: 400³ uint8 semantic class ids,
8 nm, 384³ shards of 64³ inner chunks, translations `[2800, 28800, 19200]` and `[29600, 38400, 56400]` nm, bound
as one label with `grid` = the raw's group. It opens as 7452×6110×12526 with crop1116 at raw index
(350, 3600, 2400) and crop1117 at (3700, 4800, 7050), `plane` access.

Tested on that data with `harness smoke` (8.4 MB fetched), `harness crop --n 4` (4 crops, none rejected for
content, 74 MB) and `harness preview`. Read through the label array, crop1116's block and then crop1117's each
equal zarr-python's read of that crop's own shards voxel for voxel (crop1116: ids 1 and 60, the record's counts
12,784,323 and 51,215,677; crop1117: 0 and 50, with one of its eight shards never written and read as 0); a
shell of 8 voxels around each block and a whole plane outside them are 0, the latter at no request. The raw's
64³ block at crop1116's origin has the record's range 33908–36140 and median 35615. Both crops aimed at an
annotation landed in crop1117 (z 3775 and 3827), and in their overlays the outlines follow the dark organelles
of the EM, in the part of the box that lies inside the block.

Stores written by zarr-python 3.4 and served by a local range server covered the rest: one and two crops on a
grid given as group, `zarr.json`, level array (with and without slash or `zarr.json`); the coarser levels on the
grid's `s1`; crops sticking out of the grid on either side; nothing fetched outside the crops and the second
crop's shards untouched until it is read; unwritten shards and inner chunks; unsharded chunks, shards with the
index at the start, gzip, zstd, blosc, `crc32c` on chunks, big-endian bytes, `transpose`, `v2` and `.` chunk
keys in five data types; micrometre against nanometre units; `t` and `c` axes with and without the params; the
access rule; corrupted indexes and chunks; and the errors for several urls without `grid`, overlapping crops, a
crop wholly outside the grid, a half-voxel shift, differing scales (levels listed), units and spatial axes,
unlike urls (data type, fill value, channels), a level array or a non-image group as url, a `grid` array the
multiscales do not name, and `level`, `c` and `t` that do not fit.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
