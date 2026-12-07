# zarr2-http-krokicki-37

Reads one Zarr v2 array stored as plain objects under an HTTP(S) URL (public `s3://` included): `.zarray`,
`.zattrs` and one object per chunk. It never lists the store. Chunk keys are computed from `.zarray`, so it
works on a bucket that has no directory index, where the array URL itself and every `<dir>/` URL answer 404.

It is `zarr2-http` (which it supersedes) with one thing changed: the `.zattrs` numbers that say where an array
lies, `resolution` / `voxel_size` and `offset`, are read **per spatial dimension**, as funlib.persistence, daisy
and gunpowder write them. An array with channels has fewer numbers than dimensions: E11bio PRISM's raw is
18 × 300 × 650 × 650 with `resolution [400, 168, 168]`. `zarr2-http` wanted one number per dimension, so such an
array reported no voxel size and could not be a `grid`, and it refused a `grid` of another rank. Here:

- a channelled array reports its voxel size from its three numbers;
- `params.grid` compares the two arrays over z, y and x only, so a rank-3 `zyx` label that is an offset crop of
  its rank-4 `czyx` raw is presented with the raw's `zyx` shape, and pairs with it shape-for-shape.

Everything `zarr2-http` read is read the same way (one number per dimension still works; a `c` entry is ignored).

- **URL.** Exactly one, either the array directory (`…/crop_0.zarr/raw`, trailing slash or not) or its
  `.zarray` object (`…/crop_0.zarr/raw/.zarray`). Both open the same array. **Prefer the `.zarray` form in a
  binding:** `harness fetch` and the prefetch of `harness stage` fetch every binding URL whole, and the
  directory URL is not an object (404), while `.zarray` is one with validators. The URL must be an array, not a
  group: for `full_dataset.zarr/raw/s0` bind the full path down to the array.
- **Metadata.** `.zarray` must say `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the
  array reports the native one), `order` `C` or `F`, no `filters`, and a `compressor` that is `null`,
  `zlib`, `gzip`, `blosc` or `zstd`. `dimension_separator` `.` (the default) and `/` are both read. Anything
  else raises at open, naming what was found.
- **Access.** Always `chunk`. `open_array` reads `.zarray` and `.zattrs` only (and the grid array's two, with
  `grid`). `read` fetches the chunk objects its region intersects, each whole, through `io.open` (`io.fetch`
  when the server gives no Content-Length or ignores Range), and decodes them; a chunk cannot be decoded in
  part, so one channel of one plane of an 18 × 128³ chunk costs that chunk. Decoded chunks are kept, most
  recently used first, up to 1 GiB over all the arrays a process has open (not per array, so a binding with many
  arrays does not multiply it): neighbouring planes and the other channels of the same chunks are not fetched or
  decoded again.
- **Missing chunks.** A chunk object the server answers **404** for is a chunk that was never written and
  reads as `fill_value` (`null` reads as 0), as in Zarr. Only 404 means that; any other status raises.
- **Axes.** By rank, in storage order: 2 → `yx`, 3 → `zyx`, 4 → `czyx`. Other ranks or orders need
  `params.axes`.
- **Where the numbers belong.** `.zattrs` `resolution`, `voxel_size` and `offset` are lists of numbers in world
  units. A list with one number per dimension is taken as it stands. A shorter list holds the spatial
  dimensions only: the dimensions `axis_names` does not mark as channels with a trailing `^`
  (`["c0^", "d0", "d1", "d2"]`), when the list has exactly that many numbers; otherwise, and without
  `axis_names`, the last dimensions. `resolution` and `voxel_size` are two names of one thing (daisy wrote the
  first, funlib.persistence writes the second, PRISM's files carry both): either is read, and a file whose two
  disagree is treated as saying nothing.
- **Voxel size.** Those numbers on the array's z, y and x axes, read as nanometres (the convention of these
  attributes). `None` when a spatial axis has no number, a number is not positive, the two names disagree, or
  `.zattrs` `units` names a unit other than nm (empty strings, as PRISM writes, are not a unit). No other
  convention (OME-NGFF `multiscales`, `pixelResolution`, `scale`) is read. It is what the file says: PRISM's
  400 × 168 × 168 nm is the expanded gel, not the tissue (see the example).

## Params

None of them needs anything but the binding and this snippet's own errors to be chosen.

- `grid` (optional): URL of another Zarr v2 array, in either URL form; normally the raw a label pairs with, taken
  from the binding's `raw` entry. The two arrays may differ in rank and in channels; they must have the same
  spatial axes. The opened array then has the **grid array's size on z, y and x** and its own size on `c`, if it
  has one. Its voxel 0 sits at index `(offset − grid offset) / resolution` per spatial axis, from both arrays'
  `.zattrs`; inside its own extent it returns its stored voxels, everywhere else its `fill_value`, and a part
  that sticks out of the grid is not reachable. Both arrays need an offset and a resolution for every spatial
  axis, the resolutions must be equal, the shift a whole number of voxels, and the array must touch the grid;
  otherwise open raises, quoting each array's shape and the `.zattrs` it has (`axis_names`, `resolution`,
  `voxel_size`, `offset`, `units`), which is what there is to choose from. A read wholly outside the array's
  extent costs no request. Use it for a label that is a crop of its raw, and also for a label that already has
  the raw's shape, so that the offsets are checked instead of assumed. Give the reason in the binding.

  It works in either direction: a raw bound with `grid` = its label is the raw cut to the labelled block
  (`czyx` 18 × 200 × 500 × 500 for PRISM's crop_0), should a binding want only annotated voxels.
- `axes` (optional): one `czyx` letter per array dimension, in storage order, when the default by rank is
  wrong. An array of another rank, or a value that does not fit, raises with the array's shape, its
  `axis_names` and the default. Give the reason in the binding.
- `grid_axes` (optional): the same for the array `grid` names, when its default by rank is wrong; normally the
  `axes` that array is bound with as a raw. Give the reason in the binding.

## Known limits

- **Outside a placed crop, "not annotated" reads as background.** With `grid`, a label that covers only a
  block of its raw returns `fill_value` (0) for the rest of the raw grid, and a harness crop drawn there gets
  an empty label although the structure may be present in the raw. Nothing in the array tells the two
  apart. PRISM's crop_0 labels cover 200 × 500 × 500 of a 300 × 650 × 650 raw: z planes 0–49 and 250–299 and a
  75-pixel frame have no annotation. Whoever binds such a label should know that it is only valid inside its
  block; restricting crops to it is the harness's or the plan's job, not this reader's (or bind the raw with
  `grid` = the label, see above).
- **Only `.zarray` (or the directory URL) is in the binding's `urls`.** As with `tiff-series-http`, the
  harness knows sources from `urls`: `crop.json` validators and `harness stage`'s `derived_from` cover the
  `.zarray` object, while `.zattrs`, the chunk objects and the `grid` array are read through `io` (counted,
  host-checked, validators in `io.validators`) but are not prefetched, so an offline re-stage from the cache
  cannot reach them.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`)
  makes an unwritten chunk an error, not `fill_value`.
