# ome-zarr3-zip-i330

Reads one level array of an OME-Zarr 0.5 image (Zarr v3) whose store is **a zip** (`.ozx`): every `zarr.json`
and every chunk or shard is a zip member. An `Array` has no time axis, so a `tczyx` array is presented at one
timepoint (`params.t`), with all of its channels or the ones `params.c` names. Written for issue 330 (the
DynaCell A549 stores), where the catalog's Zarr readers are all Zarr v2 (`.zarray`, no shards).

- **URL.** Exactly one, one array per binding entry: the array's directory inside the zip,
  `<zip url>::<array dir>` (`…/SEC61B_DENV.ozx::0/0/fov0000/0`), or its `zarr.json` member
  (`…::0/0/fov0000/0/zarr.json`). Both open the same array. **Prefer the `zarr.json` form in a binding**: it is
  a member of the zip, the directory is not, and `harness fetch` fetches every binding URL. No globs: fields of
  view differ in shape and are separate arrays. A URL that names no array (the zip alone, a group, a glob, a
  misspelt directory) raises an error that **lists the arrays of the zip**, so one `harness smoke` with the bare
  zip URL gives every `<array dir>` to bind; `harness list <zip url>` shows the same members.
- **Array metadata** (`<array dir>/zarr.json`): `zarr_format` 3, `node_type` `array`, a `regular` chunk grid,
  `data_type` bool, (u)int8–64 or float16–64, `chunk_key_encoding` `default` or `v2` with either separator, no
  storage transformers. `codecs` is either one `sharding_indexed` (inner `codecs` as below; `index_codecs`
  `bytes` with or without `crc32c`; `index_location` `end` or `start`) or, without shards, `bytes` (either
  endian; the array reports the native one), then at most one of `blosc`, `zstd`, `gzip`, then at most `crc32c`.
  Anything else (`transpose`, nested sharding, other compressors) raises at open, naming what was found.
- **Axes and voxel size** come from the image group one directory up (`<group>/zarr.json`,
  `attributes.ome.multiscales`; the unprefixed `attributes.multiscales` is read too): the entry whose
  `datasets` list the array's directory name gives the `axes` (names from `t c z y x`, case-insensitive,
  distinct, one per dimension, with `y` and `x`) and the dataset's `scale` (times the multiscale's own, if it
  has one), converted to nm by each space axis's `unit` (`picometer` … `meter`). `voxel_size_nm` is `None`
  when a scale or a unit is missing. `translation` is not read. When no group lists the array, the array's own
  `dimension_names` are the axes, if they are such names, and there is no voxel size.
- **Channel names** are the `label`s of `attributes.ome.omero.channels` of the same group, when it lists one per
  channel. The opened array has them as `channels` (not part of the `Array` contract), and a `c` that does not
  fit lists them.
- **Access.** Always `chunk`. `open_array` reads the zip's directory (`io.list`, cached by the harness), the
  array's `zarr.json` and the group's; no chunk. `read` then asks, by range inside the stored zip member:
  1. the shard's index (16 bytes per inner chunk, plus its checksum, which is verified), once per shard;
  2. per inner chunk the region touches, the 16-byte blosc header and its table of block starts;
  3. only the **blosc blocks** that hold the region's rows, each decoded on its own.

  In the DynaCell stores an inner chunk is 1×1×16×640×960 float32 (39 MB, 19 to 37 MB compressed) in blosc
  blocks of 32 KiB, so a 256×256 patch of one plane is about 31 blocks, 1 MB decoded, instead of the whole inner
  chunk: `harness smoke` of the example fetched 3.8 MB and `harness crop --n 4` 7.3 MB (`io` reads in 1 MiB
  blocks). A region that needs more than half of an inner chunk's blocks, a `zstd` or `gzip` chunk and a blosc
  frame laid out in any other way (not blosc 1 format, blocks out of order) are fetched and decoded whole, and
  up to 128 MiB of those are kept per array. An uncompressed chunk is read by byte range. A member the zip
  deflates is staged whole with `io.fetch` and read from there.
- **Missing chunks.** A chunk or shard the zip has no member for, and an inner chunk the shard index marks
  absent, were never written and read as `fill_value` (a number, or `NaN`/`Infinity`/`-Infinity`).

## Params

Neither needs anything but the snippet's own errors to be chosen: open the array without the param (or with a
wrong one) and the error names the choices.

- `t` (int): 0-based index on the time axis of the one timepoint presented.
  - Time axis longer than 1: **required**. Without it open raises `… has 7 timepoints (tczyx (7, 3, 48, 640,
    960)); set params.t to one of 0..6`, rather than pick one silently. Out of range raises with the same range.
  - Time axis of length 1: may be left out. No time axis: must be left out.

  To bind several timepoints, list the array several times in `raw`, each with its own `t`.
