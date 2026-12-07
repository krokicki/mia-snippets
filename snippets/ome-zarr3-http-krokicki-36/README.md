# ome-zarr3-http-krokicki-36

Reads one resolution level of an **OME-Zarr 0.5** image, that is NGFF `multiscales` on **Zarr v3** (`zarr.json`),
stored as plain objects under an HTTP(S) URL (a public S3 bucket over https included). Axes and voxel size come
from the image group's `attributes.ome.multiscales`; the level array's own `zarr.json` says how it is stored.
Chunks may be one object each or packed in shards (`sharding_indexed`); of a shard only the index and the inner
chunks under the requested region are fetched, by range. It never lists the store.

- **URL.** Exactly one: the image group (`…/X.ome.zarr`) or its metadata object (`…/X.ome.zarr/zarr.json`).
  **Prefer the `zarr.json` form in a binding**: it is an object with validators, the directory URL is not (on S3
  it answers 404). A URL that is a level array (`…/X.ome.zarr/0`) raises and names the group to bind instead; a
  Zarr v2 store (`.zattrs`, `.zarray`) has no `zarr.json` and raises `FileNotFoundError`. A group without
  `attributes.ome.multiscales` (a plate, a well, a `labels` group, a bioformats2raw collection) raises and lists
  the keys it has. The first multiscale of the group is the image.
- **Axes.** The multiscale's `axes`, in storage order: distinct names from `t c z y x` that include `y` and `x`.
  The array the harness sees has the stored axes minus the ones the params take away. A level whose
  `dimension_names` are the same names in another order contradicts the group and raises.
- **Voxel size.** The level's `coordinateTransformations` `scale` (times the multiscale's own `scale`, if it has
  one), converted to nm by each spatial axis's `unit` (`angstrom`, `nanometer`, `micrometer`, `millimeter`,
  `centimeter`, `meter`). `None` when a scale is missing or not positive or a spatial axis has no unit from that
  list. Translations are ignored.
- **Level array.** `zarr_format: 3`, `node_type: array`; `data_type` `bool`, `int8`–`int64`, `uint8`–`uint64` or
  `float16`–`float64`; a `regular` chunk grid; `chunk_key_encoding` `default` or `v2` with separator `/` or `.`;
  `fill_value` a number or boolean, or for floats `"NaN"`, `"Infinity"`, `"-Infinity"` or a hex string of the
  bits; no storage transformers. Anything else raises at open.
- **Codecs.** Either a plain chain, `[transpose …] bytes [blosc | gzip | zstd | crc32c …]` (`bytes` little or big
  endian; blosc with any inner codec and shuffle), or a single `sharding_indexed` whose inner `codecs` are such a
  chain, with `index_codecs` `[bytes]` or `[bytes, crc32c]` and the index at the `end` or the `start`. A
  `crc32c` checksum is verified, on the shard index and on chunks. Any other codec, sharding with other codecs
  around it, and nested sharding raise at open, naming the codec.
