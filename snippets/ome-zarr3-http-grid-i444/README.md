# ome-zarr3-http-grid-i444

Reads one resolution level of an **OME-Zarr 0.5** image, that is NGFF `multiscales` on **Zarr v3** (`zarr.json`),
stored as plain objects under an HTTP(S) URL (a public S3 bucket over https included), and can present it on the
voxel grid of another OME-Zarr image. It does what `ome-zarr3-http-grid-krokicki-319` does, with two differences
that a dataset whose raw and labels were written at different times needs:

- **`params.grid` may be on Zarr v2 or v3.** The grid, normally the raw a label pairs with, is an OME-Zarr 0.5
  image on Zarr v3 or an OME-Zarr 0.4 image on Zarr v2 (`.zattrs`, `.zarray`). Only its multiscales and the
  level's shape are read, never its voxels, so Zarr v3 label crops are placed on a Zarr v2 raw.
- **With `grid`, each url is read at its level of the grid's voxel size.** Crops annotated on a finer grid than
  their raw (4 nm blocks of an 8 nm volume) keep the finer level first and the raw's as a later one; crops
  annotated at the raw's voxel size have it first. One `level` index cannot name both, so without `level` the
  level is chosen per url by scale.

As before, **several urls** (crops of one raw that do not overlap) are one array on the grid, so all blocks of one
annotation are one label of their raw (the harness takes a `label_key` once per raw). The store is never listed:
chunk keys are computed from the metadata.

- **URLs.** Each is an image group (`…/crop132/all`) or its metadata object (`…/crop132/all/zarr.json`).
  **Prefer the `zarr.json` form in a binding**: it is an object with validators, the directory URL is not (on S3
  it answers 404). One url is one image. Several urls need `grid` and must be alike: the same axes, data type,
  fill value and, on `t` and `c`, length. A URL that is a level array (`…/all/s0`) raises and names the group to
  bind instead; a Zarr v2 store has no `zarr.json` and raises `FileNotFoundError` (this snippet takes Zarr v2 as
  `grid` only). A group without `attributes.ome.multiscales` raises and lists the keys it has; for a CellMap
  annotation crop group (`…/crop132`) it lists the class names, each an image group next to `all`. The first
  multiscale of a group is the image.
- **Axes.** The multiscale's `axes`, in storage order: distinct names from `t c z y x` that include `y` and `x`.
  The harness has no time axis: a `t` axis of length 1 is dropped, a longer one needs `params.t`. A level whose
  `dimension_names` are the same names in another order contradicts the group and raises.
- **Voxel size.** The level's `coordinateTransformations` `scale` (then the multiscale's own, if it has one),
  converted to nm by each spatial axis's `unit` (`angstrom`, `nanometer`, `micrometer`, `millimeter`,
  `centimeter`, `meter`). `None` when a scale is missing or not positive or a spatial axis has no unit from that
  list. With several urls it is the first one's (with `grid` they all have the grid's).
- **Level array.** `zarr_format: 3`, `node_type: array`; `data_type` `bool`, `int8`–`int64`, `uint8`–`uint64` or
  `float16`–`float64`; a `regular` chunk grid; `chunk_key_encoding` `default` or `v2` with separator `/` or `.`;
  `fill_value` a number or boolean, or for floats `"NaN"`, `"Infinity"`, `"-Infinity"` or a hex string of the
  bits; no storage transformers. Anything else raises at open.
- **Codecs.** Either a plain chain, `[transpose …] bytes [blosc | gzip | zstd | crc32c …]` (`bytes` little or big
  endian), or a single `sharding_indexed` whose inner `codecs` are such a chain, with `index_codecs` `[bytes]` or
  `[bytes, crc32c]` and the index at the `end` or the `start`. A `crc32c` checksum is verified, on the shard
  index and on chunks. Any other codec, sharding with other codecs around it, and nested sharding raise at open,
  naming the codec.
