# precomputed-http-cut-chunks-i1663

Reads one scale of a [Neuroglancer precomputed](https://github.com/google/neuroglancer/tree/master/src/datasource/precomputed)
volume, an `image` or a `segmentation` layer, stored as plain objects under an HTTP(S) URL (public `s3://`
included), **where some chunk objects were cut short when they were written**.

It is `precomputed-http-layer` with two params added, `unreadable_chunks` and `grid_index`. Without them it is
that reader, line for line: the same `info` handling, shard reader, decoders, content codings, `grid`, offered
scales and batched reads, and a layer it reads is read the same, voxel for voxel (see that snippet's README for
all of it; the short form is under *What it reads*). Three things differ without the new params: the error for
a chunk object that does not decode says what the object is; a compressed_segmentation scale's object that
holds exactly the bytes of a raw chunk is that error and is not decoded (below); and a `grid` on which no voxel
of the array lies is an error, not an array of 0.

## What it was written for

BossDB's `wildenberg2023/mouse_v1_l4_p14/saturated_autoseg` (uint32, `compressed_segmentation`, blocks of
8×8×8, chunks of 256×256×64, one gzip-coded object per chunk) holds the object
`12_12_40/2492-2748_812-1068_704-768`:

| | |
|---|---|
| stored | 171,008 bytes, exactly 167 × 1024 (its three neighbours: 260,532, 230,550 and 260,211) |
| inflated, keeping what a stream that ends early gives | 718,624 bytes, and the gzip stream has no end: no final block, no CRC |
| the inflated part | the start of a `compressed_segmentation` chunk: channel offset 1, all 8,192 block headers with legal bit counts, values offsets ascending, the headers pointing as far as byte 1,006,944 |

So it is not a whole stream of another encoding (a raw uint32 chunk would be 16,777,216 bytes) but a chunk cut
at a 1 KiB boundary at upload, with at most 71 % of its bytes there. Every other precomputed reader raises on it, and a
stage job died there. The bucket gives no listing, so other such objects must be expected.

## `unreadable_chunks`

It concerns one case only: **an unsharded chunk object that is there (not 404) and does not decode** as the
scale's encoding. The reader first establishes what the object is:

- a body with the gzip magic is inflated piece by piece by a decompressor that keeps its output
  (`zlib.decompressobj`), which gives one of: a **whole** stream (it ends, and zlib has checked its CRC and
  length), a stream that **ends early** (every stored byte was taken, no error, no end of stream: what
  inflated is the start of what the stream held), or a **damaged** stream (inflating fails before the end;
  nothing of it is trusted);
- any other body is a whole brotli stream or is taken as it stands (brotli has no magic number and its decoder
  gives nothing of a stream that does not end, so a cut brotli body cannot be told from other bytes).

`raise` (the default) raises an error that starts with the object's URL, what it is and what `zero` would read,
e.g. `…/2492-2748_812-1068_704-768: gzip stream ends early (171008 bytes inflate to 718624, no end);
unreadable_chunks 'zero' reads 1009664 of 4194304 voxels as 0 (6220 of the 8192 blocks … are whole in the
inflated part)`, so that a report which keeps 300 characters of an error keeps those.

`zero` reads what the object holds whole and **0 for every other voxel of its chunk**, as a chunk that was
never written reads, and never an id the object does not hold:

