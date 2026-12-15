# ome-zarr-http-grid-cellmap-krokicki-447

Reads one resolution level of an **OME-Zarr** image stored as plain objects under an HTTP(S) URL (a public S3
bucket over https included), of **either Zarr version**, optionally on the voxel grid of another such image of
either version, and says what **CellMap annotation** images offer:

- NGFF 0.5 on **Zarr v3**: a group's `zarr.json` with `attributes.ome.multiscales`, level arrays with `zarr.json`;
- NGFF 0.4 (and 0.3) on **Zarr v2**: a group's `.zattrs` with `multiscales`, level arrays with `.zarray`.

It was written for CellMap stores in which the ground-truth crops are Zarr v3 and the EM they were cut from is
Zarr v2 (`jrc_mus-liver`): no earlier snippet places a v3 crop on a v2 grid. It reads everything
`ome-zarr3-http-grid-cellmap-krokicki-541` reads, with the same params and the same result, and supersedes it.
What it adds:

- **Zarr v2 images**, as urls and as `grid`, in any mix with Zarr v3 ones;
- **a url may be a level array** (`…/em/fibsem-uint8/s0/.zarray`), which is then the level read;
- **with `grid` and no `level`, each url is read at its level of the grid's voxel size.** Crops annotated at 4 nm
  and at 8 nm are then one label of an 8 nm raw: the 4 nm crops are read at their own 8 nm level (`s1`). `-541`
  read level 0 and raised when its scale was not the grid's;
- `access` is `plane` up to 256 chunks under a plane (64 in `-541`), so that a label of many crops stays
  searchable by `harness crop`.

What it shares with `-541`:

- `params.grid`: a level that is an offset crop of another image (a label block inside its raw) is presented on
  that image's voxel grid, placed by the `scale` and `translation` both images' `multiscales` give the two
  levels, so the two pair shape for shape;
- **several urls**: crops of one raw that do not overlap are one array on that grid, so that all blocks of one
  annotation are one label of their raw (the harness takes a `label_key` once per raw);
- `params.class_name`, and the errors that say what CellMap class images and crop groups offer (below).

It never lists the store: chunk keys are computed from the metadata and class images are found by the names the
crop group gives, so it works on a bucket without a directory index.

- **URLs.** Each is an image group (`…/crop132/mito`), its metadata object (`…/crop132/mito/zarr.json`,
  `…/em/fibsem-uint8/.zattrs`), or one of its level arrays (`…/s0`, `…/s0/zarr.json`, `…/s0/.zarray`).
  **Prefer the metadata object in a binding**: it is an object with validators and it names the Zarr version; a
  directory URL is not an object (on S3 it answers 404) and costs up to two more requests (`zarr.json`, `.zarray`,
  `.zattrs` are tried in that order). A level array is found in the `multiscales` of the group one directory up,
  which must name it. One url is one image. Several urls need `grid` and must be alike: the same axes, data type,
  fill value and, on `t` and `c`, length; they may differ in Zarr version. A url with no metadata object raises
  `FileNotFoundError` naming the objects looked for. A group without `multiscales` raises and lists the keys it
  has; a CellMap crop group (`…/crop132`) raises with what its classes offer (below). The first multiscale of a
  group is the image.
- **Axes.** The multiscale's `axes`, in storage order: distinct names from `t c z y x` that include `y` and `x`
  (NGFF 0.4 objects with `name` and `unit`, or the bare names of 0.3, which have no unit). The array is presented
  in storage order. The harness has no time axis: a `t` axis of length 1 is dropped, a longer one needs
  `params.t`. A Zarr v3 level whose `dimension_names` are the same names in another order contradicts the group
  and raises; so does a level whose rank is not the number of axes.
- **Voxel size.** The level's `coordinateTransformations` `scale` (then the multiscale's own, if it has one),
  converted to nm by each spatial axis's `unit` (`angstrom`, `nanometer`, `micrometer`, `millimeter`,
  `centimeter`, `meter`). `None` when a scale is missing or not positive or a spatial axis has no unit from that
  list. With several urls it is the first one's (they all have the grid's scale).
