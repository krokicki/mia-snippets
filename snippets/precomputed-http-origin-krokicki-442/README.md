# precomputed-http-origin-krokicki-442

Reads one scale of a [Neuroglancer precomputed](https://github.com/google/neuroglancer/tree/master/src/datasource/precomputed)
volume, an `image` or a `segmentation` layer, stored as plain objects under an HTTP(S) URL (public `s3://`
included). It never lists the store: everything is found from the layer's `info`.

It is `precomputed-http-brotli-krokicki-71` with two params added, and supersedes it: **`origin`**, the place
of the layer on the grid of another layer, stated by the binding, and **`flip_z`**, the layer's z reversed
before it is placed. 71 places a layer on a `grid` layer by the two `voxel_offset`s and nothing else. That is
wrong for a layer whose `voxel_offset` is not its registration to the layer it pairs with: the segmentation of
BossDB `nguyen_thomas2022/cb2` says z −1280 with 1248 sections, its image z 0 with 1200, so by `voxel_offset`
the label lies wholly below the image and reads 0 on every image plane, while its array index k is in fact
image section k − 64. Without the two params every layer reads as 71 reads it: `scale`, `grid`, the shard
reader, the decoders and the content-coding test are 71's code, unchanged.

- **URL.** Exactly one: the layer root (`…/cb2/em`, trailing slash or not) or its `info` object
  (`…/cb2/em/info`); a `precomputed://` prefix is dropped. Both open the same layer. **Prefer the `info`
  form in a binding:** `harness fetch` and the prefetch of `harness stage` fetch every binding URL whole, and
  the root is not an object (404), while `info` is one with validators.
- **Metadata.** `info` must be `type` `image` or `segmentation` with a `data_type` of `uint8`, `int8`,
  `uint16`, `int16`, `uint32`, `int32`, `uint64` or `float32`. Of the chosen scale it reads `key`, `size`,
  `voxel_offset`, `resolution`, the first of `chunk_sizes`, `encoding`, `compressed_segmentation_block_size`
  and `sharding`. Anything it cannot read raises at open, naming what was found. An `info` stored gzip- or
  brotli-coded is decoded.
- **Axes and shape.** `info` gives sizes, offsets and resolution as x, y, z; the array is `zyx` with shape
  `(size z, size y, size x)`. A layer with `num_channels` above 1 is `czyx`.
- **Voxel size.** The scale's `resolution`, which the format defines in nanometres: `{z, y, x}`.
- **Encodings.** `raw` (little-endian), `jpeg` (uint8, 1 or 3 channels, through `imagecodecs`) and
  `compressed_segmentation` (uint32 and uint64, any block size, decoded with numpy).
- **Where chunks are.** A scale with `sharding` (`neuroglancer_uint64_sharded_v1`, hash `identity`,
  minishard index and data each `raw` or `gzip`) is read by range from its shard files
  `<root>/<key>/<shard, hex>.shard`: the chunk's compressed Morton code gives the shard and the minishard, the
  shard index gives the minishard index, and that gives the chunk's offset and length. A scale without
  `sharding` has one object per chunk, `<root>/<key>/<x0>-<x1>_<y0>-<y1>_<z0>-<z1>` (voxel_offset included,
  the last chunk of an axis clipped to the size), read whole. The chunk names always carry the `voxel_offset`
  the `info` states, whatever `origin` says: `origin` moves where the voxels are presented, not where they
  are stored.
- **Content coding of chunk objects.** The bytes of an unsharded chunk decide, since nothing else says:
  1. bytes that are a chunk of the scale's encoding as they stand are used as they are: `raw` of exactly
     the chunk's size in bytes; `jpeg` starting `FF D8`; `compressed_segmentation` laid out as one (a whole
     number of 32-bit words, channel offsets inside the data, and every block header's bit count one of 0, 1,
     2, 4, 8, 16, 32);
  2. otherwise bytes starting with the gzip magic `1F 8B` are inflated;
  3. otherwise they are decoded as brotli, which has no magic. Bytes that are none of the three raise, naming
     the chunk, its stored length and its first bytes.

  Chunks of one layer may differ in coding. Shard contents are coded as `sharding` says and not looked at
  this way.
