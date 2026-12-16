# ome-zarr3-http-zarr2-grid-krokicki-440

Reads one resolution level of an **OME-Zarr 0.5** image, that is NGFF `multiscales` on **Zarr v3** (`zarr.json`),
stored as plain objects under an HTTP(S) URL (a public S3 bucket over https included), and presents it **on the
voxel grid of a level of an OME-Zarr v2 image** (NGFF 0.4 `multiscales` on Zarr v2: `.zattrs`, `.zarray`).

It is for a store that keeps its raw as Zarr v2 and its labels as Zarr v3 crops of that raw, which CellMap's
`jrc_mus-cortex-3` does. Neither kind of reader that was there pairs the two:

- `ome-zarr3-http-krokicki-36` reads the v3 label but ignores translations, so a 200³ crop does not match its
  5910×6395×6351 raw;
- `ome-zarr2-http-grid-krokicki-576` places an array on a v2 grid but reads Zarr v2 only;
- `ome-zarr3-http-grid-cellmap-krokicki-541` reads and places the v3 label, but only on a Zarr v3 grid.

This reader is `ome-zarr3-http-grid-cellmap-krokicki-541` (whose reading of levels, shards, several urls and
CellMap annotations it repeats, with the same params) with two differences:

- **`params.grid` is a level array of a Zarr v2 image**, given as `ome-zarr2-http-grid-krokicki-576` takes its
  url (`…/em/fibsem-int16/s0/.zarray`), so a label's `grid` is the url its raw is bound by. Of the grid only
  `.zarray` (the shape) and the `.zattrs` of the group one directory up (the `multiscales`) are read. A grid
  that is a Zarr v3 node raises, naming `-541`.
- **The array is presented in the order `c z y x`**, whatever order the store keeps its axes in, and placed on
  the grid axis by axis **by name**. That is how `-576` presents the grid's image, so the two pair voxel for
  voxel also when one of them is stored `x y z`.

It never lists the store: chunk keys are computed from the metadata and class images are found by the names the
crop group gives, so it works on a bucket without a directory index.

## What it reads

- **URLs.** Each is an image group (`…/crop1034/cell`) or its metadata object (`…/crop1034/cell/zarr.json`).
  **Prefer the `zarr.json` form in a binding**: it is an object with validators, the directory URL is not (on S3
  it answers 404). One url is one image. Several urls need `grid` and must be alike: the same axes, data type,
  fill value and, on `t` and `c`, length. A URL that is a level array (`…/cell/s1`) raises and names the group
  to bind instead; a Zarr v2 store has no `zarr.json` and raises `FileNotFoundError`. A group without
  `attributes.ome.multiscales` raises and lists the keys it has; a CellMap crop group (`…/crop1034`) raises with
  what its classes offer (below). The first multiscale of a group is the image.
- **Axes.** The multiscale's `axes` name them in storage order: distinct names from `t c z y x` that include `y`
  and `x`. The array is presented in the order `c z y x` (the axes it has), and `read` returns its block in that
  order, so `read({"z": k, "y": rows, "x": cols})` is always rows × columns. The harness has no time axis: a `t`
  axis of length 1 is dropped, a longer one needs `params.t`. A level whose `dimension_names` are the same names
  in another order contradicts the group and raises.
- **Voxel size.** The level's `coordinateTransformations` `scale` (then the multiscale's own, if it has one),
  converted to nm by each spatial axis's `unit` (`angstrom`, `nanometer`, `micrometer`, `millimeter`,
  `centimeter`, `meter`). `None` when a scale is missing or not positive or a spatial axis has no unit from that
  list. With several urls it is the first one's (they all have the grid's scale).
- **Level array.** `zarr_format: 3`, `node_type: array`; `data_type` `bool`, `int8`–`int64`, `uint8`–`uint64` or
  `float16`–`float64`; a `regular` chunk grid; `chunk_key_encoding` `default` or `v2` with separator `/` or `.`;
  `fill_value` a number or boolean, or for floats `"NaN"`, `"Infinity"`, `"-Infinity"` or a hex string of the
  bits; no storage transformers. Anything else raises at open.
- **Codecs.** Either a plain chain, `[transpose …] bytes [blosc | gzip | zstd | crc32c …]` (`bytes` little or big
  endian), or a single `sharding_indexed` whose inner `codecs` are such a chain, with `index_codecs` `[bytes]` or
  `[bytes, crc32c]` and the index at the `end` or the `start`. A `crc32c` checksum is verified, on the shard
  index and on chunks. Any other codec, sharding with other codecs around it, and nested sharding raise at open,
  naming the codec.
