# zarr3-zip-array-i1048

Reads one **Zarr v3 array that stands alone** (a `zarr.json` with `node_type` `array`, no OME-Zarr image group
above it) whose store is **a zip**: `zarr.json` and every chunk or shard are zip members. Written for issue 1048
(the Remoscope masks, `<NNNN>_masks.zarr.zip`: the array is the zip's root, it names no axes, and its chunks are
shards). `ome-zarr3-zip-i330` reads a zip but takes its axes from an OME group or `dimension_names` and has no
`axes` param; `zarr3-array-http-i714` has the param but reads an HTTP directory, not zip members.

- **URL.** Exactly one, one array per binding entry: the array's `zarr.json` member, `<zip url>::zarr.json` for an
  array at the zip's root and `<zip url>::<array dir>/zarr.json` for one in a directory. The bare zip url,
  `<zip url>::` and `<zip url>::<array dir>` open the same arrays. **Bind the `zarr.json` form**: it is a member,
  so `harness fetch` stages that one small file and not the whole zip. No globs. A url that names no array (a
  misspelt directory, a glob, a zip whose root is not a node) raises an error that lists the zip's Zarr v3 nodes
  with no node below them, each as the `zarr.json` member to bind, and says so when the zip holds Zarr v2 arrays
  (`.zarray`) instead. A url that names a group raises with the nodes below it.
- **Metadata** (`zarr.json`): `zarr_format` 3, `node_type` `array`, a `regular` chunk grid, `data_type` bool,
  (u)int8 to 64 or float16 to 64, `chunk_key_encoding` `default` or `v2` with either separator, no storage
  transformers, `fill_value` a number, a boolean, or for floats `NaN`, `Infinity`, `-Infinity` or hex bits.
  `codecs` is `[transpose ...] bytes [blosc | gzip | zstd | crc32c ...]`, or one `sharding_indexed` with such a
  chain as its inner `codecs` (`index_codecs` `bytes` with or without `crc32c`, `index_location` `end` or
  `start`). Anything else raises at open and names what was found.
- **Axes.** `params.axes`, or without it the array's `dimension_names` when they are distinct names from t, c, z,
  y, x (any case) with y and x among them. The array is presented in the order **c z y x** whatever the stored
  order, so an array stored y, x, z is `zyx` and its shape is listed in that order.
- **Voxel size.** Always `None`: a plain Zarr v3 array has no place for one.
- **Access.** `plane` when one decoded unit (a chunk, or a shard's inner chunk) spans all of y and x, otherwise
  `chunk`. `open_array` reads the zip's directory (`io.list`, cached by the harness) and `zarr.json`; no chunk.
  `read` decodes only the units under the region: an unsharded chunk member whole; of a shard, its index (16
  bytes per inner chunk, checksum verified) once and then the byte range of each inner chunk needed, inside the
  stored zip member. A stepped selection decodes only the units it lands in. Decoded units are kept up to 256 MiB
  per array, most recently used. A member the zip deflates is staged whole with `io.fetch` and read from there.
- **Missing chunks.** A chunk or shard the zip has no member for, and an inner chunk the shard index marks absent,
  were never written and read as `fill_value`.
- **Damaged bytes raise, they are never read as empty.** A shard index whose `crc32c` does not match, a `crc32c`
  codec on a chunk that does not match, and bytes the codec cannot decode each raise a `ValueError` naming the
  member (and the inner chunk and its byte range); a member whose zip header is not one raises `BadZipFile` from
  `io.open`. See the example below: this dataset has such files.

## Params

None needs anything but the snippet's own errors to be chosen.

- `axes` (str): the array's axes in stored order, one letter per dimension, distinct letters from `t c z y x` with
  `y` and `x` among them. Needed when `dimension_names` are missing or are not those letters. Open without it then
  raises, showing what the file has:
  `…::zarr.json has shape [772, 1032, 20000] uint16, chunks [772, 1032, 1] in shards of [772, 1032, 256],
  dimension_names None: its dimension_names are not 3 distinct names from t, c, z, y, x … Set params.axes …`.
  The file can say no more than that; which dimension is which comes from the dataset's documentation (here
  "H x W x N") and from the chunks (one inner chunk is one H x W frame). A stack of independent frames is bound
  as `z`: the harness has no other axis for it. When set, `axes` replaces the `dimension_names`. A value that does
  not fit raises with the same description.
- `t` (int): 0-based timepoint; the array then has no t axis. **Required** when the t axis is longer than 1 (the
  error gives the range `0 to T-1`; one binding entry per timepoint), left out when it has one entry, an error when
  the array has no t axis.
- `c` (int): 0-based channel; the array then has no c axis. Without it a c axis stays. An index the array does not
  have raises with its stored axes and shape.

## Known limits

- **One array per binding entry**, one timepoint. No glob, no group walking, no multiscales: an OME-Zarr image in
  a zip is `ome-zarr3-zip-i330`'s.
- **Checksums.** A shard index's `crc32c` and a chunk's `crc32c` codec are verified (in Python: about 0.15 s per
  MB of a checksummed chunk). The zip's own CRC-32 of a stored member is not checked, because members are read
  in part. A zstd or blosc chunk without a checksum is protected only by its decoder: damage that still decodes
  to the right number of bytes would not be noticed (not seen in the damaged shard tested below, where all 117
  damaged frames failed to decode).