- **Zarr v3 level array.** `zarr_format: 3`, `node_type: array`; `data_type` `bool`, `int8`–`int64`,
  `uint8`–`uint64` or `float16`–`float64`; a `regular` chunk grid; `chunk_key_encoding` `default` or `v2` with
  separator `/` or `.`; no storage transformers. Codecs: a plain chain, `[transpose …] bytes [blosc | gzip | zstd
  | crc32c …]` (`bytes` little or big endian), or a single `sharding_indexed` whose inner `codecs` are such a
  chain, with `index_codecs` `[bytes]` or `[bytes, crc32c]` and the index at the `end` or the `start`. A `crc32c`
  checksum is verified, on the shard index and on chunks.
- **Zarr v2 level array.** `zarr_format: 2`; `dtype` a boolean, integer or float type string of either byte order
  (`|u1`, `<u2`, `>f4`); `chunks`; `order` `C` or `F`; `dimension_separator` `.` (the default) or `/`;
  `compressor` `null` or `zstd`, `blosc`, `gzip`, `zlib`; no `filters`; `fill_value` a number, `null` (read as 0)
  or for floats `"NaN"`, `"Infinity"`, `"-Infinity"`.
- Anything else raises at open, naming the codec, compressor or key. Of the `grid` level only the shape and the
  multiscales are read, so its storage may be anything.
- **Reads.** `open_array` reads each image group's metadata object and its level's (`zarr.json`, or `.zarray`),
  and the grid's two, nothing more. `read` decodes the chunks under its region that lie inside an image, each
  whole, as the format requires, and keeps up to 256 MiB of decoded chunks per array. An unsharded chunk is one
  object read whole. Of a shard, the index is read once (its last bytes, or its first) and then each inner chunk
  needed, as the byte range the index gives. A chunk or shard object the server answers **404** for, and an inner
  chunk the index marks as missing, were never written and read as `fill_value`; so does everything outside the
  images, at no request.
- **Access.** `plane` when one y-x plane of the presented array lies in at most 256 chunks (inner chunks, when
  sharded) that decode to at most 256 MiB, and the plane itself is at most 256 MiB; otherwise `chunk`. With
  several urls the plane counted is the costliest one: the images that share a z plane count together. The
  example's label (13 crops of at most 375×375 in 64³ inner chunks, 68 under the costliest plane) is `plane`, also
  on the EM's 12728×12747 plane: a whole plane then costs the crops' own chunks and the rest is filled in. The EM
  level itself (128³ chunks, 10,000 a plane) is `chunk`.

## CellMap annotations

A CellMap ground-truth crop is a Zarr group whose attributes (`attributes` of its `zarr.json`, or its `.zattrs`)
name its classes in `cellmap.annotation.class_names`. Each class is an OME-Zarr image `cropN/<class>` of the
crop's shape, and `cropN/all` (not in `class_names`) holds every class in one array of class ids. A class
image's group says in `cellmap.annotation`:

- `class_name`: the class (`mito`, `er`, `nuc`, …);
- `annotation_type.type`: `semantic_segmentation` or `instance_segmentation`;
- `annotation_type.encoding`: which stored value means what. For a semantic class `absent` 0, `present` 1,
  `unknown` 255; for an instance class `absent` 0 and `unknown` 255, every other value being an instance id.

Each level array of a class image repeats this and adds `complement_counts`: how many of its voxels have each
encoded value. A class with `absent` equal to the level's voxel count is empty in that crop, which is common. Not
every class in `class_names` has an image, either.

The reader **reports** these and **checks** `class_name`; it does not change values. A binding's author needs
them for three decisions, none of which the array itself shows:

| what the files say | what it decides in the binding |
| --- | --- |
| `class_name` | the class in `label_key`, and `params.class_name` |
| `annotation_type.type`, `encoding` | `segmentation_type`: `instance` for `instance_segmentation`; for `semantic_segmentation` `binary` when no voxel is `unknown` (the values are then 0 and 1) |
| `complement_counts` | whether the class holds anything in this crop (`absent` < voxels), and whether it has `unknown` voxels (255), which are returned as stored |