- **Reads.** `open_array` reads each image group's `zarr.json` and its chosen level's, and the grid's two
  documents (a Zarr v3 grid: the group's and the level's `zarr.json`; a Zarr v2 grid: the group's `.zattrs` and
  the level's `.zarray`). `read` decodes the chunks under its region that lie inside an image, each whole, as the
  format requires, and keeps up to 256 MiB of decoded chunks per array. An unsharded chunk is one object read
  whole. Of a shard, the index is read once (its last bytes, or its first) and then each inner chunk needed, as
  the byte range the index gives. A chunk or shard object the server answers **404** for, and an inner chunk the
  index marks as missing, were never written and read as `fill_value`; so does everything outside the images, at
  no request.
- **Access.** `plane` when one y-x plane of the presented array lies in at most 256 chunks (inner chunks, when
  sharded) that decode to at most 256 MiB, and the plane itself is at most 256 MiB; otherwise `chunk`. With
  several urls the plane counted is the costliest one: the images that share a z plane count together. The
  example's label is `plane`: its costliest plane crosses 4 crops in 83 inner chunks (21 MB decoded), and a whole
  plane costs those chunks and the rest is filled in. (`ome-zarr3-http-grid-krokicki-319` draws the line at 64
  chunks, which that plane passes; as `chunk` the harness would test only the box it drew for an annotation and
  find none in blocks that are 10⁻⁵ of the volume.)

## Params

All optional; a binding gives a reason for each one it sets. None needs `harness describe`: a value that does not
fit raises an error that lists what the images have, and `harness smoke` shows it.

- `grid`: URL of another OME-Zarr image, normally the raw the label pairs with. What it may be:

  | the grid is | Zarr v3 (OME-Zarr 0.5) | Zarr v2 (OME-Zarr 0.4) |
  |---|---|---|
  | one level array | `<image>/s1` or `<image>/s1/zarr.json` | `<image>/s1` or `<image>/s1/.zarray` |
  | the image's first level | `<image>` or `<image>/zarr.json` | `<image>`, `<image>/.zattrs` or `<image>/.zgroup` |

  A URL that names no document is tried as a Zarr v3 node (`zarr.json`), then as a Zarr v2 array (`.zarray`),
  then as a Zarr v2 group (`.zattrs`); when none exists the error lists the three it asked for. A Zarr v2 level
  array is placed by the `multiscales` in the `.zattrs` of the directory above it, which must name it as a level
  and give `axes` (OME-Zarr 0.3 states no units, so nothing with units is placed on such a grid).
  The opened array has the **grid level's shape on the spatial axes** (its own `c` axis, if any, stays). Voxel
  `i` of an axis lies at `scale · i + translation` (the level's `coordinateTransformations`, then the
  multiscale's, in the order listed; in nm by the axes' units), so voxel 0 of each url sits at grid index
  `(translation − grid translation) / scale`. Inside an image the array returns its stored voxels, everywhere
  else `fill_value`; a part that sticks out of the grid is cut off. Open raises unless each url's level has the
  grid's spatial axes, the same scale (to 1 part in 10⁶) and a shift that is a whole number of voxels (to 10⁻⁴
  voxel); when an image lies wholly outside the grid; and when urls overlap on it.
  **How to choose it:** give the URL of the level array the raw entry reads (for a raw bound as
  `…/em/fibsem-uint8/s0/.zarray`, `…/em/fibsem-uint8/s0`), and list every crop as a url. Then read the error:
  - *"N of the M urls have no level with the voxel size of params.grid …"* lists each such url with all its
    levels (`0: path 's0', scale [16.0, 16.0, 16.0], translation […]; …`) and the grid image's levels. Leave
    those urls out, or bind them in an entry of their own on the grid level they fit, with the raw read at that
    level. A finer or coarser level is never resampled onto the grid; that would be this reader changing the
    data.
  - *"N of the M urls overlap on params.grid …, in K groups"* lists each group of urls that share voxels, with
    the grid indices each covers (`…/crop157/all/s1 (zyx 8655..8754 x 4775..4874 x 3000..3099), …`). Keep the
    urls of each group that do not overlap each other (one, when they all do): which of several annotations of
    one block a voxel comes from is not the reader's to choose.

  Use `grid` also for a label that already has its raw's shape, so the placement is checked instead of assumed.
- `level`: 0-based index into the multiscale's `datasets`, the same for every url. Without it: with `grid`, each
  url's first level that has the grid's voxel size; without `grid`, 0, the first listed, which is full
  resolution. Set it only to read a level other than those. To see the levels, bind any index the image cannot
  have (`level: 99`): the error lists each level's path, scale and translation.
- `t`: 0-based timepoint; the array then has no `t` axis. **Required when the image has more than one
  timepoint** (the error says how many there are); an error when the image has no `t` axis.
- `c`: 0-based channel; the array then has no `c` axis. To see the channels, bind an index the image cannot have
  (`c: 999`): the error lists every index with the name the image gives it (`omero.channels[].label`), when
  there is one per channel.

## Known limits

- **Outside a placed crop, "not annotated" reads as background.** With `grid`, labels that cover blocks of their
  raw return `fill_value` (0) on the rest of the raw's grid, and a crop drawn there has an empty label although
  the structures are in the raw. Nothing in the array tells the two apart; the label is valid only inside its
  blocks. `harness crop` aims every other crop at an annotation and finds them here because the label is `plane`
  access (it searches the whole label plane of the z it drew); the crops in between are drawn anywhere in the
  raw. A box that straddles a block's edge is labelled on the block's side only.
- **A crop annotated finer than the grid is read at the reduced level its store holds.** The 8 nm level of a
  crop annotated at 4 nm is the pyramid level the crop's author wrote, not the annotation itself; how it was
  reduced is not stated in the files. In the two crops of the example read at both levels (crop124, crop145) it
  holds the same class ids as the 4 nm level and equals every second voxel of it on 97 to 98 % of the voxels.
