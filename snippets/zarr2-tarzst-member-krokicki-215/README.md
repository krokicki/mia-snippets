# zarr2-tarzst-member-krokicki-215

Reads one Zarr v2 array whose directory is a set of members of a zstd-compressed tar archive (`set.tar.zst`
holding `zarr_data/set_test/images.zarr/{.zarray, 0.0.0.0, 1.0.0.0, ...}`). Exactly one URL per array: the
archive's plain URL. The array is named by `params.array`, not by `<url>::<path>`, because `io` reads `::` as a
zip member (and `harness fetch` would fail on such a URL).

It is written for archives too large to hold (the record's reach 4.41 GB): neither the archive nor its inflated
bytes are held whole in memory or written anywhere by the snippet.

- **Inflating without a streaming decoder.** A zstd frame has no index and starts only at its first byte, and
  the harness environment has a one-shot zstd decoder only (`imagecodecs.zstd_decode`: a whole frame in, its
  whole content out). The snippet walks the frame itself, which needs no decoding: a frame header, then blocks of
  at most 128 KiB, each behind a 3-byte header that gives its kind (raw, RLE, compressed) and length. It has the
  decoder inflate one *piece* at a time, 64 MiB of archive bytes (or four windows, when that is more), as a frame
  of its own:

  `frame header | the frame's earlier compressed blocks, over a window of zeros | the window before the piece, as raw blocks | the piece`

  A compressed block depends on the stream before it in two ways. Its matches copy from the last `Window_Size`
  inflated bytes: the raw blocks put exactly those in front of the piece. Its entropy tables and repeat offsets
  may be those an earlier compressed block left: that state is a function of the compressed blocks' own bits,
  not of the bytes they copy, so replaying the frame's earlier compressed blocks in order leaves the decoder in
  the state the piece was written for. What the replay inflates is dropped; the piece is the output's tail.
  Raw and RLE blocks carry no state and are not replayed. On the sample archive the piecewise result was compared
  with a one-shot decode of the whole file, byte for byte, down to pieces of a single block (1148 pieces).
- **Reading again.** Each piece keeps its archive offset and the window before it (2 MiB for these archives), so
  a later read of a chunk inflates the piece or two holding it, from bytes `io` has cached. The first time a
  piece is read again, a replay of only the 64 compressed blocks before it is tried and its piece compared, byte
  for byte, with the full replay's; where they agree, later reads of that piece replay those 64. The two pieces
  read last are kept inflated.
- **The tar** is walked forward with `tarfile` over the inflated stream, as far as the members asked for:
  `open_array` walks until it meets `<array>/.zarray`, a read until it meets its chunks. Member names are
  compared without a leading `./`. A chunk the archive does not hold reads as `fill_value` (known only at the
  archive's end). A raw and its label in one archive share one walk and one index: the module keeps the two
  archives opened last.
- **`array`**: the array's directory in the tar, the one that holds `.zarray`, e.g.
  `zarr_data/cryonuseg_test/images.zarr`. How it is chosen: open once without it, or with a path that is not
  there. The error then lists every array directory of the archive with its shape and dtype (the first 60,
  sorted): `... set params.array to one of its 6 Zarr v2 array directories (those holding a .zarray):
  zarr_data/cryonuseg_test/images.zarr (shape (5, 512, 512, 3), uint8), ...`. That error costs the whole
  archive, since a tar is listed only by walking it. An archive with a single array needs no param. An archive
  without any `.zarray` lists its files instead.
- **`axes`** (optional): the dimensions in the order `.zarray` stores them, one letter of `czyx` each. Default
  by rank: 2 dimensions `yx`, 3 `zyx`, and 4 whose last is at most 4 `zyxc` (a stack of images with their samples
  last, as `N x 512 x 512 x 3` RGB patches). Any other shape fails at open and asks for it, e.g. `zcyx` for
  `N x C x Y x X`. `.zarray` names no axes, so the default is a reading of the shape: check it against the
  record.
- **Presented axes.** The stored dimensions in the order `z, c, y, x`: `N x Y x X x 3` is `zcyx` with shape
  `(N, 3, Y, X)`, `N x Y x X` is `zyx`. For a stack of patches `z` is the patch index, not depth.
- **Chunks.** Compressor `blosc`, `zstd`, `zlib`, `gzip` or none; no filters; C or F order; `.` or `/`
  `dimension_separator`; plain bool, integer and float dtypes, returned in native byte order. Anything else fails
  at open, saying what `.zarray` has. `access` is `chunk`; `read` decodes the chunks its region touches (256 MiB of
  decoded chunks are kept per array) and returns the region.
- **Voxel size.** `None`: `.zarray` has no place for one.
- **Several frames.** A file of several zstd frames one after another (`pzstd`, `cat a.zst b.zst`) is their
  concatenation, and each frame is replayed on its own; skippable frames are skipped.
- **A server without Range.** Where `io.open` or a range read raises `NeedsFetch`, the archive is staged whole
  with `io.fetch` and read from the staged file.

## Known limits

- Bytes and time: a member costs every archive byte before it. `open_array` reads up to the array's `.zarray`,
  the first read of a chunk up to that chunk, once per job; arrays near the archive's end cost the archive.
- The replay grows with the frame's compressed blocks before a piece, so the first walk is quadratic in them.
  That is small where the archive holds data that is compressed already, as a Zarr store with a compressor is
  (the sample: 184 compressed blocks of 1148, 13 % of the bytes; the Xenium archive: 11 %). A frame whose
  compressed blocks inflate to more than 2 GiB fails with an error that says so: such an archive needs a
  streaming zstd decoder, which is not on the harness allowlist.
- Windows over 128 MiB (`--long` above 27) and frames that need a dictionary fail at the frame header. A frame's
  content checksum is not verified (the frames built for the decoder carry none).
- Zarr v2 arrays only: no groups' metadata (`.zattrs`, multiscales) is read, and a Zarr v3 array (`zarr.json`)
  is not read. Sparse tar members and links are not followed.
- Each kept piece holds its window, so the index of an archive is about 1/32 of its size at a 2 MiB window, plus
  the frame's compressed blocks.

## Tested on

`zenodo-21224234-vitaminp-histology-cell-masks`: `VitaminP_cryonuseg_zarr_v1.tar.zst` (22 MB, one zstd frame,
window 2 MiB), `zarr_data/cryonuseg_test/images.zarr` (5 x 512 x 512 x 3 uint8, blosc-zstd, read as zcyx) with
`nuclei_masks.zarr` (5 x 512 x 512 int32 instance ids, zyx). Every array of the archive (test, train, val) was
compared with an independent decode of the same members.

The same record's larger archives were walked to their end through `harness smoke` with no `array`, for the
listing: `VitaminP_monuseg_zarr_v1.tar.zst` (147 MB, 102 arrays, `zarr_data/monuseg_<split>/<sample>/{images,
nuclei_masks}.zarr`) and `VitaminP_xenium_zarr_v1.tar.zst` (2.61 GB, one frame of blocks of about 20 kB, 54
arrays: `zarr_data/<organ>/{he,mif}/{images, nuclei_masks, cell_masks}.zarr`, the masks uint32, the mIF images
`N x 512 x 512 x 2` uint16, which the default reads as zcyx with two channels). The Xenium walk took 15 s of CPU
and 2.0 GB of memory at its peak; the rest of its 9 minutes was the download. Its first 240 MB inflated to the
same bytes with pieces of 64, 24 and 9 MiB. No array of those archives was bound or compared with another
decode.