- **Access.** `chunk`; `plane` when one chunk (an inner chunk, when sharded) spans the whole yx plane.
  `open_array` reads the group's and the level's `zarr.json` only. `read` decodes the chunks under its region,
  each whole, as the format requires (an inner chunk that holds every channel is decoded for one channel's box),
  and keeps up to 256 MiB of decoded chunks per array. An unsharded chunk is one object read whole. Of a shard,
  the index is read once (its last bytes, or its first) and then each inner chunk needed, as the byte range the
  index gives. A chunk or shard object the server answers **404** for, and an inner chunk the index marks as
  missing, were never written and read as `fill_value`.

## Params

All optional; a binding gives a reason for each one it sets. None needs `harness describe`: a value that does
not fit the image raises an error that lists what the image has, and `harness smoke` shows it.

- `level`: 0-based index into the multiscale's `datasets`. Default 0, the first listed, which is full
  resolution. Another level is another array with its own shape and scale; a label must be bound at the level of
  its raw. To see the levels, bind any index the image cannot have (`level: 99`): the error lists each level's
  path and `coordinateTransformations`.
- `t`: 0-based timepoint. **Required when the image has more than one timepoint** (the harness has no time
  axis; the error says how many there are); a `t` axis of length 1 is dropped without it; an error when the image
  has no `t` axis. One binding entry per timepoint.
- `c`: 0-based channel; the array then has no `c` axis. Without it the `c` axis stays, and the harness draws
  each crop from one channel. Set it for a label array's single channel, or for a raw whose label was made from
  one channel (a nuclear mask and the DNA channel). To see the channels, bind an index the image cannot have
  (`c: 999`): the error lists every index with the name the image gives it (`omero.channels[].label`), e.g.
  `0: 'CD20', 1: 'CD3', …`. The names come from the image group, not from the array, and are listed only when
  there is one per channel.
- `z`: 0-based z plane; the array then has no `z` axis. For a label's single plane or the raw plane a 2D label
  belongs to; the dataset has to say which.

## Known limits

- **A read decodes whole inner chunks.** In the spora stores an inner chunk is all channels × 256 × 256
  (19 × 256 × 256 float64 = 10 MB decoded), so a 256 × 256 crop of one channel decodes up to four of them.
- **Ranges are fetched in `io`'s 1 MiB blocks**, so a small inner chunk costs up to 1 MiB of the shard around
  it, and the shard index its last (or first) block.
- **Only `zarr.json` is in the binding's `urls`.** The level's `zarr.json` and the chunk and shard objects are
  read through `io` (counted, host-checked, validators recorded) but not prefetched by `harness fetch`.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error.
- CRC-32C is computed in Python (no allowed dependency has it): unnoticeable on a shard index of a few thousand
  inner chunks, about 0.1 s per MiB on chunks whose own codec chain ends in `crc32c` (rare).
- One timepoint per array; no pyramid (one level per array); the first multiscale only; no `labels/` group
  discovery, no plates or wells; no variable-length or complex data types; no `lz4`/`bz2`/`lzma` codecs outside
  blosc; no partial shard index reads (the whole index of a shard is read and kept).
- OME-Zarr 0.4 and earlier (Zarr v2) are not read; nor is a Zarr v3 group that keeps `multiscales` outside
  `attributes.ome`.

## Example

`examples/spora-spatial-proteomics-atlas.yaml`: one IMC tissue of the spora atlas on `livingobjects.ebi.ac.uk`
(S3, path style, no directory index). The image is `cyx` 19 × 630 × 800 float64 at 1000 nm, one level, stored
as one shard of 19 × 1024 × 1024 (5.2 MB) with blosc (lz4, bitshuffle) inner chunks of 19 × 256 × 256 and a
crc32c-checked index at the end. Its two masks are `.npz` files read by `image-npy-zip-member`.

Tested on that data with `harness smoke` (1.2 MB fetched: the group's and level's metadata, the shard's index
block, inner chunk 0 and the two masks) and `harness crop --n 4` (4 crops, on channels 1, 12 and 16, none
rejected; in the overlays the cell outlines enclose the Ki-67 positive nuclei of channel 12). The whole array
read through this snippet equals zarr-python's read of the same `zarr.json` and shard in every value
(min 0, max 3150, 75.9% zeros; the left half in x has max 3031 and mean 4.48, the record's sample). Stores
written by zarr-python 3.4 and served by a local range server covered the rest: unsharded chunks, shards with the
index at the start, missing shards and inner chunks with a non-zero and a NaN fill, all twelve data types in
both byte orders, `transpose` (one and two in a row), gzip, zstd, blosc, `crc32c` on chunks, `v2` and `.` chunk
keys, a `t` axis, two levels, a server that ignores Range, corrupted indexes and chunks, and the param and
metadata errors.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