- `c` (int, str or list of them): the channel or channels presented, each a 0-based index on the channel axis
  or a channel name (`Phase3D`), in the order given.
  - Left out: every channel in stored order. Several channels are presented as `c`; **one channel is presented
    without a `c` axis** (`zyx`), whether `c` chose it or the array has only one.
  - A value that is not a channel (or a name the group does not give) raises `params.c 'Nuclei' is not a channel
    of …: give an index or a name from 0: Phase3D, 1: Brightfield, 2: Structure`. A channel named twice raises.
  - With `c` set, the presented channel index is the position in `c`, not the stored index: say in the binding's
    reasons which stored channel each is.

## Known limits

- **One array, one timepoint per binding entry.** No glob over fields of view, no pyramid (the URL names the
  level; `0` is full resolution), and the group must be the array's parent directory.
- **Only the URL's member is in the binding's `urls`.** The group's `zarr.json` and the chunk members are read
  through `io` (counted, host-checked, the zip's validators recorded) but are not prefetched by `harness fetch`,
  so an offline re-stage from the cache cannot reach them.
- **Checksums.** The shard index's `crc32c` is checked. A `crc32c` codec on the chunks themselves is skipped
  over, not checked, and the zip's CRC of a stored member is not checked either: members are read in part.
- **Whole-chunk fallbacks cost the chunk.** `zstd`/`gzip` chunks and regions covering most of an inner chunk
  fetch and decode it whole (here up to 37 MB fetched, 39 MB decoded).
- Zarr v3 only (a `.zarray` store is `ome-zarr2-zip-i303`'s), no `transpose` or other array-to-array codecs, no
  variable chunk grids, no consolidated metadata needed or read, no structured, string or complex types. Plate
  and well groups are not walked; `labels` groups are bound by their own array URL.

## Example

`examples/aws-dynacell-a549-virtual-staining-3d.yaml`: both fields of view of `train/SEC61B_DENV.ozx` on
`dynacell.s3.amazonaws.com` (the record's sample store, 3.75 GB), each at `t` 0 and 6 of 7, all three channels:
`tczyx` (7, 3, 48, 640, 960) float32 presented as `czyx` (3, 48, 640, 960), voxel size z 174, y 149.4,
x 149.4 nm from the group's scale. One shard per timepoint (`…/0/c/<t>/0/0/0/0`, 265 to 270 MB, stored), nine
inner chunks each.

What was checked on the data, beyond `harness smoke` and `harness crop --n 4` of the binding (4 crops, no
rejections, from Phase3D, Brightfield and Structure planes; they show cells, the Structure crop the ER around
dark nuclei):

- **Block reads equal whole decodes.** Four regions of `fov0000` at `t` 0 and again at `t` 6 (patches inside a
  plane, at a plane's last rows and across two inner chunks), read through blosc blocks, are identical to the
  same regions of the volume decoded inner chunk by inner chunk with `blosc_decode`.
- **Channels and timepoints are the ones named.** The group records statistics of each channel per timepoint
  (`attributes.normalization.<channel>.timepoint_statistics`, computed by the authors on a subsample, so the
  extremes differ). The whole volume read here has, at `t` 0 and `t` 6: Phase3D std 0.0869 and 0.1649 (recorded
  0.0884 and 0.1629), Brightfield mean 2071.9 and 2041.8 (2070.6 and 2039.9), median 2078 and 2045 (2078 and
  2044), Structure mean 112.16 and 110.90 (112.01 and 110.91), median 106.36 and 106.86 (106.33 and 106.83).
- **All 24 stores have this layout.** Every array's `zarr.json` and group in all 24 stores was read (not
  through this snippet): 262 arrays `0/0/fov00NN/0`, identical but for T (5, 7 or 10), the same codecs, scale
  and units, every member stored; the third channel is `Nuclei` in H2B stores, `Membrane` in CAAX stores and
  `Structure` in SEC61B and TOMM20 stores. Only `train/SEC61B_DENV.ozx` had pixels read.
- The stores' blosc frames say `typesize` 1 in their headers though `zarr.json` says 4 (hence the poor
  compression); the frame header is what the decoder follows.

Other layouts and the errors were checked against arrays written by zarr-python 3, zipped, over a local range
server: sharded and unsharded; blosc with `zstd`, `lz4`, `lz4hc`, `blosclz`, `zlib`, with shuffle, bitshuffle
and none, split and unsplit blocks, a shorter last block and frames blosc stored uncompressed, for float32,
float64, uint16 and uint8; `zstd`, `gzip`, uncompressed, big-endian and `crc32c` chunks; shard indexes at the
start, big-endian and without checksum, and one whose checksum fails; `v2` and `.` chunk keys; unwritten
chunks and shards with a `NaN` fill; deflated zip members; stepped, reversed and negative selections; arrays
without `t` or `c`, with one channel, in `yxc` order, at the zip's root and without a group; every `t` and `c`
error; and that open requests no chunk.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