- **The grid.** `.zarray` must say `zarr_format: 2` and a shape; its dtype, chunks and compressor are not looked
  at, because its voxels are never read. The array must sit directly inside its image group, whose `.zattrs`
  `multiscales` names it in `datasets[].path` and gives its axes (NGFF 0.4 objects or 0.3 names; a 5D image
  without `axes` is `tczyx`), their units, and the level's `scale` and `translation`.
- **Reads.** `open_array` reads each image group's and its level's `zarr.json`, and the grid's `.zarray` and
  `.zattrs`; nothing more. `read` decodes the chunks under its region that lie inside an image, each whole, as
  the format requires, and keeps up to 256 MiB of decoded chunks per array. An unsharded chunk is one object
  read whole. Of a shard, the index is read once (its last bytes, or its first) and then each inner chunk
  needed, as the byte range the index gives. A chunk or shard object the server answers **404** for, and an
  inner chunk the index marks as missing, were never written and read as `fill_value`; so does everything
  outside the images, at no request. The transposition to `c z y x` is a view of the block that was read.
- **Access.** `plane` when one y-x plane of the presented array lies in at most 64 chunks (inner chunks, when
  sharded) that decode to at most 256 MiB, and the plane itself is at most 256 MiB; otherwise `chunk`. With
  several urls the plane counted is the costliest one: the images that share a z plane count together. The
  example's labels are `plane` (at most 44 inner chunks of 64³ under a plane, which is 6395×6351 uint8): a whole
  plane costs the crops' own chunks and the rest is filled in.

## Params

All optional; a binding gives a reason for each one it sets. None needs `harness describe`: a value that does not
fit raises an error that lists what the images have, and `harness smoke` shows it.

