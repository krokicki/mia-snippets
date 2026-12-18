# zarr2-zip-instance-masks-i635

Reads one **plain Zarr v2 array whose store is a directory inside a zip**: `.zarray` and every chunk are zip
members, and nothing above the array is an NGFF image group (only `.zgroup` files). With `instance_masks` it
reads a label stored as **one mask per object along an axis** and presents it as one array of instance ids.

Written for issue 635 (FISBe, Zenodo 10875063): each sample is `<split>/<sample>.zarr/volumes/raw` (c, z, y, x)
and `volumes/gt_instances` (neuron, z, y, x) inside `fisbe_v1.0_completely.zip` or `fisbe_v1.0_partly.zip`.
`ome-zarr2-zip-i303` refuses these arrays because it takes the axes from the multiscales of an NGFF group, and
`zarr2-zip-jpegxr-cz-markers` reads JPEG XR chunks only.

- **URL.** Exactly one: the array's directory inside the zip, `<zip url>::<array dir>`, or its `.zarray` member
  (`…/volumes/raw/.zarray`). Both open the same array. **Prefer the `.zarray` form in a binding**: it is a
  member of the zip, the directory is not, and `harness fetch` fetches every binding URL.
- **No globs: one array per binding entry.** An array is one grid, and the samples of a set like FISBe differ in
  shape (z 345 to 431, y 680 to 1058, x 680 to 911 in the first zip), so each sample is a raw entry and a label
  entry that `pairs_with` it. The arrays of a zip are the directories of its `.zarray` members:
  `harness list <zip url>` prints the members, and a url that names no array (a group such as `…/volumes`, a
  misspelt path) is refused with the zip's Zarr v2 arrays listed, those under the url first, up to 40 of them.
- **Axes.** A plain Zarr array names none. By rank, in storage order: 2 → `yx`, 3 → `zyx`, 4 → `czyx`. Another
  order, or another rank, needs `params.axes`.
