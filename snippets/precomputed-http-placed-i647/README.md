# precomputed-http-placed-i647

Reads one scale of an unsharded Neuroglancer precomputed image or segmentation layer stored as plain objects
under an HTTP(S) URL (public `s3://` included): `info` and one object per chunk. It never lists the store.
Chunk names are computed from `info`, so it works on a bucket that has no directory index, where the layer URL
itself answers 404.

It is `precomputed-http-i331`'s reader with one more param. With `params.grid` a label layer is presented on
its image layer's voxel grid, so the two pair shape-for-shape; `precomputed-http-i331` places it there by the
difference of the two `voxel_offset`s only. That is wrong for two layers whose `voxel_offset`s are not in one
frame. BossDB's `nguyen_thomas2022/cb2` is such a pair: `seg` says `voxel_offset` z -1280 with 1248 sections
and `em` is z 0 to 1200, so by the offsets the label lies wholly before its raw and reads 0 everywhere. Here
`params.grid_index` gives the placement itself: the index (z, y, x) on the grid at which the label's voxel 0
sits.

- **URL.** Exactly one, either the layer directory (`…/cb2/em`, trailing slash or not) or its `info` object
  (`…/cb2/em/info`). Both open the same layer. **Prefer the `info` form in a binding:** `harness fetch` and
  the prefetch of `harness stage` fetch every binding URL whole, and the directory URL is not an object
  (404), while `info` is one with validators. No `precomputed://` prefix.
- **`info`.** `type` `image` or `segmentation`; `data_type` one of `uint8`, `int8`, `uint16`, `int16`,
  `uint32`, `int32`, `uint64`, `float32`; `num_channels`; and of the chosen scale `key`, `size`,
  `voxel_offset` (default `[0, 0, 0]`, negative values included), `resolution`, the first of `chunk_sizes`,
  `encoding`, and `compressed_segmentation_block_size` for that encoding. The key is taken as `info` gives
  it, never composed. Anything else raises at open, naming what was found.
- **Encodings.** `raw` (little-endian, x fastest, then y, z, channel) and `compressed_segmentation` (uint32
  or uint64, any block size). Other encodings (`jpeg`, `png`, `compresso`, `jxl`, …) and sharded scales raise
  at open, with the layer's scales listed.
- **Content coding.** Chunk objects are commonly stored content-coded and served with a `Content-Encoding`
  header whatever the request accepts: gzip as CloudVolume writes by default (cb2), brotli elsewhere in
  BossDB's bucket. `io` hands on the stored bytes without the header, so the snippet decodes them: of the
  body's gzip decoding (told by its magic number), its brotli decoding and the body itself, it takes the first
  that is what the chunk must be (a raw chunk's exact length; a compressed_segmentation stream of 32-bit words
  whose first is the channel count; for `info`, a JSON object). A body that is none of them raises.
- **Access.** Always `chunk`. `open_array` reads `info` only (and the grid layer's, with `grid`). `read`
  fetches the chunk objects its region intersects, each whole, through `io.open` (`io.fetch` when the server
  gives no Content-Length or ignores Range). A `raw` chunk has to be decoded whole, because its content
  coding cannot be entered in the middle; a `compressed_segmentation` chunk is not decoded whole: only the
  block headers, values and table entries of the voxels asked for are looked up. Up to 128 MiB of chunks
  are kept per array, so neighbouring planes of the same chunks are not fetched again.
- **Chunk names.** `<key>/<x0>-<x1>_<y0>-<y1>_<z0>-<z1>` in the layer's own voxel coordinates: chunk `k` of
  an axis starts at `voxel_offset + k × chunk size` and ends at the next chunk or at `voxel_offset + size`,
  whichever is first. A negative coordinate keeps its sign (`…_-1008--992`). `grid_index` changes where the
  array is presented, never which objects are asked for.
- **Missing chunks.** A chunk object the server answers **404** for is a chunk that was never written and
  reads as 0, as in Neuroglancer. Only 404 means that; any other status raises. It is asked for once per
  array.
- **Axes.** `zyx` for one channel, `czyx` for several: the reverse of the format's x, y, z, channel.
- **Voxel size.** The scale's `resolution`, which the format defines in nanometres per voxel along x, y, z.
  `None` when it is not three positive numbers.

## Params

- `scale` (optional): which scale of the layer, as its position in `info`'s `scales` (an integer; `0`, the
  default, is the first, which is full resolution) or as its `key` (a string, exactly as `info` gives it).
  **How to choose it:** leave it out for full resolution. To see what a layer offers, bind any value that
  cannot be a scale (`scale: "?"`): `harness smoke` then fails with an error that lists every scale's
  position, key, resolution, size, voxel_offset and encoding. A label and the raw it pairs with must be read
  at the same resolution, so where the label's finest scale is coarser than the raw's (cb2: seg starts at
  16 × 16 × 40 nm, em at 4 × 4 × 40), name that scale on both. Give the reason in the binding.