**To see what a crop offers**, bind the crop group as the url (`…/crop132/zarr.json`). The error of
`harness smoke` names each class with its type, encoding and counts, the empty ones together and those without
an image at the end:

```
… It is a CellMap annotation crop: bind one of its images, …/crop132/all (every class in one array of class ids)
or …/crop132/<class>. Of its 65 classes (cellmap.annotation.class_names), 30 have voxels that are not absent at
their first level: 'mito_mem': annotation_type semantic_segmentation, encoding absent 0, present 1, unknown 255;
level 's0' has 8000000 voxels, complement_counts absent 7759572, present 240428, unknown 0, which leaves 0 voxels
of other values. … 'mito': annotation_type instance_segmentation, encoding absent 0, unknown 255 (every other
value is an instance id); level 's0' has 8000000 voxels, complement_counts absent 7405675, unknown 0, which
leaves 594325 voxels of other values. … Absent in every voxel (complement_counts.absent is the level's voxel
count; …): […]. Not read as a class image (no metadata object with cellmap.annotation and multiscales): […]
```

This reads two objects per class of a Zarr v3 crop (the class image's `zarr.json` and its first level's; three
of a Zarr v2 crop, whose level keeps its attributes in a `.zattrs` of its own), for the first 100 classes, and
happens only for this error.

## Params

All optional; a binding gives a reason for each one it sets. None needs `harness describe`: a value that does not
fit raises an error that lists what the images have, and `harness smoke` shows it.

- `grid`: URL of another OME-Zarr image, normally the raw the label pairs with, of either Zarr version whatever
  the urls are. Its group or the group's metadata object means its first level (full resolution); the URL of one
  of its level arrays (`…/em/fibsem-uint8/s1`, `…/s1/.zarray`, `…/s1/zarr.json`) means that level. The opened
  array then has the **grid level's shape on the spatial axes** (its own `c` axis, if any, stays). Voxel `i` of an
  axis lies at `scale · i + translation` (the level's `coordinateTransformations`, then the multiscale's, in the
  order listed; in nm by the axes' units), so voxel 0 of each url sits at grid index
  `(translation − grid translation) / scale`. Inside an image the array returns its stored voxels, everywhere
  else `fill_value`; a part that sticks out of the grid is cut off. Open raises unless each url's level has the
  grid's spatial axes, the same scale (to 1 part in 10⁶) and a shift that is a whole number of voxels (to 10⁻⁴
  voxel); when an image lies wholly outside the grid; and when two urls overlap on it, naming both with their
  extents (which of the two a voxel is read from is not the reader's to choose: bind them in separate entries or
  leave one out).
  **How to choose it:** give the raw's url, the same one the raw entry has, when the raw is read at its first
  level; the urls are then read at their level of that scale. An image that has no level of the grid's scale
  raises, and the error lists every level of both images by index with its path, scale and translation, e.g.
  `…/crop177/mito/s0 has scale 16 nanometer, params.grid …/em/fibsem-uint8/s0 has 8; … levels of …/crop177/mito
  (axes zyx, units ['nanometer']): 0: path 's0', scale [16.0, 16.0, 16.0], translation [6404.0, 3204.0, 3204.0];
  1: path 's1', scale [32.0, …`: leave that image out, or name the grid's level array of the urls' scale (and read
  the raw at that level too). A finer or coarser level is never resampled onto the grid; that would be this
  reader changing the data. Use `grid` also for a label that already has its raw's shape, so the placement is
  checked instead of assumed.
- `level`: 0-based index into the multiscale's `datasets` of every url. Without it a level-array url is that
  level, and an image group is read at its first level (full resolution) or, with `grid`, at its first level of
  the grid's scale. Set it to read another level than that. It is an error with a url that is a level array. To
  see the levels, bind any index the image cannot have (`level: 99`): the error lists each level's path and
  `coordinateTransformations`.
