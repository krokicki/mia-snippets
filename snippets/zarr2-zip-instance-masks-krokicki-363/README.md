# zarr2-zip-instance-masks-krokicki-363

Reads one **plain Zarr v2 array whose store is a directory inside a zip**: `.zarray` and every chunk are zip
members, and nothing in the store names the axes (no NGFF `multiscales`, no `.zattrs` above the array). An
axis that counts objects, one mask each, is folded into an instance-id array. Written for issue 363, the FISBe
benchmark (`fisbe_v1.0_completely.zip`, `fisbe_v1.0_partly.zip` on Zenodo: one `<sample>.zarr` per image with
`volumes/raw` and `volumes/gt_instances`), which `ome-zarr2-zip-i303` refuses for its missing multiscales and
`zarr2-zip-jpegxr-cz-markers` for its chunks.

- **URL.** Exactly one: the array's `.zarray` member, `<zip url>::<array dir>/.zarray`
  (`…/fisbe_v1.0_completely.zip::completely/test/R54A09-20181019_64_H1.zarr/volumes/raw/.zarray`), or the array
  directory itself. Both open the same array. **Prefer the `.zarray` form in a binding**: it is a member of the
  zip, the directory is not, and `harness fetch` fetches every binding URL. No globs: one binding entry per
  array, as many entries as there are stores. A url that names no array (a group, a store, a typo) raises an
  error that lists the arrays of the zip below it.
- **`axes` (param).** One letter per stored dimension, in storage order, from `c`, `z`, `y`, `x` and `i`
  (below); `y` and `x` must be among them. The store does not say, so the binding does, from what the dataset's
  description says: FISBe's datasheet gives `raw` as channels, z, y, x, and its `view_data.py` shows `raw[0..2]`
  as red, green and blue and each `gt_instances[k]` as one label layer. **How to choose it without any other
  tool:** open the array without `axes` (or with ones that do not fit). The error gives its shape, chunks,
  dtype and the keys of its `.zattrs`, e.g. `shape [7, 385, 685, 686], chunks [7, 64, 64, 64], dtype uint8,
  .zattrs keys ['dim_neurons']`, and the letters allowed. A first dimension of 3 on a uint16 array beside one
  whose first dimension differs from store to store is the channel axis and the object axis; the snippet does
  not guess that.
- **`i`, the object axis.** An axis along which each index is the mask of one object (any nonzero value is
  inside it). It is not an axis of the array this snippet presents: `izyx` opens as `zyx`, holding per voxel the
  **1-based index of the first mask that is nonzero there**, and 0 where none is. `i` may stand anywhere in
  `axes`, at most once, and not together with `c`. The dtype is the smallest unsigned one that holds the number
  of masks (`uint8` up to 255). An axis of length 0 (no object) opens as an array of zeros.
- **Where masks overlap, the lowest index wins.** An id volume holds one object per voxel, so the other
  objects lose those voxels: a thin neuron crossed by a lower-numbered one is cut in two there. In the six
  busiest 64³ boxes of `R14A02-20180905_65_A6` (7 neurons), 94 of 104,368 labelled voxels were in two masks,
  all in one box where neurons 2 and 3 meet. Nothing is reported per read; a binding that needs every neuron
  whole needs one binary label per mask, which this snippet does not offer (see the limits).
- **Voxel size.** `None`: neither `.zarray` nor any `.zattrs` of these stores holds one. The snippet does not
  take the record's 440 nm for the file's.
