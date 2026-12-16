# precomputed-http-rgb-ids-i644

Reads one scale of an unsharded Neuroglancer precomputed image or segmentation layer stored as plain objects
under an HTTP(S) URL (public `s3://` included): `info` and one object per chunk. It never lists the store.
Chunk names are computed from `info`, so it works on a bucket that has no directory index, where the layer URL
itself answers 404. Besides the format it offers two things a binding may ask for:

- `params.colour_ids`: a label layer that stores **one RGB colour per segment** (uint8, 3 channels) instead of
  an id is presented as one `zyx` array of ids, one id per colour;
- `params.grid`: a label layer is presented on its image layer's voxel grid, so the two pair shape-for-shape.

It does everything `precomputed-http-i331` does, read the same way (that snippet's code, with `colour_ids`
added, a read of sections with a step that skips the sections in between, and errors that also name the
layer's type, data type and channel count). It does not supersede it.

- **URL.** Exactly one, either the layer directory (`…/composite_em`, trailing slash or not) or its `info`
  object (`…/composite_em/info`). Both open the same layer. **Prefer the `info` form in a binding:**
  `harness fetch` and the prefetch of `harness stage` fetch every binding URL whole, and the directory URL is
  not an object (404), while `info` is one with validators. No `precomputed://` prefix.
- **`info`.** `type` `image` or `segmentation`; `data_type` one of `uint8`, `int8`, `uint16`, `int16`,
  `uint32`, `int32`, `uint64`, `float32`; `num_channels`; and of the chosen scale `key`, `size`,
  `voxel_offset` (default `[0, 0, 0]`), `resolution`, the first of `chunk_sizes`, `encoding`, and
  `compressed_segmentation_block_size` for that encoding. The key is taken as `info` gives it, never
  composed. Anything else raises at open, naming what was found.
- **Encodings.** `raw` (little-endian, x fastest, then y, z, channel) and `compressed_segmentation` (uint32
  or uint64, any block size). Other encodings (`jpeg`, `png`, `compresso`, `jxl`, …) and sharded scales raise
  at open, with the layer's scales listed.
- **Content coding.** Chunk objects are commonly stored content-coded and served with a `Content-Encoding`
  header whatever the request accepts: gzip as CloudVolume writes by default (the meirovitch2025 layers),
  brotli elsewhere in BossDB's bucket. `io` hands on the stored bytes without the header, so the snippet
  decodes them: of the body's gzip decoding (told by its magic number), its brotli decoding and the body
  itself, it takes the first that is what the chunk must be (a raw chunk's exact length; a
  compressed_segmentation stream of 32-bit words whose first is the channel count; for `info`, a JSON
  object). A body that is none of them raises.
- **Access.** Always `chunk`. `open_array` reads `info` only (and the grid layer's, with `grid`). `read`
  fetches the chunk objects its region intersects, each whole, through `io.open` (`io.fetch` when the server
  gives no Content-Length or ignores Range). A `raw` chunk has to be decoded whole, because its content
  coding cannot be entered in the middle; a `compressed_segmentation` chunk is not decoded whole: only the
  block headers, values and table entries of the voxels asked for are looked up. Up to 128 MiB of chunks
  are kept per array, so neighbouring reads of the same chunks do not fetch them again. A z range read with
  a step is read one section at a time, so the chunks of the sections in between are not fetched. A 256×256
  patch of one plane costs at most 4 chunk objects.
- **Chunk names.** `<key>/<x0>-<x1>_<y0>-<y1>_<z0>-<z1>` in voxel coordinates: chunk `k` of an axis starts
  at `voxel_offset + k × chunk size` and ends at the next chunk or at `voxel_offset + size`, whichever is
  first.
- **Missing chunks.** A chunk object the server answers **404** for is a chunk that was never written and
  reads as 0, as in Neuroglancer. Only 404 means that; any other status raises. It is asked for once per
  array.
- **Axes.** `zyx` for one channel and for `colour_ids`, otherwise `czyx` for several channels: the reverse of
  the format's x, y, z, channel.
- **Type.** The layer's `data_type`; `uint32` with `colour_ids`.
- **Voxel size.** The scale's `resolution`, which the format defines in nanometres per voxel along x, y, z.
  `None` when it is not three positive numbers.

## Colours as ids

Some segmentation layers were written from colour images: `info` says `data_type: uint8` and
`num_channels: 3`, and every segment is painted in one RGB colour, the background black. Read as stored that
is a `czyx` array of three colour channels, which is no label: two segments that share a red value are one
value in the red channel.

With `colour_ids: true` the three channels are read together and each voxel becomes

    id = R × 65536 + G × 256 + B        (R, G, B = channels 0, 1, 2)

as `uint32`. Black `(0, 0, 0)` is 0, the background; every other colour is its own id, from 1 to 16777215.
The mapping is fixed, so a colour has the same id in every chunk, section and read, and the colour can be
had back from the id. The chunk is fetched and decoded as for any raw layer; the ids are made only of the
voxels asked for.

The ids are as good as the colours:

- two segments painted in the same colour are one id (the reader cannot tell them apart), and an id says
  nothing about which segment of the dataset's own numbering it is;
- a colour image that was smoothed, resampled by averaging or stored lossily has blended colours along its
  boundaries, which become ids of their own. `harness describe --binding` shows that as many more ids per
  plane than there are objects. The meirovitch2025 layer has none of it: its coarser scale `16_16_30` holds
  no colour that the finest scale lacks over the same region.

## Params

- `scale` (optional): which scale of the layer, as its position in `info`'s `scales` (an integer; `0`, the
  default, is the first, which is full resolution) or as its `key` (a string, exactly as `info` gives it).
  **How to choose it:** leave it out for full resolution. To see what a layer offers, bind any value that
  cannot be a scale (`scale: "?"`): `harness smoke` then fails with an error that gives the layer's `type`,
  `data_type` and `num_channels` and every scale's position, key, resolution, size, voxel_offset and
  encoding. A label and the raw it pairs with must be read at the same resolution: when the label's finest
  scale is coarser than the raw's (here 8×8×30 nm against 4×4×30), give the raw the scale of the label's
  resolution. Give the reason in the binding.
- `grid` (optional): URL of another precomputed layer, in either URL form; normally the raw a label pairs
  with. The opened array then has the **shape of that layer's scale of the same resolution** (found by
  `resolution`, not by key or position; when the grid layer has none, the error lists its scales). Its voxel
  0 sits at index `voxel_offset − grid voxel_offset` per axis; inside its own extent it returns its stored
  voxels, everywhere else 0, and a part that sticks out of the grid is not reachable. A read wholly outside
  the array's extent costs no request. **How to choose it:** set it on every label, to the URL of its raw:
  a label that is smaller than its raw or starts elsewhere needs it to pair at all (`harness smoke` reports
  `label … does not match raw …` without it), and a label of the raw's size has its offset checked instead of
  assumed. Give the reason in the binding.