- `class_name`: the CellMap class every url is the image of, as its group's `cellmap.annotation.class_name`
  says. Set it on a label bound to per-class images (`class_name: mito` for `…/cropN/mito`), so that a url of
  another class, or of `all`, is an error instead of a label under the wrong name. **How to choose it:** it is
  the class of the label's `label_key`, which is also the last part of each url's path in a CellMap crop. To see
  what an image says about itself, bind a name it cannot have (`class_name: "?"`): the error gives, per url,
  `class_name`, annotation type, encoding and the counts of the level read, e.g. `…/crop132/mito/zarr.json
  cellmap.annotation says class_name 'mito', annotation_type instance_segmentation, encoding absent 0, unknown
  255 (every other value is an instance id); level 's0' has 8000000 voxels, complement_counts absent 7405675,
  unknown 0, which leaves 594325 voxels of other values`. For an image without the attribute (`all`, an EM image)
  it says so and names the classes of the crop group above it, if there is one. Leave it out for `all` and for
  images that are not CellMap annotations. It changes no value that is read.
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
  access (it searches the whole label plane of the z it drew, which costs the crops' chunks on that plane and
  nothing elsewhere); the crops in between are drawn anywhere in the raw. A box that straddles a block's edge is
  labelled on the block's side only.
- **A coarser level of a label is the file's.** A crop annotated at 4 nm and placed on an 8 nm grid is read at
  its stored 8 nm level, which whoever wrote the store made from the annotation; the reader does not resample and
  does not know how it was made. In the example the `s1` of an instance image holds the same ids as its `s0` on
  an eighth of the voxels (below), which is what a label-preserving reduction gives.
- **`unknown` voxels are returned as stored (255).** The encoding is reported, never applied: a class whose
  `complement_counts` state `unknown` voxels has the value 255 in the array, which a `binary` label would count
  as present and an `instance` label as an object. The counts in the errors above say whether there are any; no
  image of the example has one. `ome-zarr3-http-grid-cellmap-krokicki-502` maps them, for Zarr v3 grids.
- **`complement_counts` are the file's statement.** They are reported, not counted, and only said in errors. In
  the example they equal the voxels read (below).
- **Instance ids are per crop.** Several instance crops as one array keep each crop's own ids, so one id in two
  crops is two objects. That is harmless while no box of a crop holds two blocks.
- **The ids of `all` are not named** in the files this snippet reads.
- **A crop group is recognised by `class_names`,** and its class images by those names. Class images that the
  list leaves out are not looked for (the store is never listed), and only the first 100 names are looked at.
- **Axes stay in storage order.** An image stored `x y z` is presented `xyz`; it is placed on a grid by axis
  name, but its planes are not turned. `ome-zarr2-http-grid-krokicki-576` presents a Zarr v2 image as `c z y x`.
- **Voxel centre or corner.** NGFF does not say which point of a voxel `translation` names. The placement only
  compares two levels of the same scale, so it holds under either reading as long as both images use the same
  one (CellMap's do: each coarser level's translation moves by half the difference in voxel size).
- **Only the urls' own objects are in the binding's `urls`.** The levels' metadata, the chunk and shard objects
  and the `grid` image are read through `io` (counted, host-checked, validators recorded) but are not prefetched,
  so an offline re-stage from the cache cannot reach them.
- **Ranges are fetched in `io`'s 1 MiB blocks**, so a small inner chunk costs up to 1 MiB of the shard around
  it, and the shard index its last (or first) block.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error, and a Zarr v2
  url without its metadata object's name a refusal instead of the next object tried.
- CRC-32C is computed in Python (no allowed dependency has it in the harness environment): unnoticeable on shard
  indexes and compressed label chunks, about 0.1 s per MiB on chunks whose codec chain ends in `crc32c`.
- Zarr v2: no filters, no `lz4`, `bz2` or `lzma` compressors, no structured, string or object types; NGFF 0.1 and
  0.2 images (no `axes` in the multiscale) are not read; a Zarr v2 group is found by its `.zattrs` (`.zgroup`
  alone does not make an image) and consolidated metadata (`.zmetadata`) is not used.
- One timepoint per array; no z plane param; one level per array; the first multiscale only; no `labels/` group
  discovery, no plates or wells; no variable-length or complex data types; no `lz4`/`bz2`/`lzma` codecs outside
  blosc; no partial shard index reads. Only `scale` and `translation` transformations are read (`identity` is
  skipped; one given as a `path` leaves the level without a voxel size, and `grid` then raises). A Zarr v3 group
  that keeps `multiscales` outside `attributes.ome` is not read.

