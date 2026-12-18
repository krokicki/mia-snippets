# zarr3-zip-plane-stack-i1050

Reads one **plain Zarr v3 array inside a zip** whose last two axes are y and x and whose axes before them count
independent pictures (a field of view, a well), and presents it as a stack of yx planes. Written for issue 1050
(S-BIAD4378, *Chlorella vulgaris* in 96-well plates): arrays of shape (9, 96, 1024, 1024) = (field of view,
well, y, x) with no `dimension_names` and no multiscales anywhere, which `ome-zarr3-zip-i330` refuses because
it needs axes named t, c, z, y, x.

- **URL.** Exactly one, one array per binding entry: the array's directory inside the zip,
  `<zip url>::<array dir>`, or its `zarr.json` member (`…::<array dir>/zarr.json`). Both open the same array.
  **Prefer the `zarr.json` form in a binding**: it is a member of the zip, the directory is not, and
  `harness fetch` fetches every binding URL. No globs. A URL that names no array (the zip alone, a group, a
  misspelt directory) raises an error that **lists the arrays of the zip**, so one `harness smoke` with the bare
  zip URL gives every `<array dir>` to bind.
- **Axes.** The file names none, so nothing is read from a name: the last two axes are y and x, and every axis
  before them is a *leading* axis whose entries are separate pictures. Kept leading axes are flattened in C
  order into `z` (`zyx`); with none kept, or an array of two dimensions, the array is `yx`. **`z` here counts
  pictures, it is not depth**: neighbouring planes are different wells. If the array does have
  `dimension_names`, they appear in the errors, and names that put `y` or `x` anywhere but last are refused.
- **Array metadata** (`<array dir>/zarr.json`): `zarr_format` 3, `node_type` `array`, at least two dimensions,
  a `regular` chunk grid, `data_type` bool, (u)int8–64 or float16–64, `chunk_key_encoding` `default` or `v2`
  with either separator, no storage transformers. `codecs`: `bytes` (either endian; the array reports the native
  one), then at most one of `zstd`, `gzip`, `blosc`, then at most `crc32c`. Anything else (`sharding_indexed`,
  `transpose`) raises at open, naming what was found.
- **Types.** As stored. An int64 label array is presented as int64, on the same grid as a raw array of the same
  shape opened with the same `index`, so label plane `z` lies on raw plane `z`. A float array is a float array:
  bind it as raw, not as a label.
