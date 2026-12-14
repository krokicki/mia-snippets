# precomputed-http-i331

Reads one scale of an unsharded Neuroglancer precomputed image or segmentation layer stored as plain objects
under an HTTP(S) URL (public `s3://` included): `info` and one object per chunk. It never lists the store.
Chunk names are computed from `info`, so it works on a bucket that has no directory index, where the layer URL
itself answers 404. Besides the format it offers `params.grid`: a label layer that covers part of its image
layer is presented on that layer's voxel grid, so the two pair shape-for-shape.

- **URL.** Exactly one, either the layer directory (`…/kharris15/spine/em`, trailing slash or not) or its
  `info` object (`…/kharris15/spine/em/info`). Both open the same layer. **Prefer the `info` form in a
  binding:** `harness fetch` and the prefetch of `harness stage` fetch every binding URL whole, and the
  directory URL is not an object (404), while `info` is one with validators. No `precomputed://` prefix.
- **`info`.** `type` `image` or `segmentation`; `data_type` one of `uint8`, `int8`, `uint16`, `int16`,
  `uint32`, `int32`, `uint64`, `float32`; `num_channels`; and of the chosen scale `key`, `size`,
  `voxel_offset` (default `[0, 0, 0]`), `resolution`, the first of `chunk_sizes`, `encoding`, and
  `compressed_segmentation_block_size` for that encoding. The key is taken as `info` gives it, never composed
  (`2_2_50` in one layer, `2.0_2.0_50.0` in the next). Anything else raises at open, naming what was found.
- **Encodings.** `raw` (little-endian, x fastest, then y, z, channel) and `compressed_segmentation` (uint32
  or uint64, any block size). Other encodings (`jpeg`, `png`, `compresso`, `jxl`, …) and sharded scales raise
  at open, with the layer's scales listed.
- **Content coding.** Chunk objects are commonly stored content-coded and served with a `Content-Encoding`
  header whatever the request accepts: brotli in BossDB's bucket, gzip as CloudVolume writes by default.
  `io` hands on the stored bytes without the header, so the snippet decodes them: of the body's gzip decoding
  (told by its magic number), its brotli decoding and the body itself, it takes the first that is what the
  chunk must be (a raw chunk's exact length; a compressed_segmentation stream of 32-bit words whose first
  is the channel count; for `info`, a JSON object). A body that is none of them raises.
- **Access.** Always `chunk`. `open_array` reads `info` only (and the grid layer's, with `grid`). `read`
  fetches the chunk objects its region intersects, each whole, through `io.open` (`io.fetch` when the server
  gives no Content-Length or ignores Range). A `raw` chunk has to be decoded whole, because its content
  coding cannot be entered in the middle; a `compressed_segmentation` chunk is not decoded whole: only the
  block headers, values and table entries of the voxels asked for are looked up. Up to 128 MiB of chunks
  are kept per array, so neighbouring planes of the same chunks are not fetched again. A 256×256 patch of
  one plane of 512×512×16 chunks costs at most 4 chunk objects.
- **Chunk names.** `<key>/<x0>-<x1>_<y0>-<y1>_<z0>-<z1>` in voxel coordinates: chunk `k` of an axis starts
  at `voxel_offset + k × chunk size` and ends at the next chunk or at `voxel_offset + size`, whichever is
  first.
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
  at the same resolution. Give the reason in the binding.
- `grid` (optional): URL of another precomputed layer, in either URL form; normally the raw a label pairs
  with. The opened array then has the **shape of that layer's scale of the same resolution** (found by
  `resolution`, not by key or position; when the grid layer has none, the error lists its scales). Its voxel
  0 sits at index `voxel_offset − grid voxel_offset` per axis; inside its own extent it returns its stored
  voxels, everywhere else 0, and a part that sticks out of the grid is not reachable. A read wholly outside
  the array's extent costs no request. **How to choose it:** set it on every label, to the URL of its raw:
  a label that is smaller than its raw or starts elsewhere needs it to pair at all (`harness smoke` reports
  `label … does not match raw …` without it), and a label of the raw's size has its offset checked instead of
  assumed. Give the reason in the binding.