- **`.zarray`.** `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array reports the
  native one), `order` `C` or `F`, no `filters`, `compressor` `null`, `blosc` (any inner codec and shuffle;
  FISBe's is zstd with bitshuffle), `zlib`, `gzip` or `zstd`, `dimension_separator` `.` (the default) or `/`.
  Anything else raises at open, naming what was found.
- **Access.** `plane` when one chunk spans the whole yx plane, else `chunk` (every FISBe array). `open_array`
  reads the zip's directory (`io.list`, cached by the harness) and `.zarray`: one zip member per array, no
  chunk. `read` gets the chunk members its region intersects, each whole. A label region is folded mask by
  mask, so it holds one mask's region in memory at a time. Up to 128 MiB of decoded chunks are kept per array,
  and always the last one.
- **How the chunk members are read.** A region's members are read together, in the fewest requests the zip's
  layout allows, because a host that limits requests (Zenodo) counts each one:
  - members that lie within 256 KiB of each other in the zip, and any member shorter than 64 KiB, are read
    **from the zip itself by range** (`io.open(<zip url>)`, one read per run of such members). The harness
    caches what a range read brings in 1 MiB blocks for the job, so the members beside them cost nothing
    later. A whole FISBe `gt_instances` array is 64 to 405 KB of the zip, its chunks a few hundred bytes
    each: **one or two requests bring all of it**, whatever is read of it afterwards;
  - a larger member with no needed neighbour (a FISBe raw chunk, 0.3 to 0.6 MB) is one request as before:
    `io.fetch` of the member when it is deflated, a range read when it is stored.

  For the range reads the snippet parses the zip's directory itself on the first read (offsets, sizes and
  CRCs, which `io.list` does not give; zip64 included), finds each member behind its local header, inflates
  it and **checks its length and CRC-32** against the directory, raising `BadZipFile` when they differ. The
  directory comes through `io.open` too: from the job's block cache when `io.list` read it in this job,
  otherwise once per job (7.3 MB for the `completely` zip).
- **Missing chunks.** A chunk the zip has no member for was never written and reads as `fill_value` (`null`
  reads as 0), as in Zarr. Whether a member exists is read from the zip's directory, so it costs no request.

## Known limits

- **One request per raw chunk.** Zenodo limits requests per address (133 a window when this was written,
  shared by every job there; the harness waits when the window is nearly used, and a job among others can wait
  minutes for a few requests). FISBe's zips hold an array's chunk members **in no order** (the order the
  directory was listed in when it was zipped), so the raw chunks of a region are scattered over the array's
  160 to 290 MB and each is a request of its own. Most stores are chunked 64³ with all channels in a chunk: a
  256×256 patch of one plane crosses 16 to 25 raw chunks (about 0.3 MB each in the zip). The stores chunked
  `[1, 54, 171, 172]` cost 4 to 9 raw chunks a patch (about 0.6 MB each). The snippet cannot lower that: it
  is the dataset's chunking and the zip's order. A binding that has to be cheap to crop lists stores of the
  second kind (the example does, see below). Label chunks do not add to it (above). Opening costs one request
  per array, so a binding of all 101 stores opens with 202 requests and two zip directories (7.3 MB for the
  `completely` zip's).
- **Range reads come in 1 MiB blocks**, the harness's unit: a label array costs 1 to 2 MiB of the job's bytes
  for its 64 to 405 KB, and two raw chunks that happen to be neighbours in the zip 1 to 2 MiB for their
  0.6 MB.
- **Overlaps are not kept**, and nothing counts them (above). Masks cannot be read one by one: there is no
  param that selects a mask.
- **ids are positions on the object axis**, not stored values. In the FISBe masks read, mask `k` holds only 0
  and `k + 1`, so the two agree there; a store whose masks hold other values still gets `index + 1`.
- **`dim_neurons` is not read.** `gt_instances/.zattrs` of the test stores lists the neurons FISBe counts as
  dim (`[3, 5, 7]` of 7 in `R14A02-20180905_65_A6`, `[]` in two others; the val stores have the file too, the
  train stores do not). The numbers are 1-based (9 appears in a store of 9 neurons), so they are this snippet's
  ids; the label has no second value for "dim".
- **A channel axis is read with its chunks**: a chunk `[3, 64, 64, 64]` holds all three channels, so one
  channel's patch decodes the others too.
- **A label has no channel, a crop has one.** The raw keeps `c` as an axis and the harness crops one channel of
  one plane. MCFO gives each neuron its own mix of the three channels, so a crop's label can mark a neuron
  that the crop's channel hardly shows (it is bright in another). The snippet does not merge channels: that is
  not reading.
- **Only the url's member is in the binding's `urls`.** The chunk members are read through `io` (counted,
  host-checked, the zip's validators recorded) but are not prefetched by `harness fetch`, so an offline
  re-stage from the cache cannot reach them.
- Zarr v2 only (no `zarr.json`, shards or consolidated metadata), no filters, no `lz4`/`bz2`/`lzma` compressors
  outside blosc, no `t` axis, 2 to 4 dimensions in practice (the letters `c z y x i` are all there are).
- FISBe's `partly` zip marks only some of the neurons of each image: an unmarked neuron reads 0 like the
  background. That is the dataset's, not something this snippet can tell.

## Example

`examples/zenodo-10875063-fisbe-fly-neurons-mcfo.yaml`: two of the seven stores of `completely/test/` in
`fisbe_v1.0_completely.zip` on `zenodo.org` (49,384 members), `R54A09-20181019_64_H1` (the record's sample
store, 1 neuron) and `VT027175-20171031_62_H3` (3 neurons): `volumes/raw` (`czyx`, 3 channels, uint16) as the
raw and `volumes/gt_instances` (`izyx`, uint8) as its instance label, on the same zyx grid in each store, 430
and 425 planes of about 685×685.

**Why two stores.** An earlier head of this example bound all seven stores of `completely/test/` and read
every chunk member, label chunks included, with a request of its own; its crop job ran out of time after 7
crops, waiting for Zenodo. The label chunks no longer cost requests (above), and the example now binds the
two stores of that directory whose raw is chunked `[1, 54, 171, 172]`, 4 to 9 requests a crop instead of the
16 to 25 of a store chunked 64³. By the chunk keys in the zip's directory, 4 of its 30 stores are chunked that
way (these two, `train/VT047848-20171020_66_I3` and `val/R22C03-20180918_66_J2`) and 26 are 64³. Those read
through the same code, and were read in the tests below, at about four times the requests.

What was checked on the data, beyond `harness smoke` of the binding:

- **The headers of 19 stores** of the `completely` zip (the 7 of `test` and the first 12 of `train`), opened
  through this snippet: every raw is uint16 `[3, z, y, x]` with z 345 to 431, y 680 to 687, x 680 to 686; every
  `gt_instances` is uint8 with the raw's zyx shape and zyx chunking and 1 to 9 neurons; 17 stores are chunked
  `[3, 64, 64, 64]` (the label `[neurons, 64, 64, 64]`) and two `[1, 54, 171, 172]` or `[1, 54, 172, 171]`
  (`R54A09-20181019_64_H1`, `VT027175-20171031_62_H3`); `.` keys, `fill_value` 0, order C, every member
  deflated; a raw is 161 to 294 MB in the zip, a label 64 to 405 KB. The other 82 stores were not opened:
  Zenodo's request limit was used up by other jobs at this address while this was written.
- **The reads are the stored voxels.** In the six `gt_instances` chunks with the most bytes of
  `R14A02-20180905_65_A6` (7 neurons, chunks `[7, 64, 64, 64]`) and the three of `VT027175-20171031_62_H3`
  (3 neurons, one mask per chunk), the label box read through this snippet equals a fold written separately
  (first nonzero mask + 1) of the same members decoded with numcodecs, a plane of it read as the harness asks
  equals that fold's plane, and the raw box equals the numcodecs decode of its chunk. Mask `k` held only 0 and
  `k + 1` in all nine.
- **The label lies on the neurons of the raw.** In each of those nine boxes, at least one raw channel is 3.6
  to 14 times brighter inside the label than outside it (means, e.g. 690 against 50 in channel 1 of the box of
  neuron 6 of `R14A02-20180905_65_A6`, 262 against 22 in channel 0 of the box of its neurons 1 and 5), and
  which channel that is changes with the neuron, as MCFO colours neurons differently.
- **Overlaps are rare there**: 94 voxels in two masks among 104,368 labelled ones in the six boxes of
  `R14A02-20180905_65_A6`, none among 24,499 in the three of `VT027175-20171031_62_H3`.
- **`harness smoke`** of the binding: ok, no warning, 12.6 MB (7.3 MB of it the zip's directory), about 13 requests
  served.
- **`harness crop --n 8`** of the binding made 8 crops without an error or a warning: 48.7 MB and about 55
  requests served in all (the directory, 4 `.zarray`, 9 raw patches, one of them refused for its content),
  in 31 minutes. 21 draws were skipped for holding no annotation, at no request: their label boxes came from
  blocks already read. Nearly all the time was waiting: Zenodo served this address about 2 requests a minute
  while other jobs used it, and answered 690 others with 429. `harness verify` found nothing but the missing
  licence, which the issue's record block does not carry. Four crops were placed on annotations; in the six
  crops that hold a label, the raw is 1.8 to 29 times brighter inside it than outside (means of the crop's
  stretched values, e.g. 60,701 against 4,538 for neuron 2 of `VT027175-20171031_62_H3` at z 101, channel 0).
- **The same test with a 64³ store bound too** (`R14A02-20180905_65_A6`, 7 neurons, beside the two above)
  made 8 crops without an error or a warning in 27 minutes: 87.7 MB, 100 requests served (534 refused), three
  of the crops in that store, at about 20 requests each. Its two crops placed on annotations hold neurons 4
  and 7 (z 255, channel 0: 44,427 inside the label against 15,649 outside) and 1, 5 and 6 (z 249, channel 1:
  41,423 against 11,392). With the first reader, a crop there (z 316, channel 2) marked neurons 2 and 3
  where that channel shows only background: they are bright in channel 1 (the boxes above), which is the
  limit on channels named above.

**The member reader** was checked over a local range server (the harness's own `IO`) against Zarr v2 stores
written by hand, zipped with each array's chunk members together and in shuffled order, as FISBe's are: a
raw of noise (chunks of 0.4 MB, `[3, 16, 64, 64]`) and five overlapping masks (`[5, 16, 64, 64]`, and one
mask per chunk), deflated and stored members, with and without zip64 local headers. Every read (25 random
label regions, the whole label, 6 raw regions, the whole raw) equals the numpy array, the label compared to a
fold written separately; after the two arrays are opened, all the label reads together cost one request
(deflated) or none (stored: the block came with `.zarray`); a member with a flipped byte raises `BadZipFile`;
a cache too small to hold a region's chunks still reads it. `/` keys, `F` order, big-endian, zlib,
uncompressed, unwritten chunks with a nonzero `fill_value`, strided and reversed regions and the two errors
that list choices were checked the same way.

With the first reader (one `io.fetch` per member), float, gzip and zstd chunks, the object axis last, 300
masks as uint16 ids and no mask at all were also checked, against arrays written by zarr-python 3.4.1; the
decoders and the fold have not changed since, and those were not run again.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
