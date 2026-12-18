# zarr2-zip-crop-stack-i1127

Reads **plain Zarr v2 arrays of picture crops stored as members of a zip** and presents them as one stack of
planes. Such an array has more dimensions than a picture: the dimensions before the picture count independent
pictures, then come the channels, y and x. Written for issue 1127 (Zenodo 17257606, *E. coli* in microfluidic
droplets under antibiotics): `Antibiotics.zip` holds 56 arrays
`<Antibiotic>/<experiment>/[<set>/]day{1,2}/BF_TRITC_aligned.crops.zarr` of shape (500, 6, 2, 300, 300) =
(droplet, chip, channel, y, x), with no `.zattrs`. `zarr2-zip-array-points-csv-i755` and
`zarr2-zip-instance-masks-i635` refuse them: they name each dimension one of c, z, y, x, once, so five cannot be
named.

- **URLs.** One or more, each the `.zarray` member of an array, `<zip url>::<array dir>/.zarray`, the array's
  directory, `<zip url>::<array dir>`, or a **glob** over `.zarray` members,
  `<zip url>::*/BF_TRITC_aligned.crops.zarr/.zarray` (`fnmatch` syntax, `*` crosses `/`; resolved with
  `io.expand`). Prefer the `.zarray` forms in a binding: they are members of the zip, a directory is not, and
  `harness fetch` fetches every binding URL. A glob that matches anything but `.zarray` members is refused, and
  so is an array named twice. A URL that names no array (a group, a misspelt path, a glob without a match) raises
  an error that **lists the `.zarray` members of the zip**, those below the URL first, up to 40.
- **One stack.** The arrays follow one another along z in the order of the URLs, a glob's in the order of their
  names. They must have the same number of dimensions and agree in c, y, x and dtype (the error says which
  arrays differ); their counting dimensions may differ in length.
- **Axes.** The files name none, so they are a param with a default (below). The array is `zcyx`, or `zyx` when
  the arrays have no channel dimension; `cyx` or `yx` when one array is bound with every counting dimension
  fixed. **`z` counts pictures, it is not depth**: neighbouring planes are different droplets. The harness
  draws a crop on one plane of one channel, which is what a 2D record wants.
- **Plane number.** The kept counting dimensions are flattened in C order: for (500, 6, …) plane
  `z = droplet * 6 + chip`, 3000 planes per array, and array k of a glob starts where array k - 1 ends. The
  opened array also has `plane_index(z)`, which gives the array's URL and the stored index of a plane (not part
  of the `Array` contract).
- **`.zarray`.** `zarr_format: 2`, two or more dimensions, a bool, integer or float `dtype` (any byte order; the
  array reports the native one), `order` `C` or `F`, no `filters`, `compressor` `null`, `blosc` (any inner codec
  and shuffle), `zlib`, `gzip` or `zstd`, `dimension_separator` `.` (the default) or `/`. Anything else raises
  at open, naming what was found.
- **Voxel size.** `None`: a plain array states none (the record found none anywhere for this dataset).
- **Open.** `open_array` reads the zip's directory (`io.list`) and each array's `.zarray`, staged with
  `io.fetch`, four at a time when there are several: each is a request of its own. No chunk.
- **Read.** A region is read plane by plane, each from the chunks under it.
  - **A blosc chunk is not decoded whole.** blosc compresses a chunk in blocks and its 16-byte header is
    followed by a table of where each block starts. The snippet reads the header and the table, then only the
    blocks under the rows it needs, each decoded by blosc itself as a frame of that one block. Zenodo 17257606:
    a chunk is 62 droplets x 6 chips x 2 channels, 133.9 MB decoded, in 511 blocks of 256 KiB; one plane
    (180 kB) lies in one or two of them.
  - **Where the zip stores the member**, that is all that is fetched: the header and the blocks, by range (`io`
    reads ranges in 1 MiB pieces and keeps them). **Where the zip deflates the member, as Zenodo 17257606 does
    for every chunk** (81.5 to 82.2 MB deflated to about 66 MB), no part of it can be read by range: the
    member is staged whole with `io.fetch`, once per job, and the blocks are then read from the staged file.
    **So the first plane read from a chunk of this dataset costs about 66 MB, and the other planes of that
    chunk nothing more.**
  - An uncompressed chunk is read by range, rows only. A `zlib`, `gzip` or `zstd` chunk, an F-ordered chunk and
    a blosc frame whose table this snippet cannot use (not blosc format version 2) are decoded whole.
  - Up to 256 MiB of decoded blocks are kept per opened stack, most recently used, and eight chunk members stay
    open.
- **Missing chunks.** A chunk the zip has no member for was never written and reads as `fill_value` (`null`
  reads as 0), as in Zarr. Whether a member exists is read from the zip's directory, so it costs no request.
- **Access.** `plane` when one chunk spans the whole yx plane in every array (all of Zenodo 17257606), else
  `chunk`.

## Params

Both are chosen from the binding, the record and this snippet's own errors; nothing else has to know the
format.