- `grid` (optional): URL of another precomputed layer, in either URL form; normally the raw a label pairs
  with. The opened array then has the **shape of that layer's scale of the same resolution** (found by
  `resolution`, not by key or position; when the grid layer has none, the error lists its scales). Its voxel
  0 sits at index `voxel_offset − grid voxel_offset` per axis, unless `grid_index` says otherwise; inside its
  own extent it returns its stored voxels, everywhere else 0, and a part that sticks out of the grid is not
  reachable. A read wholly outside the array's extent costs no request. **How to choose it:** set it on every
  label, to the URL of its raw: a label that is smaller or larger than its raw or starts elsewhere needs it
  to pair at all (`harness smoke` reports `label … does not match raw …` without it), and a label of the
  raw's size has its offset checked instead of assumed. Give the reason in the binding.
- `grid_index` (optional, needs `grid`): three integers `[z, y, x]`, the index on the grid at which this
  array's voxel 0 sits. It replaces `voxel_offset − grid voxel_offset` on all three axes; an axis is negative
  where the array starts before the grid (cb2: `[-64, 0, 0]`, seg section index i lies on em section i − 64).
  **How to choose it:** leave it out unless the two layers' `voxel_offset`s are not in one frame. The sign of
  that is an error at open: when the offsets leave no voxel of the array on the grid, `harness smoke` fails
  with `The voxel_offsets of the two layers place the array wholly outside the grid`, followed by both layers'
  key, size and voxel_offset (z, y, x), the index the offsets alone give, and the range of each axis for which
  some of the array lies on the grid. (A label that the offsets put on its raw at the wrong place raises
  nothing; only an overlay shows that.) The value is not in `info`. Take it from a document of the deposit
  that states the mapping, or measure it: read the raw with this snippet, read the label without `grid` (it
  then has its own index, voxel 0 at 0), and find for a few raw sections the label section whose id
  boundaries lie on the raw's membranes; for each axis, the index is the raw's minus the label's. Check the
  neighbours of the value too (one section more and less), far apart in the volume, and say in the binding
  what was measured. A `grid_index` that is not three integers, that is given without `grid`, or that leaves
  no voxel of the array on the grid raises with the same list. Give the reason in the binding.

## Known limits

- **`grid_index` is a whole-voxel translation.** One index for the whole array, in voxels of the scale read;
  no scaling, no per-section shift, no flip. It also holds for one scale only: at another `scale` of the same
  layers the index along a downsampled axis is the value divided by the factor (cb2's scales are downsampled
  in x and y only, so z -64 holds at each of them).
- **A placement is a claim the snippet cannot check.** It refuses only a placement that leaves nothing on
  the grid. One that is off by a section reads labels that look plausible plane by plane, so the binding
  must say how the value was found.