## Known limits

- **A volume written with `size` as its stop coordinate.** BossDB's kharris15 `spine/em` says
  `voxel_offset` z 16 and `size` z 81, which is z 16 to 96, but its chunk objects stop at z 81: the last are
  named `…_80-81` where the format names `…_80-96`, and the layer's `provenance` gives `z_stop` 81. The
  snippet reads the format's name first and, when that is 404 and the coordinate `size` falls inside the
  chunk on an axis whose `voxel_offset` is above 0, the name clipped at `size`; that object then holds only
  the voxels up to there. So section z 80 of `spine/em` is read, at the cost of one more 404 for each chunk
  of that last slab. The array keeps the shape `info` states (81 sections): the 16 that were never written
  read as 0, like any missing chunk. The snippet does not correct the shape, because nothing but a listing
  of the bucket, which `io` cannot get, tells such a layer from one whose last chunks are missing.
- **"Not written" and "not annotated" read as 0.** A missing chunk, the part of a grid outside a placed
  label, and background are all 0. The kharris15 volumes are sparse (`spine/em` has chunks for about a
  fifth of its 9000×9000×81 box, and each `anno` layer is annotated in a sub-block of its `em`), so many
  random crops are empty or unlabelled; choosing among them is the harness's content and label filters'
  work, not this reader's.
- **Only `info` (or the directory URL) is in the binding's `urls`.** The harness knows sources from `urls`:
  `crop.json` validators and `harness stage`'s `derived_from` cover the `info` object, while the chunk
  objects and the `grid` layer's `info` are read through `io` (counted, host-checked, validators in
  `io.validators`) but are not prefetched, so an offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`)
  makes an unwritten chunk an error, not 0.
- Each chunk object costs a HEAD and a GET, and a `raw` chunk is fetched and decoded whole even for one row
  (2 to 4 MB brotli-coded for a 512×512×16 uint8 chunk of kharris15).
- Only the first entry of `chunk_sizes` is used. No sharded scales, no `jpeg`, `png`, `compresso`, `jxl`,
  `fpzip`, `kempressed`, `zfpc` or `crackle` encodings, no meshes, skeletons or annotation layers, no
  `segment_properties`.
- One array is one scale: no pyramid.

## Example

`examples/bossdb-kharris15-rat-ca1-neuropil-3dem-ground-truth.yaml`: the three ssTEM volumes of Harris et
al. 2015 on `bossdb-open-data.s3.amazonaws.com` (spine 81×9000×9000, apical 194×8192×8192, oblique
91×8192×8192 as z, y, x; uint8 `raw` chunks of 512×512×16, brotli-coded; 2×2×50 nm), each with its `anno`
layer (uint64 `compressed_segmentation`, blocks of 8×8×8, brotli-coded) bound with `grid` = its `em`. The
spine label is 65 sections on the raw's 81.

Tested on that data with `harness smoke`, `harness describe --binding` and `harness crop --n 4` (4 crops made
from 34 draws: 4 rejected as empty, 26 as unlabelled), then `harness verify` (its only finding is that the
issue's record block has no licence) and `harness preview`. Label outlines overlaid on the EM follow the
membranes in all three volumes, which is what shows that the compressed_segmentation decoding and the x, y,
z order are right. `describe --binding` measures a median of one connected component per label id (20 to 30
ids in a 1024×1024 window of apical), so the labels are bound as instance ids. Section z 80 of `spine/em`
reads through the `…_80-81` objects (mean 121 in a 512×512 window) and the sections after it as 0.

`raw` and `compressed_segmentation` (uint32 and uint64, blocks of 8×8×8 and 4×6×2, blocks of 0, 1, 2, 4, 8,
16 and 32 bits per voxel), each plain, brotli-coded and gzip-coded, several channels, clipped edge chunks,
non-zero voxel offsets, missing chunks, `scale` by position and key, `grid` placements (shifted, sticking
out, no scale of the resolution), the `size`-as-stop names and corrupt or truncated chunks were checked
against layers written by a reference encoder over a local range server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