- **Voxel size.** `None`: a plain array states none.
- **Access.** `plane` when one chunk spans a whole yx plane (S-BIAD4378: chunks 1×1×1024×1024), otherwise
  `chunk`. `open_array` reads the zip's directory (`io.list`, cached by the harness) and the array's
  `zarr.json`; no chunk. `read` takes each chunk the region touches as one whole zip member and decodes it
  whole: a zstd, gzip or blosc chunk has no part that can be read alone here. A member the zip **deflates** (all
  of S-BIAD4378's are, zstd chunks included) cannot be read by range and is staged with `io.fetch`, which
  inflates it and checks its CRC; a stored member is read by range. Up to 128 MiB of decoded chunks are kept
  per array.
- **Missing chunks.** A chunk the zip has no member for was never written and reads as `fill_value` (a number,
  or `NaN`/`Infinity`/`-Infinity` for floats).
- Members that are not part of the store are ignored: directory entries, and the `__MACOSX/…/._*` sidecars one
  of the S-BIAD4378 zips carries.

## Params

`index` (list, optional) is the only one, and the snippet's own error is all that is needed to choose it: open
the array with a wrong `index` (say `[]`) and the error names every leading axis and its range, e.g.
`… has shape (9, 96, 1024, 1024): before its yx plane (1024 x 1024) axis 0 has 9 entries (0..8); axis 1 has 96
entries (0..95)`.

- One entry per leading axis, in storage order: a 0-based index fixes that axis, `null` keeps it.
- **Left out**: every leading axis is kept. For two leading axes of lengths n0 and n1 the array is `zyx` with
  n0·n1 planes and `z = i0 * n1 + i1` (S-BIAD4378: 864 planes, `z = field of view * 96 + well`).
- `[3, null]`: field of view 3, its 96 wells as `z`. `[null, 40]`: well 40, its 9 fields of view as `z`.
- `[3, 40]`: that one picture, `yx`.
- A list of another length, an entry that is not an integer or null, or an index out of range raises with the
  ranges as above.

A raw and its label take the same `index`. The opened array also has `plane_index(z)`, the stored leading
index of a plane (not part of the `Array` contract).

## Known limits

- **One array per binding entry**, no glob, no pyramid, no channel axis: two channels stored as two arrays are
  two raws.
- **y and x must be the last two axes.** There is no axes param; an array laid out otherwise needs another
  snippet.
- **A read costs whole chunks.** No shards and no partial decoding: a chunk much larger than the region is
  still fetched and decoded whole.
- **Only the URL's member is in the binding's `urls`.** The chunk members are read through `io` (counted,
  host-checked, the zip's validators recorded) but are not prefetched by `harness fetch`.
- **Checksums.** `io.fetch` checks the zip's CRC of a deflated member. A `crc32c` codec on a chunk is skipped
  over, not checked, and neither is the zip's CRC of a stored member read by range.
- Zarr v3 only, no variable chunk grids, no structured, string or complex types, no consolidated metadata
  needed or read.

## Example

`examples/s-biad4378-chlorella-vulgaris-bf-chlorophyll.yaml`: the record's sample archive
`experiment_batches_20260112_161051_665_features.zarr.zip` (15.9 GB) on `ftp.ebi.ac.uk`: both
`raw_intensities` arrays (uint16) and both `segmentation/label_image` arrays (int64), each `zyx`
(864, 1024, 1024), `plane` access. `harness smoke` fetched 6.1 MB from an empty cache, most of it the zip's
directory (25,838 entries, read once per zip); a plane is a member of 12 KB to 3.7 MB. `harness crop --n 4`
made 4 crops with no content rejection, three of the fluorescence picture and one of the brightfield picture,
with the outlines on the cells.

**In six of the seven archives the two `raw_intensities` arrays carry each other's name.** In the sample
archive `raw_intensities/CY5` is the brightfield picture (grey background, dark cells) and `raw_intensities/BF`
the chlorophyll fluorescence (dark background, bright chloroplasts), while `processed_intensities`,
`segmentation/intensity_image` and the labels are named as they are: `processed_intensities/BF` correlates
0.93 to 0.99 with `raw_intensities/CY5` and `processed_intensities/CY5` 0.94 to 0.97 with `raw_intensities/BF`
(planes (0, 0), (4, 50) and (8, 95)). `label_image/BF` outlines whole round cells, `label_image/CY5` the
fluorescent area of each cell, and overlays show each on its own picture only. So the binding pairs
`raw_intensities/CY5` with `label_image/BF` and `raw_intensities/BF` with `label_image/CY5`. On plane (4, 50)
of every archive (raw p1/p50/p99, and the correlation of each raw with `label_image/CY5 > 0`):

| archive | `raw_intensities/BF` | `raw_intensities/CY5` | named |
|---|---|---|---|
| 20251209_091846_235 | 6105/12842/19217, −0.40 | 231/6478/65535, 0.68 | as they are |
| 20260105_125955_886 | 1522/17950/65535, 0.69 | 25771/50043/65535, −0.16 | exchanged |
| 20260105_161353_802 | 859/7561/65535, 0.78 | 24847/50191/65535, −0.28 | exchanged |
| 20260105_203447_582 | 1209/12954/65535, 0.75 | 31774/56216/65535, −0.22 | exchanged |
| 20260112_112101_320 | 674/5572/29386, 0.76 | 7942/15128/24316, −0.11 | exchanged |
| 20260112_135035_609 | 439/3133/26664, 0.80 | 6154/12813/20912, −0.12 | exchanged |
| 20260112_161051_665 | 515/2111/26240, 0.79 | 6594/14674/19848, −0.25 | exchanged |

That is one plane per archive (three, with overlays, in the sample archive): look at a crop of each archive
before binding it. The snippet reads the array a URL names and knows nothing of this.

What else was checked on the data:

- **All seven archives open.** Each has the ten arrays of the sample, (9, 96, 1024, 1024) with chunks
  1×1×1024×1024, `bytes` + `zstd`, every member deflated by the zip; root attributes `n_batches` 9,
  `n_images_per_batch` 96, `channels` [BF, CY5]. `20251209_091846_235` has 25,958 `__MACOSX` sidecar members
  beside its store.
- **Unwritten label chunks are blank wells.** The raw arrays have all 864 chunks; `label_image` and
  `mask_image` lack the chunks of a few wells (sample archive: wells 36 and 41 in all nine fields of view, 18
  planes per array; in other archives also wells 19, 24 or 32, not always in every field of view). In the
  sample archive those raw planes are flat (field of view 4: `raw_intensities/BF` p1 to p99 90 to 116, against
  381 to 24523 in well 40), so a label of zeros is what the file means.
- **`index` and regions agree.** `[4, 50]`, plane 50 of `[4, null]`, plane 4 of `[null, 50]` and plane 434 of
  the whole stack are the same picture, and boxes read from a plane equal cuts of the whole plane.
- **`mask_image`** (not bound: it would have `label_image`'s `label_key` on the same raw) covers every pixel of
  `label_image` and 4 to 7 percent more, with 6 to 11 percent more ids, numbered differently (six planes).

Other layouts and the errors were checked against arrays written by zarr-python 3.4, zipped stored and
deflated, over a local range server, every read compared with the array in memory (830 comparisons): two
leading axes, three, one and none; chunks of one plane, of several planes and of part of a plane; `zstd`,
`gzip`, `blosc`, uncompressed big-endian and `crc32c` chunks; uint8, uint16, int32, int64, float32, float64
and bool; `default` keys with `/` and `.`, and `v2` keys; unwritten chunks with a `NaN` fill; every
combination of fixed and kept leading axes; stepped, reversed, negative, empty and out-of-range selections;
`dimension_names`; arrays nested in groups; the errors for shards, `transpose`, a group, a missing array, two
URLs and every wrong `index`; and that open requests no chunk.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
