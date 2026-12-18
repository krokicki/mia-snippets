# precomputed-http-layer

Reads one scale of a [Neuroglancer precomputed](https://github.com/google/neuroglancer/tree/master/src/datasource/precomputed)
volume, an `image` or a `segmentation` layer, stored as plain objects under an HTTP(S) URL (public `s3://`
included). It never lists the store: everything is found from the layer's `info`.

It is `precomputed-http-scales` with one thing added, `scale` by a scale's key as well as by its index, and
supersedes it and `precomputed-http-i331`, whose bindings name a scale by key. Like `precomputed-http-scales`:

- **The opened array offers the layer's coarser scales** (`scales`, SPEC §2), so that a stage whose rule asks
  for the source's levels takes a coarse level from the source's own pyramid, where the layer stores a scale of
  exactly the level's factors, and not from the finest scale.
- **The chunks under a box are fetched together** (`io.read_many`): the shard indexes of the box, then its
  minishard indexes, then its chunks, each as one batch over the job's connections.

The shard reader, the decoders, the content codings and `grid` are those of `precomputed-http-scales`, unchanged;
a layer it reads is read the same, voxel for voxel.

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
- **Scales offered.** A scale of the layer is offered, with the `scale` that opens it, only where `info` says
  that its voxel i covers voxels i·f to (i+1)·f of the opened array on every axis:
  1. its `resolution` is a whole multiple of the opened scale's, the same along x and y;
  2. its `voxel_offset` times the factor is the opened scale's, and its `size` is the opened scale's over the
     factor, rounded up;
  3. with `grid`, the grid layer has a scale of that resolution and 2. holds of it against the grid the array
     is presented on;
  4. this snippet reads it (its encoding and sharding).

  A scale that fails one of these is left out and nothing is said: the harness then reduces that level from the
  opened array. The harness opens an offered scale through this snippet with `scale` set (and the binding's
  `grid`), and checks it against the opened array on real data before it reads a level from it (SPEC §2).
- **Reads together.** `read` gathers the chunks under its box that are not held decoded and fetches their bytes
  in three batches (one for an unsharded scale). On a harness without `io.read_many` it asks for one at a
  time.
- **Missing chunks read as 0**, as in Neuroglancer: a chunk the minishard index does not list, an empty
  minishard, a shard file or (unsharded) a chunk object the server answers **404** for. Only 404 means that;
  any other status raises.

## Params

Neither needs a look at the file with another tool: leave both out, and if the result is not what the record
says, the errors below list what the layer offers.

- `scale` (optional): which entry of `info`'s `scales` to open: its index (an integer; `0`, the default, is the
  first, which is normally the finest) or its key (a string, exactly as `info` gives it, such as `'8_8_30'`).
  Choose it by the record's voxel size: a value that names no scale raises an
  error that lists every scale as `index: key, resolution in nm, size (x, y, z), encoding`, so `scale: -1`
  shows the choices. Give the reason in the binding.
  Bind the finest scale the record describes: the harness takes the coarser ones from `scales` where a rule asks for them.
- `grid` (optional): URL of another precomputed layer, in either URL form; normally the raw a label pairs
  with. The opened array then has the shape of **the grid layer's scale of the same resolution** (found by
  resolution, since the two layers' keys and scale order can differ). Its voxel 0 sits at index
  `voxel_offset − grid voxel_offset`; inside its own extent it returns its stored voxels, everywhere else 0,
  and a part that sticks out of the grid is not reachable. A read wholly outside the layer's extent costs no
  request. Set it when smoke reports `label … does not match raw …` for two layers of one coordinate space; a
  grid layer with no scale of this resolution raises an error listing its scales. Give the reason in the
  binding. Not needed when label and raw have the same size and `voxel_offset`.

There is no param for the content coding: it is read from each chunk's bytes.

## Known limits

- **Outside a placed layer, "not segmented" reads as background.** With `grid`, the label is 0 on the part of
  the raw grid that it does not cover, and nothing in the array tells that from unlabelled tissue.
- **Only `info` (or the root URL) is in the binding's `urls`.** `crop.json` validators and `harness stage`'s
  `derived_from` cover the `info` object, while the shard files, chunk objects and the `grid` layer are read
  through `io` (counted, host-checked, validators in `io.validators`) but are not prefetched, so an offline
  re-stage from the cache cannot reach them.
- **Cost.** An unsharded chunk costs one HEAD and its stored bytes, whole, whatever part of it the region
  needs; `io` reads ranges in 1 MiB blocks, so each of a sharded chunk's three reads is at least one block.
  A small box therefore costs about the same from any scale; the saving shows where a level's box at the
  finest scale spans many chunks.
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
- One array is one scale. A scale with unequal factors along x and y, or of a resolution that is no whole
  multiple, is never offered; the harness reduces those levels from the opened array.
- The harness checks a scale on a crop's box and needs 16 of the scale's voxels along y and x to judge it, so a
  crop of 256 uses the scales up to 8 times coarser, whatever the layer stores beyond.

## Example

`examples/bossdb-zhang2025-hydra-endodermal-nerve-net-em.yaml` binds seven unsharded layers of one public S3
bucket: the image (`raw`, uint8, opened by key at `'8_8_30'`, chunks of 512×512×64) and six segmentations
(`raw`, uint32, at their first scale, five of them in chunks of 512×512×16), every chunk object gzip-coded and
most label chunks never written.

Tested on that data, against `precomputed-http-brotli-krokicki-71` with the same binding otherwise (its `scale`
by index):

- `harness smoke`: ok, all seven arrays zyx 1830×69632×90112, 0.4 MB fetched; the warning names the two scales
  the patch is too small to check.
- `harness stage`, 20 crops of 256³ at level 1 (16 train, 2 val, 2 test), then `check-stage`: ok, and every
  data file of the output is byte for byte the other reader's.

  | reader | bytes fetched | requests | most in flight | seconds |
  |---|---|---|---|---|
  | `precomputed-http-brotli-krokicki-71` | 649 MB | 7836 | 2 | 301 |
  | `precomputed-http-layer` | 649 MB | 7837 | 4 | 94 |

  Of the requests 6520 are answered 404: a chunk that was never written is asked for twice by `io` (a HEAD,
  then its first byte). A gzip-coded chunk is inflated with `imagecodecs.gzip_decode`, which took 13 ms for an
  image chunk of this layer where `zlib.decompress` took 43 ms: a chunk is inflated again when a later read
  finds it gone from the 128 MiB of decoded chunks an array keeps, and one crop here touches more than that.

The offered scales and the shard reader are tested on `precomputed-http-scales`' example, which this snippet
reads the same.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