## Example

`examples/jrc-mus-liver-cosem-fib-sem-organelles.yaml`: CellMap `jrc_mus-liver` on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw `em/fibsem-uint8` (Zarr v2, NGFF 0.4), level `s0`: `zyx`
8932×12728×12747 uint8, 8 nm, zstd chunks of 128³. One label, `manual_gt-mitochondria-instance`: the `mito`
image of 13 ground-truth crops (Zarr v3, NGFF 0.5, uint8, 192³ shards of 64³ inner chunks with bytes, zstd,
crc32c) as one array with `grid` = the raw and `class_name: mito`. crop132, 135, 136 and 137 are annotated at 8 nm
and read at `s0`; crop124, 125, 131, 133, 138, 143, 144, 145 and 150 are annotated at 4 nm and read at `s1`
(8 nm). It opens as 8932×12728×12747, `plane` access, with crop132 at raw index (4443, 5716, 3322), the index
the issue computed. The binding's `reasons` say why the other 27 of the bucket's 40 crops are left out (no `mito`
image, an empty one, a 16 nm crop, and two annotations of one block). All 40 crops are Zarr v3; the record's "16
of the 40" did not hold when the crops' metadata objects were read.

Tested on that data:

- `harness smoke`: ok, raw and label 8932×12728×12747, no warnings, 355 kB.
- Read through the label array, the block of crop132 equals zarr-python's read of `crop132/mito/s0` voxel for
  voxel (2 instance ids, 7,405,675 absent voxels, the count its `complement_counts` state); the blocks of
  crop124, crop133 and crop145 equal zarr-python's read of their `s1`. crop145's `s1` holds the ids 1 to 9 of its
  `s0` on 4,190,433 voxels, an eighth of the 33,506,885 of `s0` to 0.05 %. A shell of 8 voxels around crop132's
  block is 0, a whole plane outside the blocks is 0, and a whole plane through crop132 holds that crop's plane
  and nothing else.
- The raw's 100³ block at crop132's origin equals zarr-python's read of the eight `.zarray` chunks under it
  (values 30–177, inside the record's 3–197), from every url form: `…/fibsem-uint8/.zattrs`, the bare group,
  `…/s0/.zarray` and the bare `…/s0`.
- crop177 (16 nm) opens on the grid `…/em/fibsem-uint8/s1/.zarray` at index (400, 200, 200) of 4466×6364×6373.
- `harness crop --n 4` (4 crops, none rejected for content, 52 MB), `harness verify` (4 of 4 ok, with a
  licence added to the test record: the issue's record block has none) and `harness preview`: both crops aimed at
  an annotation landed in crop145 (z 2244 and 2310, read at its `s1`), and in their overlays the outlines follow
  the mitochondria of the EM, with a straight edge where the annotated block ends.
- The errors quoted above are those of this data: a crop group as url, `class_name: er` on a `mito` image,
  `class_name: mito` on `all` and on the EM, crop177 on the 8 nm grid, crop157 with crop183 (they overlap),
  `level: 99`, `level` with a level-array url, a url that does not exist.

Stores written by zarr-python 3.4 and served by the harness's test range server covered the rest: raws and
CellMap crops written as Zarr v2 and as Zarr v3, read in every url form, at both levels and with stepped and
reversed slices; Zarr v2 arrays with blosc, gzip, zlib, zstd and no compressor, separator `.` and `/`, order `F`,
a big-endian `>u2` type and a chunk that was never written; labels of each version on grids of each version, the
grid given as group, metadata object and level array; a v2 and a v3 crop together as one array; a 4 nm crop read
at its 8 nm level by the grid's scale, at a level set by `level`, and refused with the levels of both images
where it has none; the `class_name` errors with the counts of a v2 level's `.zattrs`; a crop group of each
version with an empty class and a class without an image. On the Zarr v3 stores the arrays (axes, shape, type,
voxel size, access, every voxel) and the requests made are those of `ome-zarr3-http-grid-cellmap-krokicki-541`
for the same urls and params, and the same binding errors raise in both.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it).