- Each chunk object costs a HEAD and a GET, and is read whole even for one row of one channel. PRISM's
  `raw/s0` chunks hold all 18 channels of 128³ voxels, about 11 MB stored and 38 MB decoded each, so a 256 × 256
  patch of one channel costs up to 9 of them (the four test crops below fetched 389 MB).
- Offsets and resolutions are compared as the files give them, both read as nanometres; a `units` attribute is
  only looked at to decide whether a voxel size is reported.
- Zarr v2 only: no `zarr.json` (v3), no shards, no groups or consolidated metadata, no filters, no
  structured, string or object dtypes, no `lz4`/`bz2`/`lzma` compressors.
- No pyramid: one array is one resolution level (`raw/s0`, not `raw`).

## Example

`examples/e11bio-prism-ca3-expansion-neuron-tracing.yaml`: E11bio PRISM on `e11bio-prism.s3.amazonaws.com`.

| array | stored | `.zattrs` | presented |
|---|---|---|---|
| `instance/crop_0.zarr/raw` | 18 × 300 × 650 × 650 uint8, blosc-lz4, chunks 3 × 38 × 163 × 163 | `axis_names [c0^,d0,d1,d2]`, offset `[243600,1153656,2342928]`, resolution `[400,168,168]` | `czyx`, as stored |
| `instance/crop_0.zarr/labels` | 200 × 500 × 500 uint64, blosc-lz4 | offset `[263600,1166256,2355528]`, resolution `[400,168,168]` | `zyx` 300 × 650 × 650, own voxels from (50, 75, 75) |
| `full_dataset.zarr/raw/s0` | 18 × 1382 × 10856 × 21316 uint8, zstd, `/` keys, chunks 18 × 128³ | no `axis_names`, offset `[0,0,0]`, resolution `[400,168,168]` | `czyx`, as stored |
| `full_dataset.zarr/local_segmentation/s0` | 1358 × 10802 × 21262 uint64, blosc-lz4, `/` keys, chunks 160³ | offset `[4800,4536,4536]`, resolution `[400,168,168]` | `zyx` 1382 × 10856 × 21316, own voxels from (12, 27, 27) |

All four report 400 × 168 × 168 nm (z, y, x). That is the file's statement, in the expanded gel; the record's
80 × 35 × 35 nm is the tissue size after ~5× expansion, which no attribute of the arrays holds.

Tested on that data with `harness smoke` (ok, no warnings) and `harness crop --n 4` with `harness verify` and
`harness preview`, and against zarr-python reading the same chunk objects fetched separately: plane 100 of the
crop_0 label is found at plane 150, rows and columns 75–574 of the presented array, with 0 around it (10 ids, max
693, as the record says), three raw channels of plane 150 are equal, and a 160 × 160 box of
`local_segmentation/s0` chunk `4/50/52` is found 12, 27, 27 voxels further on the raw grid. Drawn over the
maximum of the 18 raw channels, the crop_0 label outlines follow cell profiles. Two things about the data, not
the reader: one channel of one plane is often nearly empty (the barcodes are sparse per channel), and
`local_segmentation/s0` is sparse where it was sampled (many chunks unwritten, a few ids per 256 × 256 box).

`zstd` and blosc-lz4 chunks, `/` keys, unwritten chunks and three-number attributes are met on this data;
`zlib`, `gzip` and uncompressed chunks, `F` order, big-endian and multi-byte dtypes, a label with its own `c`,
channels-last `axis_names`, `voxel_size` without `resolution`, clipped placements and every error above were
checked against arrays written by zarr-python over a local range server, as were `zarr2-http`'s cases (equal
rank, one number per dimension).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