- `grid`: URL of a level array of an OME-Zarr v2 image, as its directory (`…/em/fibsem-int16/s0`) or its
  `.zarray` object; normally the url the raw is bound by. The opened array then has the **grid level's shape on
  the spatial axes** (its own `c` axis, if any, stays). Voxel `i` of an axis lies at `scale · i + translation`
  (the level's `coordinateTransformations`, then the multiscale's, in the order listed; in nm by the axes'
  units), so voxel 0 of each url sits at grid index `(translation − grid translation) / scale`, compared axis by
  axis by name. Inside an image the array returns its stored voxels, everywhere else `fill_value`; a part that
  sticks out of the grid is cut off. Open raises unless each url's level has the grid's spatial axes, the same
  scale (to 1 part in 10⁶) and a shift that is a whole number of voxels (to 10⁻⁴ voxel); when an image lies
  wholly outside the grid; and when two urls overlap on it, naming both with their extents (which of the two a
  voxel is read from is not the reader's to choose).
  **How to choose it:** give the raw's url. If the scales do not fit, the error lists every level of both images
  by index with its path, scale and translation, e.g. `…/crop1034/cell/s0 has scale 2 nanometer, params.grid
  …/em/fibsem-int16/s0 has 4; … levels of …/crop1034/cell (axes zyx, units ['nanometer']): 0: path 's0', scale
  [2.0, 2.0, 2.0], translation [17199.0, 13599.0, 18399.0]; 1: path 's1', scale [4.0, 4.0, 4.0], translation
  [17200.0, 13600.0, 18400.0]; …`: set `level` to the url level with the grid's scale. A finer or coarser level
  is never resampled onto the grid; that would be this reader changing the data. A `grid` that is the image
  group (`…/em/fibsem-int16`) or a level that does not exist raises with the group's levels (`['s0', 's1', …]`).
  Required for several urls. Without `grid` an image opens with its own shape.
- `level`: 0-based index into the multiscale's `datasets` of every url. Default 0, the first listed, which is
  full resolution. To see the levels, bind any index the image cannot have (`level: 99`): the error lists each
  level's path and `coordinateTransformations`.
- `class_name`: the CellMap class every url is the image of, as its group's
  `attributes.cellmap.annotation.class_name` says. Set it on a label bound to per-class images (`class_name: ecs`
  for `…/cropN/ecs`), so that a url of another class, or of `all`, is an error instead of a label under the wrong
  name. **How to choose it:** it is the class of the label's `label_key`, which is also the last part of each
  url's path in a CellMap crop. To see what an image says about itself, bind a name it cannot have
  (`class_name: "?"`): the error gives, per url, `class_name`, annotation type, encoding and the counts of the
  level read and, when that level states none, of the first level, e.g. `…/crop1034/cell/zarr.json
  attributes.cellmap.annotation says class_name 'cell', annotation_type instance_segmentation, encoding absent 0,
  unknown 255 (every other value is an instance id); level 's1' has 8000000 voxels and states no
  complement_counts; level 's0' has 64000000 voxels, complement_counts absent 5578838, unknown 0, which leaves
  58421162 voxels of other values`. For an image without the attribute (`all`, an EM image) it says so and names
  the classes of the crop group above it, if there is one. It changes no value that is read.
- `t`: 0-based timepoint; the array then has no `t` axis. **Required when the image has more than one
  timepoint** (the error says how many there are); an error when the image has no `t` axis.
- `c`: 0-based channel; the array then has no `c` axis. To see the channels, bind an index the image cannot have
  (`c: 999`): the error lists every index with the name the image gives it (`omero.channels[].label`), when
  there is one per channel.

## CellMap annotations

A CellMap ground-truth crop is a Zarr group whose `attributes.cellmap.annotation.class_names` lists its classes.
Each class is an OME-Zarr image `cropN/<class>` of the crop's shape, and `cropN/all` (not in `class_names`) holds
every class in one array of class ids. A class image's group says in `attributes.cellmap.annotation` its
`class_name`, its `annotation_type.type` (`semantic_segmentation` or `instance_segmentation`) and the
`encoding`: for a semantic class `absent` 0, `present` 1, `unknown` 255; for an instance class `absent` 0 and
`unknown` 255, every other value being an instance id. Its first level array (`s0`) adds `complement_counts`:
how many voxels have each encoded value. The coarser levels state none. A class with `absent` equal to the
level's voxel count is empty in that crop, which is common: a crop group names every class its annotators looked
for.

The reader **reports** these and **checks** `class_name`; it does not change values. They decide the class in
`label_key`, the `segmentation_type` (`instance` for `instance_segmentation`; `binary` for a
`semantic_segmentation` without `unknown` voxels) and which classes are worth binding.

**To see what a crop offers**, bind the crop group as the url (`…/crop1034/zarr.json`). The error names each
class with its type, encoding and first-level counts, the empty ones together:

```
… It is a CellMap annotation crop: bind one of its images, …/crop1034/all (every class in one array of class
ids) or …/crop1034/<class>. Of its 58 classes (attributes.cellmap.annotation.class_names), 2 have voxels that are
not absent at their first level: 'ecs': annotation_type semantic_segmentation, encoding absent 0, present 1,
unknown 255; level 's0' has 64000000 voxels, complement_counts absent 58421162, present 5578838, unknown 0, which
leaves 0 voxels of other values. 'cell': annotation_type instance_segmentation, encoding absent 0, unknown 255
(every other value is an instance id); level 's0' has 64000000 voxels, complement_counts absent 5578838, unknown
0, which leaves 58421162 voxels of other values. Absent in every voxel (…): ['golgi_mem', 'golgi_lum', …]
```

This reads two `zarr.json` objects per class, for the first 100 classes, and happens only for this error.

## Known limits

- **Outside a placed crop, "not annotated" reads as background.** With `grid`, labels that cover blocks of their
  raw return `fill_value` (0) on the rest of the raw's grid, and a crop drawn there has an empty label although
  the structures are in the raw. Nothing in the array tells the two apart; the label is valid only inside its
  blocks. `harness crop` finds the blocks because the label is `plane` access. A box that straddles a block's
  edge is labelled on the block's side only.
- **The placement is the metadata's.** It was checked against the voxels of the example only as far as a
  correlation can tell (below: best at no shift, to within one voxel).
- **`unknown` voxels are returned as stored (255).** The encoding is reported, never applied: a class with
  `unknown` voxels has the value 255 in the array, which a `binary` label would count as present and an
  `instance` label as an object. None of the example's class images states one.
- **`complement_counts` are the file's statement,** reported and not counted, and CellMap states them at the
  first level only. For a coarser level (the example binds `s1`) they say what the level was made from, not what
  it holds.
- **Instance ids are per crop.** Several instance crops as one array keep each crop's own ids, so one id in two
  crops is two objects. That is harmless while no box of a crop holds two blocks.
- **The ids of `all` are not named** in the files this snippet reads.
- **The axis names are trusted**, of the images and of the grid.
- **Voxel centre or corner.** NGFF does not say which point of a voxel `translation` names. The placement only
  compares two levels of the same scale, so it holds under either reading as long as both images use the same
  one (CellMap's do: each coarser level's translation moves by half the difference in voxel size, in both
  stores).
- **Only the `zarr.json` objects are in the binding's `urls`.** The levels' `zarr.json`, the chunk and shard
  objects and the grid's `.zarray` and `.zattrs` are read through `io` (counted, host-checked, validators
  recorded) but are not prefetched, so an offline re-stage from the cache cannot reach them.
- **Ranges are fetched in `io`'s 1 MiB blocks**, so a small inner chunk costs up to 1 MiB of the shard around
  it, and the shard index its last (or first) block.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error.
- CRC-32C is computed in Python (no allowed dependency has it in the harness environment): unnoticeable on shard
  indexes, about 0.1 s per MiB on chunks whose codec chain ends in `crc32c`.