- **A volume written with `size` as its stop coordinate.** As in `precomputed-http-i331`: where a chunk's
  name by the format is 404 and the coordinate `size` falls inside the chunk on an axis whose `voxel_offset`
  is above 0, the name clipped at `size` is asked for too (BossDB's kharris15 `spine/em`).
- **"Not written" and "not annotated" read as 0.** A missing chunk, the part of a grid outside a placed
  label, and background are all 0; choosing among crops is the harness's content and label filters' work.
- **Only `info` (or the directory URL) is in the binding's `urls`.** The harness knows sources from `urls`:
  `crop.json` validators and `harness stage`'s `derived_from` cover the `info` object, while the chunk
  objects and the `grid` layer's `info` are read through `io` (counted, host-checked, validators in
  `io.validators`) but are not prefetched, so an offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`)
  makes an unwritten chunk an error, not 0.
- Each chunk object costs a HEAD and a GET, and a `raw` chunk is fetched and decoded whole even for one row
  (cb2 at 16 nm: an em chunk of 512×512×25 uint8 is 6.5 MB decoded, a seg chunk of 256×256×16 uint64 8 MB;
  gzip-coded, a 256×256 crop with its label fetched 5.3 MB and `harness describe --planes 5` 60 MB).
- Only the first entry of `chunk_sizes` is used. No sharded scales, no `jpeg`, `png`, `compresso`, `jxl`,
  `fpzip`, `kempressed`, `zfpc` or `crackle` encodings, no meshes, skeletons or annotation layers, no
  `segment_properties`.
- One array is one scale: no pyramid.

## Example

`examples/bossdb-nguyen-thomas2022-cerebellar-cortex-tem.yaml`: the ssTEM volume of mouse cerebellar cortex
of Nguyen, Thomas et al. on `bossdb-open-data.s3.amazonaws.com`, `em` (uint8) and `seg` (uint64 ids), both
`raw` encoding with gzip-coded chunk objects, both read at their scale `16_16_40`: em 1200×57600×62400 (z, y,
x), seg 1248×57600×62464 at `voxel_offset` z -1280, bound with `grid` = em and `grid_index: [-64, 0, 0]`.

**How -64 was found.** No document of the deposit states how the two layers' z relate (the seg `provenance`
only repeats the bounds z -1280 to -32), so it was measured, and the issue's earlier measurement repeated. In
two 256×256 windows 12,000 voxels apart (y 28672, x 31232 and y 20480, x 43264), every em section of z
100-124, 350-374, 600-624, 850-874 and 1100-1124 was compared with every seg section from 16 before to 96
after the em section's own index: 87 to 137 candidates per section, not only the neighbours of the expected
one. The score is how much darker the EM is on the seg's id boundaries than inside the segments, in standard
deviations of the window. 15 of the 125 em sections are blank in both windows (366, 604, 621-623, 851, 853,
854, 1100, 1112-1116, 1120), which leaves 220 comparisons:

- seg index = em z + 64 is the best candidate on 198 of the 220, and on 185 the next best scores under 0.8 of
  it. The median score is 1.25 at -64, 0.49 at -63 and at -65, and 0.00 at offset 0 (the placement the two
  sizes suggest; -0.30 to 0.53 on the 170 sections that have a label there).
- On the other 22 the best candidate is a neighbour (-62 to -66) that scores at most 0.05 more than -64, or
  the section fits no candidate (em 605, 610 and 619: every score under 0.9). All of them lie beside a blank
  em section or on those three, where the seg repeats itself: the seg section at -64 and the neighbour that
  ties with it are 97 to 99 % the same voxel for voxel. A repeated section cannot tell -64 from its
  neighbour, and it does not speak against it.

The seg is not labelled on its first sections (the issue's report: empty on seg sections 16 to 112 of the
central window, labelled from 144), so em z up to 48 at least has no label, and em z 1184 to 1199 lies past
the seg's last section.

Tested on that data with `harness smoke` (ok, raw and label both 1200×57600×62400), `harness describe
--binding … --planes 5` (label `fraction_nonzero` 0.84, 0.91, 0.91, 0.92, 0.85 and 1022 to 1529 ids on em z
120, 360, 600, 840, 1080, a median of 1 connected component per id on each; it was 0.0 and 0 ids with the
`voxel_offset` placement) and `harness crop --n 4` (4 crops from 10 draws: 1 rejected as empty, 5 as
unlabelled), then `harness verify` (its only finding is that the issue's record block has no licence) and
`harness preview`: the label outlines overlaid on the EM follow the cell membranes in the two crops placed on
annotation; the two placed at random lie where the seg is 0.

**What the seg layer holds.** Its ids are not continuous through the volume. Every 512 voxels along x and y
at 16 nm (x 41472, 41984, …, 44032; y 28672, 29696, 30208, …) and every 100 sections (em z 170, 270, 370)
every labelled voxel changes id across the plane: 613 of 613 rows at x 44032 against 4 of 594 at x 44288,
and the stored chunk objects decoded without this snippet say the same. By that spacing the deposit's
segmentation was computed in blocks of 512×512×100 voxels whose ids were not joined (no document was found
that says so): an object that crosses a block face has one id on each side, and a crop that holds a face
shows it as a straight outline. Within a block the ids
are instances (a median of 1 connected component per id). This is the data; the reader presents it as stored.

`raw` layers plain, gzip-coded and brotli-coded, negative voxel offsets and their chunk names, clipped edge
chunks, missing chunks, `grid` by voxel_offset, `grid_index` on each axis (before the grid, inside it,
sticking out, touching it by one voxel, wholly outside, not three integers, without `grid`) and the errors'
lists were checked against layers written to a local range server; `compressed_segmentation` decoding is
`precomputed-http-i331`'s code unchanged.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