- `colour_ids` (optional, `true` or `false`, default `false`): `true` presents a layer of three uint8
  channels as one `zyx` `uint32` array of ids, as described above. **How to choose it:** set it on a
  **label** whose layer has `data_type` uint8 and `num_channels` 3: the `scale: "?"` error names both, and
  without the param `harness smoke` opens such a label with a four-number `czyx` shape `[3, …]` where its
  raw has three. Leave it out for a raw (an RGB image stays three channels) and for a label stored as ids
  (one channel of an integer type). `true` on any other layer raises an error that gives the layer's `type`,
  `data_type` and `num_channels`. Expect one `harness smoke` warning with it when the record describes the
  stored samples: `dtype uint32 is not the record's ['uint8']`. Give the reason in the binding.

## Known limits

- **`colour_ids` is for three uint8 channels only**, in the order R, G, B. No RGBA, no 16-bit colours, no
  palette file, and no renumbering: the ids are sparse in 1 … 16777215 (the harness renumbers the instances
  of a crop itself).
- **"Not written" and "not annotated" read as 0.** A missing chunk, the part of a grid outside a placed
  label, and background (black, with `colour_ids`) are all 0.
- **A volume written with `size` as its stop coordinate** where `voxel_offset` is not 0 (BossDB's kharris15
  `spine/em`) is read as `precomputed-http-i331` reads it: the format's chunk name first and, when that is
  404 and the coordinate `size` falls inside the chunk, the name clipped at `size`.
