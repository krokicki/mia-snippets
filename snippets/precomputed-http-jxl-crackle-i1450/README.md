# precomputed-http-jxl-crackle-i1450

Reads one scale of a [Neuroglancer precomputed](https://github.com/google/neuroglancer/tree/master/src/datasource/precomputed)
volume, an `image` or a `segmentation` layer, stored as plain objects under an HTTP(S) URL. It never lists the
store: everything is found from the layer's `info`.

It is `precomputed-http-layer` with two chunk encodings added, and reads every layer that snippet reads the same,
voxel for voxel (the shard reader, the other decoders, the content codings, `grid` and the offered scales are its
code, unchanged). It does not supersede it: a binding that needs neither encoding keeps the reader it was tested
with.

- **`jxl`**: a chunk is one JPEG XL image, decoded through `imagecodecs` (`jpegxl_decode`). As with `jpeg`, the
  image's rows end to end are the chunk's voxels with x fastest, then y, then z (cloud-volume writes a chunk of
  128×128×16 as an image 128 wide and 2048 high). As with `jpeg`, only the number of samples is required to be
  the chunk's, not that width. `uint8` with 1, 3 or 4 channels; an image of another type or size raises. The
  example's chunks have one channel; three were read from a chunk encoded for the test.
- **`crackle`** ([seung-lab/crackle](https://github.com/seung-lab/crackle), stream versions 0 and 1): decoded in
  this snippet with numpy, since no crackle decoder is on the dependency allowlist. A stream holds, per z plane,
  a *crack code* that draws the borders between the plane's regions, and a table that gives each region's id.
  A plane is decoded by itself: its crack code is walked, the regions the cracks leave are numbered in the order a
  row-by-row scan meets them (the order the table names them in), and each pixel gets its region's id. **Only
  the planes a read asks for are decoded**; a decoded plane is kept as its region numbers (uint16 or uint32) and
  the regions' ids. One plane of a 256×256 chunk takes about 2 ms.

  Read: flat labels, both crack formats (cracks that part regions, which the encoder chooses for most chunks, and
  cracks that join them, which it chooses for a chunk with more borders than not), unsigned ids stored in 1, 2, 4
  or 8 bytes, one channel. The header's checksum (crc8) is checked, the stream's size must be the chunk's, and
  the number of regions a plane's crack code draws must be the number its labels name: a plane that fails raises,
  naming the chunk and the plane. **Not read, and refused by name when a chunk has them**: pin labels (written
  only when an encoder is asked for them; cloud-volume and igneous do not ask), a Markov model for the crack
  codes (likewise off by default), signed ids, and a grid smaller than the plane. The crc32c fields of version 1
  are not checked (no CRC-32C is on the allowlist).

Everything else is `precomputed-http-layer`'s:

- **URL.** Exactly one: the layer root or its `info` object; a `precomputed://` prefix is dropped. **Prefer the
  `info` form in a binding**: it is an object that exists, with validators; the root answers 404.
- **Metadata.** `info` must be `type` `image` or `segmentation` with a `data_type` of `uint8`, `int8`, `uint16`,
  `int16`, `uint32`, `int32`, `uint64` or `float32`. Of the chosen scale it reads `key`, `size`, `voxel_offset`,
  `resolution`, the first of `chunk_sizes`, `encoding`, `compressed_segmentation_block_size` and `sharding`.
  Other keys are ignored: a segmentation exported from a graphene (CAVE) layer still carries `graph`, `data_dir`
  and `mesh_dir`, and is read as the static layer it is. Anything it cannot read raises at open, naming what was
  found.
- **Axes, shape, voxel size.** `info` gives sizes, offsets and resolution as x, y, z; the array is `zyx` (`czyx`
  with `num_channels` above 1), voxel size from the scale's `resolution`, which the format defines in nanometres.
- **Encodings.** `raw`, `jpeg`, `jxl`, `compressed_segmentation` and `crackle`. Any other raises at open, listing
  these.
- **Where chunks are.** A scale with `sharding` (`neuroglancer_uint64_sharded_v1`, hash `identity`, minishard
  index and data each `raw` or `gzip`) is read by range from its shard files; a scale without has one object per
  chunk, read whole, whose content coding (plain, gzip or brotli) is told from its bytes: a `jxl` chunk as it
  stands starts `FF 0A` or with the JPEG XL container's signature, a `crackle` chunk with `crkl`.
- **Access.** Always `chunk`. `open_array` reads `info` only (and the grid layer's, with `grid`). `read` fetches
  the chunks its region intersects, the chunks under a box together (`io.read_many`), and decodes of them what
  the format makes it: a `jxl` chunk whole (one image), a `crackle` chunk the planes of the region. Shard and
  minishard indexes and up to 128 MiB of decoded chunks are kept per array.
- **Scales offered.** The coarser scales `info` puts on the same grid (resolution a whole multiple, the same
  along x and y; `voxel_offset` and `size` those of the opened scale over the factor; with `grid`, the same of
  the grid layer) are offered as `scales` (SPEC §2), each opened by `scale`; any other is left out.
- **Missing chunks read as 0**: a chunk the minishard index does not list, a shard file or chunk object the
  server answers 404 for. Any other status raises.

## Params

Neither needs a look at the file with another tool: leave both out, and if the result is not what the record
says, the errors list what the layer offers.

- `scale` (optional): which entry of `info`'s `scales` to open: its index (an integer; `0`, the default, is the
  first, normally the finest) or its key (a string, exactly as `info` gives it, such as `'18_18_45'`). Choose it
  by the record's voxel size: a value that names no scale raises an error that lists every scale as `index: key,
  resolution in nm, size (x, y, z), encoding`, so `scale: -1` shows the choices. Bind the finest scale the record
  describes; the harness takes the coarser ones from `scales`.
- `grid` (optional): URL of another precomputed layer, in either URL form; normally the raw a label pairs with.
  The array then has the shape of the grid layer's scale of the same resolution, its voxel 0 at index
  `voxel_offset − grid voxel_offset`; inside its own extent it returns its stored voxels, everywhere else 0. Set
  it when smoke reports `label … does not match raw …` for two layers of one coordinate space; a grid layer with
  no scale of this resolution raises an error listing its scales. A read wholly outside the layer's extent costs
  no request.

## Known limits

- The crackle variants named above are refused, not read; a layer written with them needs a new snippet.
- With `grid`, the label is 0 on the part of the raw grid it does not cover, and nothing in the array tells that
  from unlabelled tissue.
- Only `info` is in the binding's `urls`: shard files, chunk objects and the `grid` layer are read through `io`
  (counted, host-checked) but not prefetched, so an offline re-stage from the cache cannot reach them.
- `io` reads ranges in 1 MiB blocks, so each of a sharded chunk's three reads (shard index, minishard index,
  chunk) is at least one block: a 512×512 plane of the example costs about 20 MB for raw and label together.
- A server that answers 403 instead of 404 for a missing key makes an unwritten shard or chunk an error, not 0.
- Not read, and refused at open by name: the shard hash `murmurhash3_x86_128`, the encodings `png`, `compresso`,
  `fpzip`, `kempressed` and `zfpc`, and meshes, skeletons and annotations. Only the first of a scale's
  `chunk_sizes` is used.

## Example

`examples/zheng-hippocampal-ca3-tem-connectomics.yaml`: the image of a mouse hippocampal CA3 ssTEM volume (uint8,
`jxl`, eight sharded scales from 18×18×45 nm, chunks of 128×128×16, shard data raw) and its segmentation
`seg_m195` (uint64, `crackle`, one sharded scale, chunks of 256×256×32, each gzip-coded in its shard), which
covers a sub-box of the image and is placed on the image's grid with `grid`.

Tested on that data:

- `harness smoke`: ok, both arrays zyx 3388×98304×98304, 7.5 MB fetched; the image's scales 2 to 16 times
  coarser are opened and checked against the patch, and the warning names the three the patch is too small for.
  Smoke's patch lies at the origin of the image grid, outside the segmentation.
- `harness crop --n 4`: four labelled crops in 28 s, 95 MB fetched.
- Read through the snippet inside the segmentation (around x 46000, y 48000, z 1100 of the image grid, and four
  other boxes, one 40 planes deep across a chunk border): 512×512 of raw and label in about 2 s; 144 ids, the
  label's borders lying on the membranes of the raw (mean intensity 83 on a border pixel against 152 elsewhere).
  A box read whole, plane by plane and with a step gives the same voxels.
- The crackle decoder against the streams' own checksums: version 1 stores, per plane, the crc32c of the region
  numbers its decoder must arrive at. Computed outside the snippet for every plane these reads decoded (188
  planes of 36 chunks) and for all planes of three whole chunks, none differs. All of these chunks use cracks
  that part regions; the other crack format was tested on planes encoded for the test (128 random planes of 1×1
  to 300×64 pixels in both formats, against a flood fill), as no chunk met in this layer uses it. Streams
  altered for the test (pins, a Markov order, signed ids, a wrong size, version or header checksum) are refused
  with what they hold.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