- **`axes`** (optional): one letter for each stored dimension, in stored order: `i` for a dimension that counts
  independent pictures, `c` for the channels (at most one), `y` and `x` (one each), in any order. **Default: the
  last two dimensions are y and x, the one before them c, and every dimension before that i**: `iicyx` for five
  dimensions, `icyx` for four, `cyx` for three, `yx` for two. Chosen from what the dataset says about its
  arrays, since the store says nothing: set it when the dimension before y and x is not a channel (`iiyx`) or
  the picture is not stored last. A value that does not fit raises an error with the first array's URL and
  shape, which is what there is to choose from. Depth cannot be named: a dimension is either a count of
  pictures or part of one, and an array with a real z axis belongs to `zarr2-zip-array-points-csv-i755` or
  `zarr2-zip-instance-masks-i635`.
- **`index`** (optional): one entry for each `i` dimension, in stored order: a 0-based index that fixes it, or
  `null` to keep it. It applies to every array of the stack. `[null, 2]` is chip 2 of every droplet (500 planes
  per array), `[17, null]` the six chips of droplet 17, `[17, 2]` that one picture per array. Left out, every
  counting dimension is kept. To see what there is to choose from, open with a wrong `index` (say `[]`): the
  error gives each counting dimension and its range, e.g. `dimension 0 has 500 entries (0..499); dimension 1 has
  6 entries (0..5)`, and when the arrays differ in a length, the range that is in all of them and which arrays
  are too short for the index given.

## Known limits

- **A deflated chunk member is fetched whole** (above): a zip's deflate has no index. With Zenodo 17257606 a
  crop on a new chunk is about 66 MB, so a job's byte cap holds about 75 chunks at 5 GB.
- **Only the `.zarray` members are in the binding's `urls`.** The chunk members are read through `io` (counted,
  host-checked, the zip's validators recorded) but are not prefetched by `harness fetch`.
- **One plane size and type per stack.** Arrays that differ in c, y, x or dtype are separate binding entries.
- **No depth, no time, no pyramid, no NGFF metadata.** An NGFF image group is `ome-zarr2-zip-i303`'s.
- **Checksums.** `io.fetch` checks the zip's CRC of a member it stages. A stored member read by range is not
  checked against the zip's CRC; blosc checks the lengths of what it decodes.
- No `filters`, no structured, string or complex types, Zarr v2 only.

## Example

`examples/zenodo-17257606-ecoli-droplets-antibiotic-morphology.yaml` binds the array the issue names as its
test file, `Ampicillin/20220614-MIC-e.coli-amp-LB-2/day1`, and, through a glob, the two arrays of
`Ampicillin/20220614-MIC-e.coli-amp-LB-1` (`day?`). No labels: the dataset's only annotation is a table of
classes per droplet in `database.db` (SQLite), with no pixel mask, and the record says the mapping from its
rows to a crop is inferred, not documented.

The whole dataset is one entry, `…/Antibiotics.zip/content::*/BF_TRITC_aligned.crops.zarr/.zarray`: 56 arrays,
168,000 planes of two channels. It opens with 56 small requests (the `.zarray` members), which Zenodo's request
limit can stretch to minutes.

What was checked on the data:

- **All 56 `.zarray` members were read**: every array is (500, 6, 2, 300, 300) `<u2`, blosc lz4 with byte
  shuffle, `fill_value` 0, C order, keys with `.`. The chunks differ: (62, 6, 2, 300, 300) in 33 arrays,
  (50, 6, 2, 300, 300) in 21 and (62, 3, 2, 300, 300) in 2; in each, every chunk has its member (9, 10 and 18).
  With 62 droplets to a chunk the last chunk reaches past droplet 499, and is zero there in the test array.
- **What the dimensions are.** The 24 pictures of droplets 496 to 499 of the test array were looked at.
  Channel 0 is a brightfield picture of one square well (1758 to 37170), channel 1 the same field in
  fluorescence, dark with a few bright spots (403 to 1449; the record's sample statistics, BF and TRITC). Every
  picture along dimension 0 and along dimension 1 is a different well, and the pictures of one column of
  dimension 1 share their framing: dimension 1 is the chip, not a focus series, as the record says (the chip
  overview `BF_TRITC_aligned.zarr` is (6, 3, y, x) with `channel_axis` 1 named BF, TRITC, mask).
- **Reading by block is reading the chunk.** The 48 planes of the test array's last chunk, read through the
  snippet block by block, equal the same chunk decoded whole by blosc.
- `harness smoke` and `harness crop --n 4` on the example binding: see the pull request.

Other layouts and the errors were checked against arrays written with numcodecs and zipped, stored and
deflated, over a local range server, every read compared with the array in memory (116 tests): blosc with lz4,
lz4hc, blosclz, zlib and zstd inside, byte shuffle, bit shuffle and none, block sizes that divide the chunk and
that leave a shorter last block, blocks blosc stored uncompressed and a chunk it stored whole; `zlib`, `gzip`,
`zstd` and uncompressed chunks; uint8, uint16, int32, big-endian uint16, float32 and float64; C and F order;
`.` and `/` keys; chunks of several planes and of part of a plane; an unwritten chunk with a nonzero fill;
arrays of two to six dimensions; `axes` with the picture stored first or between the counting dimensions;
every combination of fixed and kept counting dimensions; a glob over arrays of different lengths, explicit URLs
in another order, and `index` over several arrays; stepped, reversed, negative, empty and out-of-range
selections; the errors for a group, a missing array, a glob without a match or matching chunk members, an
array named twice, arrays of different rank, plane size or type, Zarr v3, filters, an unknown compressor and
every wrong `axes` and `index`; and that one plane of a 134 MB chunk which the zip stores (32 MB of blosc) is
read with 2 MiB fetched.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