| the object is | read as |
|---|---|
| a gzip stream that ends early, `compressed_segmentation` scale | **the blocks that are whole in the inflated part are decoded, the others read as 0.** A block is whole when its header, every word of its packed values and every table entry its voxels point to lie in the part. Blocks are stored x fastest, then y, then z, so these are the chunk's first planes, then part of a slab, plus later blocks of a single id whose table entry (shared with an earlier block) is in the part. Per channel for a layer of several |
| a gzip stream that ends early, `raw` scale | the voxels whose bytes are in the inflated part (the chunk's first, x fastest, then y, then z, then channel); the rest 0 |
| a gzip stream that ends early, `jpeg` scale | 0 for the whole chunk: a JPEG is not decoded in part |
| a whole stream (or plain bytes) of exactly a raw chunk's length, in a `compressed_segmentation` or `jpeg` scale | decoded as `raw`; nothing is lost |
| a damaged gzip stream; bytes that are neither the scale's encoding nor a raw chunk; an inflated part that is not the start of a chunk (an illegal bit count in a block header, channel offsets out of order) | 0 for the whole chunk |

Each such object is named once on stderr (a warning of the logger `precomputed-http-cut-chunks-i1663`, which
goes to stderr where no logging handler is set up, as in the harness's commands), with what it is and how many
voxels read as 0:

```
precomputed-http-cut-chunks-i1663: https://bossdb-open-data.s3.amazonaws.com/wildenberg2023/mouse_v1_l4_p14/saturated_autoseg/12_12_40/2492-2748_812-1068_704-768: gzip stream ends early (171008 bytes inflate to 718624, no end); 6220 of the 8192 blocks of [8, 8, 8] voxels of the compressed_segmentation uint32 chunk of [256, 256, 64] (x, y, z) are whole in the inflated part; read with 1009664 of 4194304 voxels as 0 (params.unreadable_chunks 'zero')
```

The opened array also keeps them as `unreadable` (url → the same words), for a test that has to show a read
was made.

**Why the whole blocks are decoded and the chunk is not zeroed whole.** Deflate output depends only on the
bytes before it, so what a stream gives before it ends early is exactly the start of what was written, and a
block all of whose words lie in that start decodes to the ids the whole chunk has there. What is not checked is
the CRC, which a cut stream does not have: the reading rests on the object being cut, not altered. A stream
that fails to inflate, or whose start is not laid out as a chunk, is zeroed whole; an alteration that leaves a
well-formed start would not be seen. On the
object above, the decoded part was compared with the three neighbouring chunks: of the voxels labelled on both
sides of a face, 96.9 % (z), 98.6 % (x) and 99.3 % (y) carry the same id, where two planes across the face
between two intact chunks beside it agree on 92.2 %.

**What `zero` does not do.** A chunk the store does not hold (404) reads as 0 with or without it and is never
named: that is a chunk that was never written. A chunk in a shard file that does not decode raises either way:
it is a range of a file, coded as `sharding` says, and no object was cut. Any status but 404 raises.

**A raw chunk in a `compressed_segmentation` scale.** The decoder alone does not tell one from the other: ids
below 2²⁴ read as block headers of 0 bits whose table offset is the id, so a raw chunk can decode, without an
error, to other ids. An object's bytes (after their content coding) that have exactly a raw chunk's length are
therefore read as `compressed_segmentation` only where they are laid out as an encoder writes it (the first
channel's data straight after the channel offsets, every block's table after the block headers and inside the
channel's data); otherwise they are the error above, and with `zero` a raw chunk with nothing lost.

## Params

None needs a look at the file with another tool: leave all out, and the errors list what the layer offers.

- `scale` (optional): which entry of `info`'s `scales` to open, its index (an integer; `0`, the default, is the
  first, normally the finest) or its key (a string, exactly as `info` gives it, such as `'12_12_40'`). Chosen by
  the record's voxel size, or by the resolution a label is stored at; a value that names no scale raises an
  error that lists every scale as `index: key, resolution in nm, size (x, y, z), encoding`, so `scale: -1` shows
  the choices. Bind the finest scale the record describes: the harness takes the coarser ones from `scales`.
- `grid` (optional): URL of another precomputed layer (root or `info`), normally the raw a label pairs with.
  The array then has the shape of the grid layer's scale of the same resolution, its voxel 0 at index
  `voxel_offset − grid voxel_offset`, its own voxels inside its extent and 0 elsewhere. Set it when smoke
  reports `label … does not match raw …` for two layers of one coordinate space. A grid layer with no scale of
  this resolution raises an error listing its scales; a placement that leaves no voxel of the array on the grid
  raises one giving both extents (`precomputed-http-layer` reads such an array as all 0).
- `grid_index` (optional, needs `grid`): three integers `[z, y, x]`, the index on the grid at which the array's
  voxel 0 sits, in place of the difference of the two `voxel_offset`s; negative where the array starts before
  the grid. Only for two layers whose `voxel_offset`s are not in one frame, from the deposit's documents or an
  overlay of the two layers. A value that is not three integers, or that puts the array wholly outside the
  grid, raises an error giving both layers' size and `voxel_offset`, the index the offsets alone give and the
  range of each axis. It also serves a test: an index that moves a given chunk into the window
  `harness describe --binding` reads.
- `unreadable_chunks` (optional): `raise` (the default) or `zero`, as above; any other value raises an error
  naming the two. It is chosen from the default's error: run without it, and set `zero` only for a layer where
  that error has named an object that is cut or is another encoding, with that object as the reason in the
  binding. It applies to every chunk object of the array, so set it per array, not on a raw for a defect seen
  in its label.

## What it reads (as `precomputed-http-layer`)

- **URL.** Exactly one: the layer root or its `info` object; prefer `info` in a binding (an object with
  validators, where the root is a 404).
- **Metadata.** `info` of `type` `image` or `segmentation`, `data_type` `uint8`, `int8`, `uint16`, `int16`,
  `uint32`, `int32`, `uint64` or `float32`. Axes `zyx` (`czyx` with `num_channels` above 1), voxel size from the
  scale's `resolution` in nm.
- **Encodings.** `raw`, `jpeg`, `compressed_segmentation` (uint32 and uint64, any block size).
- **Where chunks are.** `neuroglancer_uint64_sharded_v1` shard files (hash `identity`, `raw` or `gzip`), read
  by range, or one object per chunk named `<key>/<x0>-<x1>_<y0>-<y1>_<z0>-<z1>`, read whole. A chunk object is
  plain, gzip-coded or brotli-coded, told by its bytes. No listing is ever needed.
- **Access.** Always `chunk`. `open_array` reads `info` only (and the grid layer's). `read` fetches the chunks
  under its box together (`io.read_many`) and decodes them whole; up to 128 MiB of decoded chunks are kept per
  array.
- **Scales offered** (SPEC §2): the coarser scales that `info` puts on the opened array's grid, by the rules of
  `precomputed-http-layer`. With `grid_index` a scale is offered only where the index is a whole number of its
  voxels along every axis, and it is opened with the index over its factor (`{scale: 1, grid_index: […]}`).
  `unreadable_chunks` carries over to an offered scale, whose chunks are other objects.

## Known limits

- **A voxel read as 0 is not told from background.** In a chunk read in part, cells are cut off at the edge of
  what the object holds; stderr and `unreadable` say where, the array does not. With `zero` on a raw, a cut
  image chunk is black from the cut on.
- **`zero` hides a reader that does not fit.** An object in a coding this snippet does not decode (zstd,
  deflate without the gzip wrapper) or of a layer whose `info` is wrong reads as 0 chunk after chunk with
  `zero`; every one is named on stderr, and the reason in the binding has to rest on the default's error.
- **A cut brotli-coded or plain object is not read in part**: it cannot be told from other bytes, and with
  `zero` its chunk is 0.
- **A cut stream's CRC is not there to check**, see above.
- A gzip object cut inside its last 8 bytes (the CRC and length) has all its data: it is named, and no voxel
  reads as 0.
- The limits of `precomputed-http-layer` hold: only `info` is in the binding's `urls` (chunk objects are read
  through `io` and not prefetched); an unsharded chunk costs its stored bytes whole; a server that answers 403
  for a missing key makes an unwritten chunk an error; the shard hash `murmurhash3_x86_128`, the encodings
  `png`, `jpegxl`, `compresso`, `crackle`, `fpzip`, `kempressed`, `zfpc`, and meshes, skeletons and annotations
  are refused at open.

## Example

`examples/bossdb-wildenberg2023-mouse-primate-v1-synapse-development.yaml` binds the two labelled volumes of
BossDB's wildenberg2023: `em_aligned` (uint8, `raw`, chunks of 128×128×64) opened at `'12_12_40'`, and
`saturated_autoseg` at its first scale, placed on its image by `grid` and read with `unreadable_chunks: zero`.

Tested on that data (`MIA_HARNESS_ALLOWED_HOSTS=bossdb-open-data.s3.amazonaws.com`):

- `harness smoke` of the example: ok, raw and label zyx 1344×10400×7500 (p14) and 960×11616×10508 (p105),
  2,392,869 bytes; one warning, the scale that the patch is too small to check.
- **The probe of the issue**: p14 with `grid_index: [0, 4588, 1908]`, a deliberately wrong placement that brings
  the cut chunk into the window of `harness describe --binding … --planes 10`. With `unreadable_chunks: zero`:
  ok true, 132,450,319 bytes, all ten planes measured, among them z 739 (fraction_nonzero 0.487, 1618 ids,
  median 1 component per id), and the stderr line above. With the default: ok false, nine planes measured, and
  the error quoted under `raise`.
- **The real placement** (the example binding, no `grid_index`), through the harness's loader and `io`: after
  the intact chunk beside it, the box of planes 682-714, y 812-1068, x 2492-2748 on the raw grid reads without
  raising (raw 32×256×256 uint8; label uint32, 48.7 % nonzero, 1343 ids), `unreadable` then names the object,
  and the faces of the decoded part agree with the neighbouring chunks as given above.
- Synthetic layers behind a stand-in `io`, uint32 and uint64: an intact layer reads exactly as through
  `precomputed-http-layer`, with and without the param; one chunk object cut at every 37th length reads, with
  `zero`, its true id or 0 at every voxel and no voxel outside the chunk changes; a damaged stream, other
  bytes and a cut plain body read 0; a whole raw chunk in the `compressed_segmentation` scale reads with nothing
  lost; a 404 stays silent; a cut raw chunk keeps its first voxels.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