- **Voxel centre or corner.** NGFF does not say which point of a voxel `translation` names. The placement only
  compares two levels of the same scale, so it holds under either reading as long as both images use the same
  one (CellMap's do: each coarser level's translation moves by half the difference in voxel size, in the Zarr v2
  EM and in the Zarr v3 crops alike).
- **CellMap encodings are not interpreted.** The class ids of an `all` array and the per-class arrays'
  `cellmap.annotation` attributes are not read; values come back as stored. The id-to-name map of `all` is not
  in the files this snippet reads.
- **Only the `zarr.json` objects are in the binding's `urls`.** The levels' `zarr.json`, the chunk and shard
  objects and the `grid` image's documents are read through `io` (counted, host-checked, validators recorded)
  but are not prefetched, so an offline re-stage from the cache cannot reach them.
- **Ranges are fetched in `io`'s 1 MiB blocks**, so a small inner chunk costs up to 1 MiB of the shard around
  it, and the shard index its last (or first) block.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error, and a `grid` URL
  that names no document an error at the first document tried.
- CRC-32C is computed in Python (no allowed dependency has it in the harness environment): unnoticeable on shard
  indexes and compressed label chunks, about 0.1 s per MiB on chunks whose codec chain ends in `crc32c`.
- One timepoint per array; no z plane param; one level per url; the first multiscale only; no `labels/` group
  discovery, no plates or wells; no variable-length or complex data types; no `lz4`/`bz2`/`lzma` codecs outside
  blosc; no partial shard index reads. Only `scale` and `translation` transformations are read (`identity` is
  skipped; one given as a `path` leaves the level without a voxel size, and `grid` then raises).
- The urls' own voxels are read from Zarr v3 only; a Zarr v2 image is a grid here and nothing else. A Zarr v3
  group that keeps `multiscales` outside `attributes.ome`, and a Zarr v2 group that keeps them anywhere but the
  top of `.zattrs`, are not read.

## Example

`examples/jrc-mus-liver-cosem-fib-sem-organelles.yaml`: CellMap `jrc_mus-liver` on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw `em/fibsem-uint8/s0` through `ome-zarr2-http-grid-i365`:
OME-Zarr 0.4 on Zarr v2, `zyx` 8932×12728×12747 uint8, 8 nm, translation 0. Label: 32 ground-truth crops
`labels/groundtruth/crop*/all` (OME-Zarr 0.5 on Zarr v3, uint8 semantic class ids, shards of 64³ inner chunks
with bytes, zstd, crc32c) as one label with `grid` = the raw's `s0`. Nine of them are annotated at 8 nm and read
at `s0`; 23 are annotated at 4 nm, lie 0.75 voxel off the raw's grid at `s0` and are read at `s1`, 8 nm, a whole
number of voxels from the raw's origin. It opens as 8932×12728×12747, 8 nm, `plane` access, with crop132 at raw
index (4443, 5716, 3322), as the record gives it.

Of the bucket's 40 crop groups, 8 are not bound, and the snippet's errors are what named them: crop177 has 16 nm
and coarser levels only; crop183, crop416, crop546, crop548, crop417, crop547 and crop549 are second annotations
of the blocks of crop157, crop171 and crop172 (read whole, 85 to 93 % of their voxels equal the first one's).

Tested on that data with `harness smoke` (0.4 MB fetched), `harness crop --n 4` (4 crops, none rejected for
content, 57 MB) and `harness preview`. Read through the label array with a shell of 8 voxels around them, the
blocks of crop132 (`s0`), crop131 and crop145 (both `s1`) each equal zarr-python's read of that level's own
shards voxel for voxel, and the shells are 0; crop132 has the record's 18 ids. A plane outside the crops reads 0
at no request; the plane z 4500, whole, cost 1.3 MB. Both crops aimed at an annotation landed in one (crop132 at
z 4481, crop1120 at z 3095), and in their overlays and in one drawn for crop124 (a 4 nm crop read at `s1`) the
outlines follow the membranes of the EM, in the part of the box that lies inside the block.

Stores written by zarr-python 3.4 and served by a local range server covered the rest: crops annotated at 8 and at
4 nm together on a grid given in each form of the table above, with and without a trailing slash (the Zarr v2 and
v3 grids' chunks and the crops' unused levels never requested); a coarser grid level; a grid in micrometres;
`level` set for every url, with the scale error that lists both images' levels and the half-voxel error; crops
across and outside the grid's edge; the access rule; and the errors for urls without a level of the grid's scale,
overlapping urls in groups, a grid that is no document, a Zarr v2 array under a group without multiscales or
without `.zattrs`, multiscales without axes or without units, an array the multiscales do not name, a Zarr v2 store
or a level array as url, and several urls without `grid`. What this snippet shares with `ome-zarr3-http-grid-
krokicki-319` (codecs, shards, `t` and `c`) is that snippet's code unchanged.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