- **Only `info` (or the directory URL) is in the binding's `urls`.** The harness knows sources from `urls`:
  `crop.json` validators and `harness stage`'s `derived_from` cover the `info` object, while the chunk
  objects and the `grid` layer's `info` are read through `io` (counted, host-checked, validators in
  `io.validators`) but are not prefetched, so an offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`)
  makes an unwritten chunk an error, not 0.
- Each chunk object costs a HEAD and a GET, and a `raw` chunk is fetched and decoded whole even for one row
  (here 8.4 MB for a 2048×2048×1 uint16 EM chunk, which gzip hardly shrinks, and about 150 kB gzip-coded
  for a 1024×1024×1 colour chunk, 3.1 MB decoded).
- Only the first entry of `chunk_sizes` is used. No sharded scales, no `jpeg`, `png`, `compresso`, `jxl`,
  `fpzip`, `kempressed`, `zfpc` or `crackle` encodings, no meshes, skeletons or annotation layers, no
  `segment_properties`.
- One array is one scale: no pyramid.

## Example

`examples/bossdb-meirovitch2025-smartem-mouse-cortex.yaml`: the SmartEM mouse cortex volume of Meirovitch et
al. 2025 on `bossdb-open-data.s3.amazonaws.com`. The raw is `composite_em` at scale `8_8_30` (uint16, `raw`
chunks of 2048×2048×1, gzip-coded); the label is `composite_3dseg` at its finest scale `8_8_30` (uint8 × 3
channels, `raw` chunks of 1024×1024×1, gzip-coded) with `colour_ids: true` and `grid` = the EM's `info`.
Both open as `zyx` `[94, 16384, 17408]` at 8×8×30 nm; the label is uint32.

Tested on that data:

- `harness smoke`: ok, both shapes `[94, 16384, 17408]`, one warning (`label 0: dtype uint32 is not the
  record's ['uint8']`, expected: the array holds ids, the record describes the colour samples).
- `harness describe --binding --planes 5`: 401 to 459 ids in the central 1024×1024 window of each plane,
  `id_max` about 16.7 million, 322 to 382 of the ids in one connected component, median 1 component per id,
  `fraction_nonzero` 0.63 to 0.65. Read as colour channels (the issue's measure, on planes 23 and 70) the
  label gave 212 to 214 values of at most 255 with a median of 2 components.
- Against an independent decode (the chunk objects `8_8_30/8192-9216_8192-9216_47-48` and `…_48-49` fetched
  and gunzipped outside the harness): the snippet's ids are equal voxel for voxel, 403 distinct values with
  black and 35.8 % background in section 47, as the record measured. 379 ids are shared by the two sections
  (of 402 and 400), so a colour is one object through z.
- `harness crop --n 4` (4 crops from 7 draws: 2 rejected as empty, 1 as unlabelled), `harness verify` (its
  only finding is that the issue's record block has no licence) and `harness preview`: the label outlines
  follow the membranes of the EM, which is what shows that the x, y order and the pairing of the two layers
  at 8×8×30 nm are right.

On layers written to a local range server (not part of this directory, which holds no tests): `colour_ids`
on gzip-coded, brotli-coded and plain chunks, with whole reads, patches, single voxels, steps and reversed
slices; the channel order of the id; a missing chunk; `grid` with a shifted label; a patch fetching only its
chunks and a z step fetching only its sections; the errors for `colour_ids` on a uint16 layer, on four
channels and with a value that is not a boolean, and for a `scale` that names none; and, without
`colour_ids`, the same arrays as `precomputed-http-i331` gives for one-channel and three-channel layers.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
