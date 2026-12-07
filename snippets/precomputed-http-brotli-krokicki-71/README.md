# precomputed-http-brotli-krokicki-71

Reads one scale of a [Neuroglancer precomputed](https://github.com/google/neuroglancer/tree/master/src/datasource/precomputed)
volume, an `image` or a `segmentation` layer, stored as plain objects under an HTTP(S) URL (public `s3://`
included). It never lists the store: everything is found from the layer's `info`.

It is `precomputed-http-krokicki-27` with one thing added, and supersedes it: **chunk objects that the store
keeps content-coded with brotli** (`Content-Encoding: br`, as the layers of Open NeuroData's `open-neurodata`
bucket are) are decoded. `io` hands a body on as stored and does not name its coding (SPEC §2), so 27 took the
14 stored bytes of a brotli-coded chunk for the chunk itself (`chunk … of 14 bytes does not decode as raw`).
The params, the shard reader, the decoders and `grid` are 27's, unchanged; a layer 27 reads is read the same.

- **URL.** Exactly one: the layer root (`…/ritaN2/image`, trailing slash or not) or its `info` object
  (`…/ritaN2/image/info`); a `precomputed://` prefix is dropped. Both open the same layer. **Prefer the `info`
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
  the last chunk of an axis clipped to the size), read whole.
- **Content coding of chunk objects.** The bytes of an unsharded chunk decide, since nothing else says:
  1. bytes that are a chunk of the scale's encoding as they stand are used as they are: `raw` of exactly
     the chunk's size in bytes; `jpeg` starting `FF D8`; `compressed_segmentation` laid out as one (a whole
     number of 32-bit words, channel offsets inside the data, and every block header's bit count one of 0, 1,
     2, 4, 8, 16, 32);
  2. otherwise bytes starting with the gzip magic `1F 8B` are inflated;
  3. otherwise they are decoded as brotli, which has no magic. Bytes that are none of the three raise, naming
     the chunk, its stored length and its first bytes.

  The plain test comes first so that no plain chunk is ever handed to the brotli decoder, which accepts some
  short prefixes followed by anything (a plain six-channel `compressed_segmentation` chunk starts with byte
  `06`, a complete empty brotli stream). Chunks of one layer may differ in coding. Shard contents are coded
  as `sharding` says and not looked at this way.