- A Zarr v3 grid is not taken (`ome-zarr3-http-grid-cellmap-krokicki-541`), nor a Zarr v2 image as the url
  (`ome-zarr2-http-grid-krokicki-576`). One timepoint per array; no z plane param; one level per array; the
  first multiscale only; no plates or wells. Only `scale` and `translation` transformations are read (`identity`
  is skipped; one given as a `path` leaves the level without a voxel size, and `grid` then raises).

## Example

`examples/figshare-28754702-jrc-mus-cortex-3-fib-sem.yaml`: CellMap `jrc_mus-cortex-3` on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw `em/fibsem-int16/s0`, OME-Zarr 0.4 on Zarr v2: `zyx`
5910×6395×6351 int16, 4 nm, translation 0, read by `ome-zarr2-http-grid-krokicki-576`. Two labels read by this
snippet, each the seven ground-truth crops (crop1033 to crop1037, crop1045, crop1046) as one array, level `s1`
of each (uint8, 4 nm, shards of 64³ inner chunks: bytes, zstd; index bytes, crc32c), with `grid` = the raw's
url:

- `cell` with `class_name: cell` (instance ids);
- `ecs` with `class_name: ecs` (binary: extracellular space).

`s0` of the crops is 2 nm with translations ending in 9 (crop1034: 17199, 13599, 18399), half a 4 nm voxel off
the raw, and is refused; `s1` is 4 nm at 17200, 13600, 18400, raw index (4300, 3400, 4600). Both labels open as
5910×6395×6351, `plane` access, with the crops at raw index (z, y, x) (2300, 4600, 6000), (4300, 3400, 4600),
(150, 900, 3900), (3500, 3900, 2300), (1600, 3400, 800), (200, 3200, 1800) and (1400, 3900, 300). The seven crop
groups name 41 to 61 classes each; only `cell` and `ecs` have a voxel that is not absent, and no class states an
unknown one.

Tested on that data:

- `harness smoke`: ok, raw and both labels 5910×6395×6351, no warnings, 8.8 MB.
- **Values.** Read through each label array, every one of the seven blocks equals what
  `ome-zarr3-http-krokicki-36` returns for that crop's `s1` alone, voxel for voxel, and a shell of 8 voxels
  around it is 0. In every crop `cell` and `ecs` are complementary (crop1034: 7,302,256 + 697,744 = 200³). A
  whole plane outside the crops is 0 at no request; a whole plane at z 1620 holds crop1037's and crop1046's
  planes and nothing else; strided and reversed selections equal the plain ones. Without `grid`, `s0` of
  crop1034 (400³) holds exactly the `absent` voxels its `complement_counts` state (`cell` 5,578,838, `ecs`
  58,421,162).
- **Placement, against the EM** (raw read through `-576`, labels through this reader, 96³ blocks inside
  crop1034, crop1036 and crop1033): the correlation of the EM with the `ecs` mask, with the mask shifted by −8
  to 8 voxels along each axis, is highest at no shift along z in all three crops, and at 0, 0 and −1 along y and
  +1, −1 and −1 along x, where it is flat to 0.001 between neighbouring shifts and falls off on both sides. So
  the labels lie on their structures to within one voxel; the measure does not resolve less.
- `harness crop --n 4` (4 crops, none rejected for content, 84 MB), `harness preview` and `harness verify`
  (PNGs and boxes in order; its one complaint, `crop.json has no licence`, is the issue's record block, which
  states none): the crop at z-plane box y 4548, x 5957 straddles the corner of crop1033, and in its overlay the
  outlines follow the cell membranes of the EM from the block's corner on (row 52, column 43 of the box) and
  there are none outside it.
- The errors quoted above are those of this data; so are a `grid` that is the image group, a level it does not
  have (`s9`), a Zarr v3 image (`…/crop1034/all`) and the raw's `s1` (8 nm against the label's 4), `class_name:
  ecs` on `cell` images and on `all`, `cell` and `ecs` of one crop as one array (they overlap), two urls without
  `grid`, a level array or the raw's `.zarray` as the url. `all` at `level: 2` on the raw's `s1` opens as
  2955×3197×3175 at 8 nm.

Stores written by zarr-python 3.4 and served by a local range server covered what this data does not have: a
grid stored `x y z` under labels stored `z y x`, and a label stored `x y z` on a grid stored `z y x` in
micrometres, both read back equal to the written volumes for boxes, single planes, rows, strided and reversed
slices; a crop that starts before the grid (cut off) and an inner chunk that was never written; unsharded gzip
chunks beside zstd shards; a label stored `y x c z` on a `c z y x` grid, with and without `c`, and a `fill_value`
that is not 0; the grid given as directory, with a trailing slash and as `.zarray`, with NGFF 0.4 axes; a
fractional shift, another scale, an image outside the grid, overlapping urls, a grid without units, a 2D grid,
and a grid whose `multiscales` do not name the array, each refused with the choices listed.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