- **Access.** Always `chunk`. `open_array` reads `info` only (and the grid layer's, with `grid`). `read`
  fetches and decodes the chunks its region intersects and nothing else; a brotli or gzip body is one stream,
  so a chunk is decoded whole. Shard indexes, minishard indexes and up to 128 MiB of decoded chunks are kept
  per array, unsigned chunks in the narrowest unsigned type that holds their values; what `read` returns
  always has the layer's `data_type`.
- **Missing chunks read as 0**, as in Neuroglancer: a chunk the minishard index does not list, an empty
  minishard, a shard file or (unsharded) a chunk object the server answers **404** for. Only 404 means that;
  any other status raises.

## Params

None needs a look at the file with another tool: leave them out, and if the result is not what the record
says, the errors below list what the layers offer.

- `scale` (optional): which entry of `info`'s `scales` to open, by index: `0` (the default) is the first,
  which is normally the finest. Choose it by the record's voxel size: a value that names no scale raises an
  error that lists every scale as `index: key, resolution in nm, size (x, y, z), encoding`, so `scale: -1`
  shows the choices. Give the reason in the binding.
- `grid` (optional): URL of another precomputed layer, in either URL form; normally the raw a label pairs
  with. The opened array then has the shape of **the grid layer's scale of the same resolution** (found by
  resolution, since the two layers' keys and scale order can differ). Its voxel 0 sits at index
  `voxel_offset − grid voxel_offset` unless `origin` says otherwise; inside its own extent it returns its
  stored voxels, everywhere else 0, and a part that sticks out of the grid is not reachable. A read wholly
  outside the layer's extent costs no request. Set it when smoke reports `label … does not match raw …` for
  two layers of one coordinate space; a grid layer with no scale of this resolution raises an error listing
  its scales. Give the reason in the binding.
- `origin` (optional, needs `grid`): `[z, y, x]`, three whole numbers: **the index on the grid of this
  layer's voxel 0** (its array index 0, 0, 0). It replaces the placement by `voxel_offset`; the layer's array
  index k along an axis is then grid index `origin + k`. An entry is negative where the layer starts before
  the grid (`[-64, 0, 0]`: the layer's plane 64 is the grid's plane 0, and its planes 0..63 are not
  reachable), and may be `null` for an axis that stays where `voxel_offset` puts it. It counts voxels of the
  opened scale, so another `scale` needs another `origin`.

  How it is chosen: set `grid` first. If the label is then empty on every plane, or shifted against the raw
  in crops, the `voxel_offset` is not the registration. The error of an `origin` that is not three whole
  numbers (`origin: '?'`) states both layers' size and `voxel_offset` (z, y, x) and where the `voxel_offset`s
  put the layer on the grid, e.g. `z -1280..-33 of 0..1199`: a range outside the grid means the label reads
  0 everywhere. The value itself comes from the deposit's documentation where there is one, and otherwise
  from the data: the first and last planes that hold data in each layer (a start that differs by a constant
  is the candidate), then a look at crops, since a segmentation's id boundaries lie on the membranes of the
  right section and of no other. An `origin` that leaves the layer wholly outside the grid raises with the
  same statement instead of presenting an empty label. Give the evidence as the reason in the binding.
- `flip_z` (optional, default false): `true` presents the layer with **its z reversed**, plane k being the
  stored plane `size z − 1 − k`, before it is placed by `voxel_offset` or by `origin`; y and x are untouched.
  With `origin: [o, …]` the stored plane k is then at grid z `o + size z − 1 − k`: for "stored plane k is
  grid plane c − k" give `flip_z: true` and `origin: [c − (size z − 1), …]`. It works without `grid` as
  well. For a layer whose sections are stored in the opposite order to the layer it pairs with: the extents
  of the data in z fit a reversed mapping as well as a shift, and only crops tell them apart (boundaries on
  membranes under one, on nothing under the other). A value that is not `true` or `false` raises, saying how
  many planes the scale has. Give the reason in the binding.

There is no param for the content coding: it is read from each chunk's bytes.

## Known limits

- **`origin` and `flip_z` are the binding's statement, not the file's.** The snippet checks only that the
  placed layer meets the grid. A wrong `origin` gives a label that is shifted against its raw and passes
  smoke; the binding's reason must say how it was measured, and the crops show whether it holds.
- **Whole voxels, one axis reversed.** A registration that needs a fraction of a voxel, a scale, a rotation,
  a reversed y or x or a shift that changes through the volume is not expressed.
- **Outside a placed layer, "not segmented" reads as background.** With `grid`, the label is 0 on the part of
  the raw grid that it does not cover, and nothing in the array tells that from unlabelled tissue. The same
  holds inside the layer where the store holds no chunk.
- **Only `info` (or the root URL) is in the binding's `urls`.** `crop.json` validators and `harness stage`'s
  `derived_from` cover the `info` object, while the shard files, chunk objects and the `grid` layer are read
  through `io` (counted, host-checked, validators in `io.validators`) but are not prefetched, so an offline
  re-stage from the cache cannot reach them.
- **Cost.** An unsharded chunk costs one HEAD and its stored bytes, whole, whatever part of it the region
  needs; `io` reads ranges in 1 MiB blocks, so each of a sharded chunk's three reads is at least one block. On
  the example an image chunk (512×512×25 `raw`, gzip) is 4.9 to 6.3 MB stored, of 6.55 MB plain, and a label
  chunk (256×256×16 uint64, gzip) about 0.1 MB; a 256×256 patch lies on 1 to 4 of each, and `harness crop
  --n 4` fetched 50 MB.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`) makes
  an unwritten shard or chunk an error, not 0.
- A `raw` chunk object whose coded length happens to equal the chunk's plain length is read as plain. Only a
  chunk that hardly compresses can be that long; the example's image chunks come within 4 % of it.
- Other content codings (zstd, deflate without the gzip wrapper) are not decoded; such a chunk raises as in
  3. above.
- Not read, and refused at open by name: the shard hash `murmurhash3_x86_128` (used for meshes and skeletons;
  image layers written by cloud-volume and igneous use `identity`), the encodings `png`, `jpegxl`,
  `compresso`, `crackle`, `fpzip`, `kempressed` and `zfpc`, and meshes, skeletons and annotations.
- Only the first of a scale's `chunk_sizes` is used (every chunking listed holds the whole scale).
- One array is one scale; the pyramid is not combined.

## Example

`examples/bossdb-nguyen-thomas2022-cerebellar-cortex-tem.yaml`: the ssTEM volume of mouse cerebellar cortex
of Nguyen, Thomas et al. 2022 on `bossdb-open-data.s3.amazonaws.com`, `nguyen_thomas2022/cb2`: `em` (image,
uint8, 10 scales, `raw` chunks, voxel_offset 0; scale 2 is `16_16_40`, zyx 1200×57600×62400, chunks
512×512×25) and `seg` (segmentation, uint64, 9 scales, `raw`; scale 0 is `16_16_40`, zyx 1248×57600×62464,
chunks 256×256×16, voxel_offset z −1280). Every chunk object of both is stored gzip-coded; `info` is plain
JSON; a key that does not exist answers 404. The binding reads `em` scale 2 as the raw and `seg` scale 0 on
its grid with `origin: [-64, 0, 0]`.

**The registration was measured, since the deposit states none.** Through this snippet, on 256×256 patches:
the em's mean on the label's id boundaries minus its mean elsewhere, in standard deviations of the em plane
(membranes are dark, so the right plane is strongly negative).

| seg index k | y, x of the patch | em z = k − 64 | other em planes within ±12 (±3 where marked *) | em z = 1307 − k, ±12 |
|---|---|---|---|---|
| 150 | 20480, 40960 | −1.60 | * | |
| 400 | 28672, 31232 | −1.37 | −0.43 … 0.00 | −0.08 … +0.09 |
| 700 | 28672, 31232 | −1.23 | −1.05 … 0.00 | −0.55 … 0.00 |
| 800 | 12288, 30720 | −1.36 | * | |
| 1000 | 28672, 31232 | −1.24 | −0.88 … 0.00 | −0.24 … +0.03 |
| 1200 | 40960, 20480 | −1.28 | * | |

In every row the best plane is exactly k − 64. In the rows marked *, and in row 400, the label was also
shifted by −6..+6 pixels in y and x on em z k − 67..k − 61: of the 1183 placements the best is the shift 0, 0
on k − 64 in the three marked rows, and in row 400 the shift 1, 0 on k − 64 (−1.38 against −1.37 for 0, 0;
a boundary pixel is marked on the near side of each id change, so a one-pixel shift down or right scores
within 0.12 of none). The reversed mapping the issue raised (seg index k at em z 1307 − k) shows no plane that
stands out. So `flip_z` is not set in the binding.

Tested on that data with `harness smoke` (ok, both shapes `[1200, 57600, 62400]`), `harness describe
--binding … --planes 100` and `harness crop --n 4` with `harness preview` (4 crops; where the label has ids
the outlines lie on the membranes and around the cell bodies of the em). Through the snippet:

- `seg` unplaced, index 396..403 at y 28700..28900, x 31300..31500: uint64, 192 ids, equal to what 71 reads;
  with `grid` and `origin: [-64, 0, 0]` the same voxels are at z 332..339; 71 with `grid` reads 0 there.
- `flip_z: true` without grid: planes 844..851 are the stored planes 403..396; with `grid` and `origin:
  [60, 0, 0]` they are at z 904..911 (stored plane k at 1307 − k).
- `em` scale 2, z 336, the same box: uint8 1..254, mean 132.0, equal to what 71 reads.
- The errors: `origin` without `grid`; `origin: '?'` and `[-1280, 0, 0]` (the statement of both layers and
  `z -1280..-33 of 0..1199`); `scale: -1` (the 9 scales); `grid` with `scale: 8` (the em has no 4096 nm
  scale; its 10 are listed); `flip_z: yes`.

What the label does not cover reads 0. Planes: `describe` (the central 1024×1024 of every 12th plane, 208 MB)
finds ids on em z 78 to 1158 (91 planes, 75 to 99 % labelled, 738 to 2409 ids, a median of 1 component per
id) and none on z 6 to 66 or on 1170, 1182 and 1194. The issue expected z 1170 to hold labels; it does not,
under any placement: read unplaced at three places, `seg` has ids on its index 134 to 1233 and none on 120 to
133 or 1234 to 1247, which is em z 70 to 1169, and the em has pixels on z 70 to 1172 and none on 56 to 69 or
1173 to 1183. The two start on the same plane and the em's last three sections have no label. In y and x the segmentation covers
part of the tissue only: two of the four test crops (y 55560 and 55638) lie on tissue whose label chunks do
not exist (404) and are empty, and one crosses a straight edge of the segmented region. Some em sections are
blank under a filled label plane: z 81, 88 and 91 of z 75..99 in the patch of row 150 are constant 0, where
the label has 66 to 86 ids.

Variants the real layers do not hold were checked over a local range server against numpy and against 71,
loaded through the harness loader: `raw` uint64 and uint8 layers stored plain, gzip and brotli, with a
`voxel_offset`, clipped edge chunks and a missing chunk, read by 71 and by this snippet with no params, with
`grid` and with `scale` (equal arrays for whole reads, single planes, boxes, negative steps and empty
slices); `origin` inside, across each edge of and in the corner of the grid, with and without `flip_z`; a
`null` entry; `flip_z` alone, with `grid`, and on a three-channel `czyx` layer; a read outside the placed
layer making no request and one inside it fetching exactly its chunk; every error above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