- **Access.** Always `chunk`. `open_array` reads `info` only (and the grid layer's, with `grid`). `read`
  fetches and decodes the chunks its region intersects and nothing else; a brotli or gzip body is one stream,
  so a chunk is decoded whole. Shard indexes, minishard indexes and up to 128 MiB of decoded chunks are kept
  per array, unsigned chunks in the narrowest unsigned type that holds their values (a 512×512×16 chunk of
  uint64 ids below 256 is kept in 4 MiB, not 32); what `read` returns always has the layer's `data_type`.
- **Missing chunks read as 0**, as in Neuroglancer: a chunk the minishard index does not list, an empty
  minishard, a shard file or (unsharded) a chunk object the server answers **404** for. Only 404 means that;
  any other status raises.

## Params

Neither needs a look at the file with another tool: leave both out, and if the result is not what the record
says, the errors below list what the layer offers.

- `scale` (optional): which entry of `info`'s `scales` to open, by index: `0` (the default) is the first,
  which is normally the finest. Choose it by the record's voxel size: a value that names no scale raises an
  error that lists every scale as `index: key, resolution in nm, size (x, y, z), encoding`, so `scale: -1`
  shows the choices. Give the reason in the binding.
- `grid` (optional): URL of another precomputed layer, in either URL form; normally the raw a label pairs
  with. The opened array then has the shape of **the grid layer's scale of the same resolution** (found by
  resolution, since the two layers' keys and scale order can differ). Its voxel 0 sits at index
  `voxel_offset − grid voxel_offset`; inside its own extent it returns its stored voxels, everywhere else 0,
  and a part that sticks out of the grid is not reachable. A read wholly outside the layer's extent costs no
  request. Set it when smoke reports `label … does not match raw …` for two layers of one coordinate space; a
  grid layer with no scale of this resolution raises an error listing its scales. Give the reason in the
  binding. Not needed when label and raw have the same size and `voxel_offset`, as in the example.

There is no param for the content coding: it is read from each chunk's bytes.

## Known limits

- **Outside a placed layer, "not segmented" reads as background.** With `grid`, the label is 0 on the part of
  the raw grid that it does not cover, and nothing in the array tells that from unlabelled tissue.
- **Only `info` (or the root URL) is in the binding's `urls`.** `crop.json` validators and `harness stage`'s
  `derived_from` cover the `info` object, while the shard files, chunk objects and the `grid` layer are read
  through `io` (counted, host-checked, validators in `io.validators`) but are not prefetched, so an offline
  re-stage from the cache cannot reach them.
- **Cost.** An unsharded chunk costs one HEAD and its stored bytes, whole, whatever part of it the region
  needs; `io` reads ranges in 1 MiB blocks, so each of a sharded chunk's three reads is at least one block. On
  the example an image chunk (512×512×16 `raw`, brotli) is 2.6 to 3.6 MB and a label chunk 21 B to 52 KB, a
  256×256 patch lies on 1 to 4 of each, and `harness crop --n 4` fetched 21 MB.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`) makes
  an unwritten shard or chunk an error, not 0.
- A `raw` chunk object whose coded length happens to equal the chunk's plain length is read as plain. Only a
  chunk that hardly compresses can be that long.
- Other content codings (zstd, deflate without the gzip wrapper) are not decoded; such a chunk raises as in
  3. above.
- Not read, and refused at open by name: the shard hash `murmurhash3_x86_128` (used for meshes and skeletons;
  image layers written by cloud-volume and igneous use `identity`), the encodings `png`, `jpegxl`,
  `compresso`, `crackle`, `fpzip`, `kempressed` and `zfpc`, and meshes, skeletons and annotations.
- Only the first of a scale's `chunk_sizes` is used (every chunking listed holds the whole scale).
- One array is one scale; the pyramid is not combined.

## Example

`examples/neurodata-bhatla15-celegans-pharynx-sstem.yaml`: the ssTEM volume of a C. elegans pharynx
(Bhatla et al. 2015) on `open-neurodata.s3.amazonaws.com`: `image` (8 scales, scale 0 `2_2_50`, uint8, `raw`
chunks of 512×512×16, zyx 1199×14378×13101, 2×2×50 nm) and `annotation` (one scale `2_2_50`, uint64,
`compressed_segmentation` with blocks of 8×8×8, same size and `voxel_offset` 0). Every chunk object of both is
stored brotli-coded; `info` is plain JSON; a key that does not exist answers 404.

Tested on that data with `harness smoke` and `harness crop --n 4` (4 crops made; in `harness preview` and in an
overlay of a whole chunk plane the segment outlines lie on the membranes). The chunks the record names, read
through the snippet:

- `2_2_50/7680-8192_8192-8704_64-80`: image uint8 0–255, mean 142.2, p1 39, p99 218, equal voxel for voxel
  to the object brotli-decoded and reshaped x-fastest outside the snippet; label ids 0, 2, 3, 5, 10, 12, 22,
  32, 33, 34 (10 ids in 0..34), 91.3 % labelled, equal voxel for voxel to a plain-loop decoder written from
  the format's text. Both as the record reports them.
- `2_2_50/6144-6656_7168-7680_592-608`: image mean 96.1; its label chunk (21 stored bytes) reads all 0.
- Scale 1 (`4_4_50`) correlates 0.97 with scale 0 averaged 2×2; scale 7 (`256_256_50`) opens and reads a
  whole plane; `scale: 8` and `scale: -1` raise the list of the 8 scales.

Variants the real layers do not hold were checked against layers written by an independent encoder over a
local range server: `raw` (uint8, uint16, int16, float32) and `compressed_segmentation` (uint32, uint64, ids
above 2³², blocks of 8×8×8 and 4×8×2) chunks stored plain, gzip, brotli and mixed within one layer; `jpeg` in
all three; 2, 3 and 6 channels; raw chunks whose plain bytes begin like gzip, brotli or JPEG; gzip- and
brotli-coded `info`; `voxel_offset`, chunks clipped at the volume's edge and missing chunks; `grid` with a
brotli label; sharded layers with `raw` and `gzip` shard encodings; bytes that are no chunk in any coding (the
error). The plain and gzip `raw` and `compressed_segmentation` layers and the sharded ones were read by
`precomputed-http-krokicki-27` as well, with the same result.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