- **A unit is decoded whole.** A region inside a large chunk costs the chunk; there is no partial blosc read.
- **Only the URL's member is in the binding's `urls`.** The chunk members are read through `io` (counted,
  host-checked) but are not prefetched by `harness fetch`, so an offline re-stage cannot reach them.
- No variable chunk grids, no nested sharding or codecs around a `sharding_indexed`, no structured, string or
  complex types, no consolidated metadata needed or read.

## Example

`examples/s-biad4278-remoscope-whole-blood-sepsis.yaml`: experiment 0004 of 136, `0004_masks.zarr.zip` (1.09 GB,
80 stored members: `zarr.json` and 79 shards `c/0/0/<k>` of up to 15.8 MB) paired with `0004_images.zarr.zip`
(Zarr v2, read by `zarr2-zip-array-points-csv-i755`). The masks are stored y, x, z `[772, 1032, 20000]` uint16,
shards of 256 frames, one inner chunk per frame (`[772, 1032, 1]`, `bytes` + `zstd`), index at the end with
`crc32c`; presented `zyx` (20000, 772, 1032), access `plane`. A frame costs its shard's 4100-byte index and about
50 kB of zstd, which `io` reads in 1 MiB blocks: `harness smoke` fetched 5.1 MB and `harness crop --n 4` 8.4 MB
for both arrays.

What was checked on the data:

- **Against zarr-python.** Two whole shards of `0001_masks.zarr.zip` (`c/0/0/22` and `c/0/0/73`, 512 frames),
  staged into a directory store and read with zarr-python 3.4, are identical to the snippet's reads of the same
  frames by range, as are a patch, and a stepped and reversed selection.
- **The masks lie on the cells.** `harness crop --n 4` made 4 crops (frames 5779 and 18115, two placed on
  annotation), and in `harness preview`'s overlays the outlines follow the blood cells of the raw frame. So y, x
  and the frame number agree with the raw's. `harness verify` reports only `crop.json has no licence`, which is
  the record's.
- **Ids.** Each frame numbers its cells from 1 (the frames looked at hold exactly the ids 0..n; 271 to 393 cells
  per frame in shard 22). `harness describe --binding` on 0001: 227 to 527 ids per plane, one 4-connected
  component for nearly every id.
- **Unwritten frames.** In 0001 the zip has 74 shard members, not 79, and the last holds 89 frames: frames 18777
  to 19999 were never written and read as 0. The raw has the same 18777 frames (members `0.0.0` to `0.0.18776`).
  In 0004 all 20000 frames are written.
- **Some of the mask zips are damaged as `ftp.ebi.ac.uk` serves them** (same ETag and bytes on every request, on
  2026-12-16). In `0001_masks.zarr.zip`, runs of 48912 zero bytes repeat every 196608 bytes across the members
  `c/0/0/54` to `c/0/0/58`: the zip headers of 55 and 57 are zeros, the shard indexes of 54 and 56 fail their
  `crc32c`, and the zip CRC-32 of 54, 56 and 58 fails, while the shards before and after (22, 52, 53, 59, 60, 61)
  pass it. Reading a frame there raises, naming the shard; in shard 58, whose header and index are whole, the 139
  frames no zero run touches read and the 117 it touches each raise. A check of every member's zip header and
  every shard index's `crc32c` (not of the chunk bytes) fails in 0001, 0002 (`c/0/0/74`, 75), 0003 (70, 71) and
  0005 (65 to 67), and passes in 0004, 0006 to 0010, 0050, 0100 and 0136; the other 123 experiments were not
  checked. **Passing that check does not mean the chunk bytes are whole.** All 79 shards of `0004_masks.zarr.zip`
  were then read whole: 4 fail the zip's CRC-32 (`c/0/0/46`, 54, 55, 56, with the same zero runs in their
  bodies), and of the 20000 frames 418 fail to decode (12 in frames 11776 to 12031, 406 in frames 13824 to
  14591) while 19582 decode; no frame that a zero run touches decoded. So no experiment looked at closely was
  free of damage. The example binds 0004 because every shard of it opens (four of 0001's, the draft's, do not):
  98% of its frames read, and a damaged frame raises as above, which a crop job that draws it reports as its
  error. The zeros were still served an hour later under the same ETag; whether the files were uploaded like this
  or the server stores them wrongly was not established.

Other layouts and the errors were checked against arrays written by zarr-python 3.4, zipped, over a local range
server (36 cases): the Remoscope layout at the zip's root under all four url forms; arrays in a directory;
unsharded chunks that are uncompressed, big-endian, zstd (with its own checksum), gzip, blosc (lz4 with
bitshuffle, zstd) and `crc32c`, one and two `transpose` codecs; shards with the index at the start, without a
checksum, big-endian, with `transpose` or `gzip` + `crc32c` inside; each of those in stored and in deflated zip
members; float32, float64, int8, bool and uint64 with `NaN` and other fills; unwritten chunks, a shard the zip
lacks and inner chunks a shard does not hold; `dimension_names` in x, y, z order and `v2` chunk keys with `.`;
a t, c, z, y, x array with `t`, `c` and another `axes`; int, slice, stepped, reversed, negative and empty
selections; every param and url error, a group, a zip with no node, a corrupted shard index and a zeroed inner
chunk; and that open requests no chunk while a plane of a 9.6 MB store fetches under 2.3 MB.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it).
