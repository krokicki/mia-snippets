# precomputed-http-krokicki-27

Reads one scale of a [Neuroglancer precomputed](https://github.com/google/neuroglancer/tree/master/src/datasource/precomputed)
volume, an `image` or a `segmentation` layer, stored as plain objects under an HTTP(S) URL (public `s3://`
included). It never lists the store: everything is found from the layer's `info`. Besides the format it adds
`params.grid`: a layer that covers a sub-box of another (a segmentation inside its EM image) is presented on
that other layer's voxel grid, so the two pair shape-for-shape.

- **URL.** Exactly one: the layer root (`…/minnie65/em`, trailing slash or not) or its `info` object
  (`…/minnie65/em/info`); a `precomputed://` prefix is dropped. Both open the same layer. **Prefer the `info`
  form in a binding:** `harness fetch` and the prefetch of `harness stage` fetch every binding URL whole, and
  the root is not an object (404), while `info` is one with validators.
- **Metadata.** `info` must be `type` `image` or `segmentation` with a `data_type` of `uint8`, `int8`,
  `uint16`, `int16`, `uint32`, `int32`, `uint64` or `float32`. Of the chosen scale it reads `key`, `size`,
  `voxel_offset`, `resolution`, the first of `chunk_sizes`, `encoding`, `compressed_segmentation_block_size`
  and `sharding`. Anything it cannot read raises at open, naming what was found.
- **Axes and shape.** `info` gives sizes, offsets and resolution as x, y, z; the array is `zyx` with shape
  `(size z, size y, size x)`. A layer with `num_channels` above 1 is `czyx`.
- **Voxel size.** The scale's `resolution`, which the format defines in nanometres: `{z, y, x}`.
- **Encodings.** `raw` (little-endian), `jpeg` (uint8, 1 or 3 channels, through `imagecodecs`) and
  `compressed_segmentation` (uint32 and uint64, any block size, decoded with numpy).
- **Where chunks are.** A scale with `sharding` (`neuroglancer_uint64_sharded_v1`, hash `identity`,
  minishard index and data each `raw` or `gzip`) is read by range from its shard files
  `<root>/<key>/<shard, hex>.shard`: the chunk's compressed Morton code gives the shard and the minishard, the
  shard index (16 bytes per minishard at the head of the file) gives the minishard index, and that gives the
  chunk's offset and length. A scale without `sharding` has one object per chunk,
  `<root>/<key>/<x0>-<x1>_<y0>-<y1>_<z0>-<z1>`, read whole; a body stored gzip-coded (`io` hands it on as
  stored) is inflated.
- **Access.** Always `chunk`. `open_array` reads `info` only (and the grid layer's, with `grid`). `read`
  fetches and decodes the chunks its region intersects and nothing else. Shard indexes, minishard indexes and
  up to 128 MiB of decoded chunks are kept per array, so neighbouring planes of the same chunks cost nothing
  more.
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
  resolution, since the two layers' keys and scale order can differ: `8_8_40` and `8x8x40` here). Its voxel 0
  sits at index `voxel_offset − grid voxel_offset`; inside its own extent it returns its stored voxels,
  everywhere else 0, and a part that sticks out of the grid is not reachable. A read wholly outside the
  layer's extent costs no request. Set it when smoke reports `label … does not match raw …` for two layers of
  one coordinate space; a grid layer with no scale of this resolution raises an error listing its scales. Give
  the reason in the binding.

## Known limits

- **Outside a placed layer, "not segmented" reads as background.** With `grid`, the label is 0 on the part of
  the raw grid that it does not cover, and nothing in the array tells that from unlabelled tissue. For
  minnie65 the segmentation covers most of the EM's tissue, and the EM's own bounding box has empty margins
  that the harness's content filter rejects.
- **Only `info` (or the root URL) is in the binding's `urls`.** `crop.json` validators and `harness stage`'s
  `derived_from` cover the `info` object, while the shard files, chunk objects and the `grid` layer are read
  through `io` (counted, host-checked, validators in `io.validators`) but are not prefetched, so an offline
  re-stage from the cache cannot reach them.
- **Cost.** `io` reads ranges in 1 MiB blocks, so each of a chunk's three reads (shard index, minishard index,
  data) is at least one block where the blocks are not already cached, and each shard file costs one HEAD. On
  minnie65 a 512×512 patch of one plane cost 17 MB for the EM and 9 MB for the segmentation.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`) makes
  an unwritten shard or chunk an error, not 0.
- Not read, and refused at open by name: the shard hash `murmurhash3_x86_128` (used for meshes and skeletons;
  image layers written by cloud-volume and igneous use `identity`), the encodings `png`, `jpegxl`,
  `compresso`, `crackle`, `fpzip`, `kempressed` and `zfpc`, and meshes, skeletons and annotations.
- Only the first of a scale's `chunk_sizes` is used (every chunking listed holds the whole scale).
- One array is one scale; the pyramid is not combined.

## Example

`examples/microns-minnie65-cortical-mm3-em.yaml`: the MICrONS minnie65 EM (`em`, scale `8_8_40`, uint8, `raw`
chunks of 128×128×16 in gzip shards, zyx 13088×180224×212992) and its segmentation (`seg`, scale `8x8x40`,
uint64, `compressed_segmentation` with blocks of 16×16×2 in chunks of 128×128×32) on
`bossdb-open-data.s3.amazonaws.com`, both 8×8×40 nm. The label is bound with `grid` = the EM: its voxel 0 is
at z 34, y 16484, x 12561 of the EM grid.

Tested on that data with `harness smoke` and `harness crop --n 4` (4 crops made, segment outlines on the
membranes in `harness preview`). Outside the binding, on the same layers: the EM's `jpeg` scales (1 and 8)
and the segmentation's coarser scales (block sizes 8×8×4 and 8×8×8) open and read; EM scale 1 correlates 0.91
with scale 0 averaged 2×2, and every voxel of segmentation scale 1 on the EM scale-1 grid equals one of the
four scale-0 voxels under it, so offsets, Morton codes and both decoders agree across scales. Variants the
real layers do not hold were checked against layers written by an independent encoder over a local range
server: unsharded chunks (plain and stored gzip), `raw` minishard indexes and data, other shard, minishard
and preshift bits, several channels, the other data types, uint32 segmentation ids, every
`compressed_segmentation` bit width, chunks clipped at the volume's edge, missing chunks and clipped
placements.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