- **`.zarray`.** `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array reports the native
  one), `order` `C` or `F`, no `filters`, `compressor` `null`, `blosc` (any inner codec and shuffle), `zlib`,
  `gzip` or `zstd`, `dimension_separator` `.` (the default) or `/`. Anything else raises at open, naming what
  was found.
- **Voxel size.** `None`, always: no attribute convention is read. FISBe's raw arrays have no `.zattrs` and
  its `gt_instances/.zattrs` hold `dim_neurons` only (below).
- **Open.** `open_array` reads the zip's directory and `.zarray`. No chunk. The directory is read by the snippet
  (`io.open` on the zip, its tail, once a process and zip): `io.list` gives the members' names, and reading
  members together takes their offsets. `.zarray` is staged with `io.fetch`, as `harness fetch` stages it.
- **Read.** `read` gets the chunk members its region intersects, in as few requests as that takes, because a
  request is what a host like Zenodo limits (below):
  - **A short member** (at most 128 KiB as the zip holds it, stored or deflated) is cut out of a range read of
    the zip at its local header and inflated here, its size and CRC-32 checked against the directory. `io`
    reads a range in 1 MiB blocks and keeps them for the job, so the members beside it come in the same
    request, and before a region is decoded its short members that lie within 1 MiB of each other are asked
    for in one read. FISBe's `gt_instances` arrays are 92 to 198 KB of the zip each in the three samples bound,
    all their chunks side by side: **a whole label array is one request, or two** where it lies across a block
    boundary, whatever is read of it and however often.
  - **A longer member** (FISBe's raw chunks, 0.3 to 1.5 MB each, scattered over the 230 to 250 MB of their
    array in no order) is staged with `io.fetch`: its own bytes in one request, and none when the dataset cache
    holds it. The long members of one region are fetched four at a time, which is what `io` has in flight at
    once.

  A chunk is decoded once and kept: up to 256 MiB of decoded chunks over all the arrays a process has open, most
  recently used, and always the last one.
- **Missing chunks.** A chunk the zip has no member for was never written and reads as `fill_value` (`null`
  reads as 0), as in Zarr. Whether a member exists is read from the zip's directory, so it costs no request.
- **Access.** `plane` when one chunk spans the whole yx plane, else `chunk`.

## Params

Neither needs anything but the binding, the record and this snippet's own errors to be chosen.

- **`axes`** (optional): one letter of `c z y x` per dimension in storage order, each once, with `y` and `x`
  among them (`zyxc`, `cyx`). Chosen from what the dataset says about its arrays; the default by rank is right
  for FISBe (its description gives raw as c, z, y, x). Axes that do not fit, and an array of five or more
  dimensions bound without them, are refused with the array's shape and chunks, which is what there is to
  choose from. A `t` axis cannot be named.
- **`instance_masks`** (optional, `true`): the axis named `c` counts masks, one per object, each zero outside
  its object. The array is then presented **without `c`** (FISBe's `gt_instances`: `zyx`, its raw's grid):
  - **id = mask index + 1**, and 0 where no mask is set. A mask is set where it is nonzero, whatever the value.
  - **Where masks overlap, the lowest id wins**: a voxel inside several masks gets the id of the first of them
    along `c`. One array of ids cannot say that a voxel belongs to two objects, so the later objects lose those
    voxels; nothing marks them. Neurons do cross in FISBe, which is why it stores one mask per neuron.
  - dtype is the smallest unsigned integer type that holds the number of masks: `uint8` up to 255.
  - An array with no mask at all (size 0 along `c`) reads as all 0.

  It is chosen when the record says the label is one mask per object (FISBe: `encoding: one-hot`, "its first
  axis counts neurons"), which shows in the arrays as a first dimension that changes from sample to sample
  while the others match the raw. Without it the same array opens as stored (`czyx`, `c` = the masks), pairs
  with its raw all the same, and a label crop then shows mask 0 alone: one object, not the label. On an
  array without a `c` axis, or of a float type, the param is refused with the array's axes and shape.

## Known limits

- **A raw chunk is fetched and decoded whole, and each is one request.** A 256×256 patch of one plane crosses 16
  to 25 chunks of a `(3, 64, 64, 64)` array and 4 to 9 of a `(1, 54, 171, 172)` one. Zenodo allows 133 requests
  a minute to an address and client, a window that every harness job at the address shares: while this was
  written it answered about three requests in four with 429, which the harness asks again. A job that read one member
  at a time got about five answers a minute, one with four in flight about 25. Reads of raw there are slow,
  not wrong. Reading more of the zip per request would take fewer
  (a chunk's neighbours in the zip are not its neighbours in the volume, so that is bytes nobody asked for),
  and this snippet does not do it.
- **A short member read by range costs its 1 MiB block** the first time, where `io.fetch` would bring its few KB:
  the price of the request that its neighbours then do not need. Members read this way are in the job's block
  cache, not in the dataset cache.
- **The zip's directory is read once more than the harness reads it** when the harness has it from its dataset
  cache (7 MB of `fisbe_v1.0_completely.zip`, 10 MB of `fisbe_v1.0_partly.zip`, one or two requests each);
  otherwise both read the same cached blocks.
- **A channel axis is read with its chunks.** A `(3, 64, 64, 64)` chunk holds all three channels, so one
  channel's patch fetches the others too. With `instance_masks` every mask is read for any region: that is
  what resolving the ids takes.
- **Only the url's member is in the binding's `urls`.** The chunk members are read through `io` (counted,
  host-checked, the zip's validators recorded) but are not prefetched by `harness fetch`.
- **`dim_neurons` is not read.** FISBe's `gt_instances/.zattrs` list the neurons its evaluation treats as dim
  (`[1, 3]` in VT027175-20171031_62_H3, `[]` in others; the train samples have no `.zattrs`). The numbers look
  like the ids presented here (1-based, never above the number of masks), which was not checked further.
- Mask values are not checked to be binary and masks are not checked for overlap at open: both would mean
  reading the volume. Which object wins an overlap is fixed (the lowest id); there is no param for another rule.
- Zarr v2 only (no `zarr.json`, shards or consolidated metadata), no filters, no `lz4`/`bz2`/`lzma` compressors
  outside blosc, no `t` axis, no pyramid, no globs.

## Example

`examples/zenodo-10875063-fisbe-fly-neurons-mcfo.yaml` binds three of FISBe's 101 samples, raw and label each,
chosen to cover both zips and the layouts met in them (all blosc-zstd with bitshuffle, `.` keys, every member
deflated, every chunk written):

| sample | raw `czyx` uint16, chunks | `gt_instances` uint8, chunks |
| --- | --- | --- |
| `completely/test/R54A09-20181019_64_H1` (the record's sample) | 3×430×683×686, (1, 54, 171, 172) | 1 neuron, (1, 54, 171, 172) |
| `completely/test/JRC_SS04989-20160318_24_A2` | 3×390×680×680, (3, 64, 64, 64) | 3 neurons, (3, 64, 64, 64) |
| `partly/test/R54A09-20181019_64_H4` | 3×403×683×686, (3, 64, 64, 64) | 3 neurons, (1, 51, 171, 172) |

It is three samples and not 101 because of what the host allows (above): opening an array is a request and
every raw chunk another. The other samples are bound the same way, a raw entry and a label entry each.

What was checked on the data:

- `harness smoke` on the binding: ok, no warning; the three labels open as `zyx` with their raw's shape. 26
  seconds, 18 requests answered, 22.6 MB, 17.4 MB of it the two zips' directories.
- `harness crop --n 8` on the binding: 8 crops in 7 minutes, no error or warning; 182 requests answered (and 452
  answers of 429 asked again), 111.7 MB. Four crops were placed on an annotation and four where they were drawn,
  over all three samples; 30 draws were passed over because their box held no label and one for its content.
  Testing a box for a label costs no request once its array's block is there, which is what the 30 took. Read
  one chunk member a request, labels included, as this snippet first did, the same command with the same seed
  in the same hour had 80 requests answered after 17 minutes and no crop written; the mia-data crop job on
  that version wrote its 8 crops and then ran into its time limit.
- **Two of those crops against an independent decode**: the box of crop 0 (`R54A09-20181019_64_H1`, plane 279,
  channel 1) and of crop 2 (`JRC_SS04989-20160318_24_A2`, plane 307, channel 0). Their raw and mask chunk
  members, each staged whole by `io.fetch` and decoded with numcodecs, give the raw patch and the ids this
  snippet read, the ids cut out of range reads. The raw's mean is 656 inside the label and 13 outside it in
  the first, 873 and 37 in the second. A crop is one channel, and a neuron shows in the channels of its MCFO
  colour only, so a label can also lie over a dark patch of the channel that was drawn.
- **The headers of all 60 arrays of `fisbe_v1.0_completely.zip`** (30 samples): raw is always 3 channels,
  `<u2`; `gt_instances` is `|u1` with 1 to 12 masks and its raw's z, y, x in every sample; chunks are
  `(N, 64, 64, 64)` in 26 samples and one mask or channel per chunk (e.g. `(1, 54, 171, 172)`) in four. The
  142 arrays of `fisbe_v1.0_partly.zip` (71 samples) are listed in the same layout; one was opened.
- **Against an independent decode.** In `completely/test/VT027175-20171031_62_H3` (3 neurons), planes 150 to
  161: a chunk of each raw channel and of each mask, staged and decoded with numcodecs, is identical to what
  the snippet read there.
- **The ids are the file's own.** In that slab mask 0 holds the values {0, 1}, mask 1 {0, 2} and mask 2 {0, 3}:
  FISBe writes each neuron's number into its mask, and it is the mask's index + 1. The ids read with
  `instance_masks` equal the masks read as stored, taken lowest index first, over the whole slab
  (12×687×684 voxels; 370, 644 and 3,216 voxels of ids 1, 2 and 3). No voxel of that slab lies in two masks,
  so the overlap rule was exercised on written arrays only (below).
- **The label lies on the raw.** In the same slab, in the 172×171 block with the most labelled voxels (3,175
  of id 3), the raw's channel 1 has a mean of 248 inside the neuron and 25.5 outside every mask. The mean of
  the raw's brightest channel under the label is 257 as read, 89 with the label mirrored in y, 10 mirrored in
  x, 77 and 89 moved 15 pixels in y and x, and 135 moved 5 planes.

Other layouts and the errors were checked against arrays written by zarr-python, zipped, over the harness's
range server: deflated and stored members, `/` keys, `F` order, big-endian, signed, float and bool dtypes,
zlib, gzip, zstd, blosc-lz4 and uncompressed chunks, unwritten chunks with a non-zero `fill_value`, regions
with steps, reversed slices, negative and out-of-range indexes; masks that overlap (ids against the rule
written another way), a mask axis that is last (`axes: zyxc`), masks with values other than 1, bool masks, 300
masks (`uint16`), no mask; that open reads `.zarray` alone and a read only the chunks under its region, once;
the cache's limit; and every refusal above. For the reading by range, arrays written by zarr-python 3 (which
leaves empty chunks unwritten) and zipped with each array's members together in a shuffled order, deflated and
stored: regions drawn at random equal the arrays; a local header whose extra field is longer than the 256 bytes
allowed for; a damaged short member is refused by its CRC-32; a label array of 86 members that lies across a
block boundary is one request, and reading it again none; the nine long chunks of a raw plane are nine
requests, at most four in flight. Those tests are not part of the snippet directory.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
