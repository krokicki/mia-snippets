# ome-zarr3-http-grid-cellmap-krokicki-541

Reads one resolution level of an **OME-Zarr 0.5** image, that is NGFF `multiscales` on **Zarr v3** (`zarr.json`),
stored as plain objects under an HTTP(S) URL (a public S3 bucket over https included), optionally on the voxel
grid of another such image, and says what **CellMap annotation** images offer.

It reads everything `ome-zarr3-http-grid-krokicki-319` reads, in the same way and with the same params, and
supersedes it. What it adds is about CellMap ground-truth crops (`…/labels/groundtruth/cropN`), whose group holds
one image per class (`cropN/<class>`) next to `cropN/all`:

- `params.class_name` has the reader check that every url is the image of that class
  (`attributes.cellmap.annotation.class_name`), so that the class a `label_key` names is the one the files hold;
- the error of a `class_name` that does not fit says, per url, what the image's annotation offers: its
  `class_name`, annotation type, `encoding` (the values of `absent`, `present`, `unknown`) and the level's
  `complement_counts`;
- the error of a url that is a **crop group** says the same for every class of the crop, so that one
  `harness smoke` shows which of its some 40 class images hold anything.

What it shares with `-319`:

- `params.grid`: a level that is an offset crop of another image (a label block inside its raw) is presented on
  that image's voxel grid, placed by the `scale` and `translation` both images' `multiscales` give the two
  levels, so the two pair shape for shape;
- **several urls**: crops of one raw that do not overlap are one array on that grid, so that all blocks of one
  annotation are one label of their raw (the harness takes a `label_key` once per raw).

It never lists the store: chunk keys are computed from the metadata and class images are found by the names the
crop group gives, so it works on a bucket without a directory index.

- **URLs.** Each is an image group (`…/crop1139/all`) or its metadata object (`…/crop1139/all/zarr.json`).
  **Prefer the `zarr.json` form in a binding**: it is an object with validators, the directory URL is not (on S3
  it answers 404). One url is one image. Several urls need `grid` and must be alike: the same axes, data type,
  fill value and, on `t` and `c`, length. A URL that is a level array (`…/all/s0`) raises and names the group to
  bind instead; a Zarr v2 store (`.zattrs`, `.zarray`) has no `zarr.json` and raises `FileNotFoundError`. A group
  without `attributes.ome.multiscales` raises and lists the keys it has; a CellMap crop group (`…/crop1139`)
  raises with what its classes offer (below). The first multiscale of a group is the image.
- **Axes.** The multiscale's `axes`, in storage order: distinct names from `t c z y x` that include `y` and `x`.
  The harness has no time axis: a `t` axis of length 1 is dropped, a longer one needs `params.t`. A level whose
  `dimension_names` are the same names in another order contradicts the group and raises.
- **Voxel size.** The level's `coordinateTransformations` `scale` (then the multiscale's own, if it has one),
  converted to nm by each spatial axis's `unit` (`angstrom`, `nanometer`, `micrometer`, `millimeter`,
  `centimeter`, `meter`). `None` when a scale is missing or not positive or a spatial axis has no unit from that
  list. With several urls it is the first one's (they all have the grid's scale).
- **Level array.** `zarr_format: 3`, `node_type: array`; `data_type` `bool`, `int8`–`int64`, `uint8`–`uint64` or
  `float16`–`float64`; a `regular` chunk grid; `chunk_key_encoding` `default` or `v2` with separator `/` or `.`;
  `fill_value` a number or boolean, or for floats `"NaN"`, `"Infinity"`, `"-Infinity"` or a hex string of the
  bits; no storage transformers (an empty list is none). Anything else raises at open. Of the `grid` level only
  the shape and the multiscales are read, so its storage may be anything.
- **Codecs.** Either a plain chain, `[transpose …] bytes [blosc | gzip | zstd | crc32c …]` (`bytes` little or big
  endian), or a single `sharding_indexed` whose inner `codecs` are such a chain, with `index_codecs` `[bytes]` or
  `[bytes, crc32c]` and the index at the `end` or the `start`. A `crc32c` checksum is verified, on the shard
  index and on chunks. Any other codec, sharding with other codecs around it, and nested sharding raise at open,
  naming the codec.
- **Reads.** `open_array` reads each image group's and its level's `zarr.json` (and the grid's two), nothing
  more: the annotation attributes are in those same documents. `read` decodes the chunks under its region that
  lie inside an image, each whole, as the format requires, and keeps up to 256 MiB of decoded chunks per array.
  An unsharded chunk is one object read whole. Of a shard, the index is read once (its last bytes, or its first)
  and then each inner chunk needed, as the byte range the index gives. A chunk or shard object the server answers
  **404** for, and an inner chunk the index marks as missing, were never written and read as `fill_value`; so
  does everything outside the images, at no request.
- **Access.** `plane` when one y-x plane of the presented array lies in at most 64 chunks (inner chunks, when
  sharded) that decode to at most 256 MiB, and the plane itself is at most 256 MiB; otherwise `chunk`. With
  several urls the plane counted is the costliest one: the images that share a z plane count together. The
  example's crops (at most 400×400 in 64³ inner chunks, 49 a plane) are `plane`, also on the EM's 7423×15592
  plane: a whole plane then costs the crops' own chunks and the rest is filled in. The EM level itself is
  `chunk`.

## CellMap annotations

A CellMap ground-truth crop is a Zarr group whose `attributes.cellmap.annotation.class_names` lists its classes.
Each class is an OME-Zarr image `cropN/<class>` of the crop's shape, and `cropN/all` (not in `class_names`) holds
every class in one array of class ids. A class image's group says in `attributes.cellmap.annotation`:

- `class_name`: the class (`ecs`, `cell`, `mito`, …);
- `annotation_type.type`: `semantic_segmentation` or `instance_segmentation`;
- `annotation_type.encoding`: which stored value means what. For a semantic class `absent` 0, `present` 1,
  `unknown` 255; for an instance class `absent` 0 and `unknown` 255, every other value being an instance id.

Each level array of a class image repeats this and adds `complement_counts`: how many of its voxels have each
encoded value. A class with `absent` equal to the level's voxel count is empty in that crop, which is common: a
crop group names every class its annotators looked for.

The reader **reports** these and **checks** `class_name`; it does not change values. A binding's author needs
them for three decisions, none of which the array itself shows:

| what the files say | what it decides in the binding |
| --- | --- |
| `class_name` | the class in `label_key`, and `params.class_name` |
| `annotation_type.type`, `encoding` | `segmentation_type`: `instance` for `instance_segmentation`; for `semantic_segmentation` `binary` when no voxel is `unknown` (the values are then 0 and 1) |
| `complement_counts` | whether the class holds anything in this crop (`absent` < voxels), and whether it has `unknown` voxels (255), which are returned as stored |

`cropN/all` has no `cellmap.annotation`, and the files this reader sees do not name its ids. Its ids can be
matched to classes by their counts: in the example's crop1139, `all` holds id 1 on 18,642,220 voxels and id 60 on
8,357,780, the counts `ecs` states as `present` and `cell` leaves as not `absent`.

**To see what a crop offers**, bind the crop group as the url (`…/crop1140/zarr.json`). The error of
`harness smoke` names each class with its type, encoding and counts, the empty ones together:

```
… It is a CellMap annotation crop: bind one of its images, …/crop1140/all (every class in one array of class
ids) or …/crop1140/<class>. Of its 53 classes (attributes.cellmap.annotation.class_names), 2 have voxels that are
not absent at their first level: 'ecs': annotation_type semantic_segmentation, encoding absent 0, present 1,
unknown 255; level 's0' has 24500000 voxels, complement_counts absent 20896028, present 3603972, unknown 0, which
leaves 0 voxels of other values. 'cell': annotation_type instance_segmentation, encoding absent 0, unknown 255
(every other value is an instance id); level 's0' has 24500000 voxels, complement_counts absent 3603972, unknown
0, which leaves 20896028 voxels of other values. Absent in every voxel (complement_counts.absent is the level's
voxel count; annotation_type semantic_segmentation, encoding absent 0, present 1, unknown 255; level 's0'):
['golgi_mem', 'golgi_lum', …]. Absent in every voxel (…; annotation_type instance_segmentation, …): ['nuc', …]
```

This reads two `zarr.json` objects per class (the class image's and its first level's; 53 classes took 9 s and
0.3 MB), for the first 100 classes, and happens only for this error. A class whose image has no `zarr.json` with
`cellmap.annotation` and `multiscales` is named at the end as not read.

## Params

All optional; a binding gives a reason for each one it sets. None needs `harness describe`: a value that does not
fit raises an error that lists what the images have, and `harness smoke` shows it.

- `grid`: URL of another OME-Zarr 0.5 image, normally the raw the label pairs with. Its group or the group's
  `zarr.json` means its first level (full resolution); the URL of one of its level arrays (`…/em/fibsem-uint16/s1`
  or `…/s1/zarr.json`) means that level. The opened array then has the **grid level's shape on the spatial
  axes** (its own `c` axis, if any, stays). Voxel `i` of an axis lies at `scale · i + translation` (the level's
  `coordinateTransformations`, then the multiscale's, in the order listed; in nm by the axes' units), so voxel 0
  of each url sits at grid index `(translation − grid translation) / scale`. Inside an image the array returns
  its stored voxels, everywhere else `fill_value`; a part that sticks out of the grid (a crop starting at z < 0)
  is cut off. Open raises unless each url's level has the grid's spatial axes, the same scale (to 1 part in 10⁶)
  and a shift that is a whole number of voxels (to 10⁻⁴ voxel); when an image lies wholly outside the grid; and
  when two urls overlap on it, naming both with their extents (which of the two a voxel is read from is not the
  reader's to choose: bind them in separate entries or leave one out).
  **How to choose it:** give the raw's group url, the same one the raw entry has, when the raw is read at its
  first level. If the scales do not fit, the error lists every level of both images by index with its path,
  scale and translation, e.g. `… has scale 16 nanometer, params.grid … has 8; … levels of …/crop1139/all …: 0:
  path 's0', scale [8.0, 8.0, 8.0], translation [29600.0, 44000.0, 30000.0]; 1: path 's1', scale [16.0, …`: set
  `level` to the url level with the grid's scale, or name the grid's level array with the urls' scale. A finer
  or coarser level is never resampled onto the grid; that would be this reader changing the data. Use `grid`
  also for a label that already has its raw's shape, so the placement is checked instead of assumed.
- `level`: 0-based index into the multiscale's `datasets` of every url. Default 0, the first listed, which is
  full resolution. To see the levels, bind any index the image cannot have (`level: 99`): the error lists each
  level's path and `coordinateTransformations`.
- `class_name`: the CellMap class every url is the image of, as its group's
  `attributes.cellmap.annotation.class_name` says. Set it on a label bound to per-class images (`class_name: ecs`
  for `…/cropN/ecs`), so that a url of another class, or of `all`, is an error instead of a label under the wrong
  name. **How to choose it:** it is the class of the label's `label_key`, which is also the last part of each
  url's path in a CellMap crop. To see what an image says about itself, bind a name it cannot have
  (`class_name: "?"`): the error gives, per url, `class_name`, annotation type, encoding and the counts of the
  level read (`level`), e.g. `…/crop1139/ecs/zarr.json attributes.cellmap.annotation says class_name 'ecs',
  annotation_type semantic_segmentation, encoding absent 0, present 1, unknown 255; level 's0' has 27000000
  voxels, complement_counts absent 8357780, present 18642220, unknown 0, which leaves 0 voxels of other values`.
  For an image without the attribute (`all`, an EM image) it says so and names the classes of the crop group
  above it, if there is one. Leave it out for `all` and for images that are not CellMap annotations. It changes
  no value that is read.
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
- **`unknown` voxels are returned as stored (255).** The encoding is reported, never applied: a class whose
  `complement_counts` state `unknown` voxels has the value 255 in the array, which a `binary` label would count
  as present and an `instance` label as an object. The counts in the errors above say whether there are any;
  none of the example's class images has one, so this was not met on real data. A reader that maps them is
  another snippet.
- **`complement_counts` are the file's statement.** They are reported, not counted, and only said in errors. In
  the example they equal the voxels read (below).
- **Instance ids are per crop.** Several instance crops as one array keep each crop's own ids, so one id in two
  crops is two objects. That is harmless while no box of a crop holds two blocks.
- **The ids of `all` are not named** in the files this snippet reads (see above for matching them by counts).
- **A crop group is recognised by `class_names`,** and its class images by those names. Class images that the
  list leaves out are not looked for (the store is never listed), and only the first 100 names are looked at.
- **Voxel centre or corner.** NGFF does not say which point of a voxel `translation` names. The placement only
  compares two levels of the same scale, so it holds under either reading as long as both images use the same
  one (CellMap's do: each coarser level's translation moves by half the difference in voxel size).
- **Only the `zarr.json` objects are in the binding's `urls`.** The levels' `zarr.json`, the chunk and shard
  objects and the `grid` image are read through `io` (counted, host-checked, validators recorded) but are not
  prefetched, so an offline re-stage from the cache cannot reach them.
- **Ranges are fetched in `io`'s 1 MiB blocks**, so a small inner chunk costs up to 1 MiB of the shard around
  it, and the shard index its last (or first) block.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error.
- CRC-32C is computed in Python (no allowed dependency has it in the harness environment): unnoticeable on shard
  indexes and compressed label chunks, about 0.1 s per MiB on chunks whose codec chain ends in `crc32c` (the
  example's EM: a 256×256 patch of 64³ uint16 inner chunks takes about 1.5 s with its requests).
- One timepoint per array; no z plane param; one level per array; the first multiscale only; no `labels/` group
  discovery, no plates or wells; no variable-length or complex data types; no `lz4`/`bz2`/`lzma` codecs outside
  blosc; no partial shard index reads. Only `scale` and `translation` transformations are read (`identity` is
  skipped; one given as a `path` leaves the level without a voxel size, and `grid` then raises).
- OME-Zarr 0.4 and earlier (Zarr v2) are not read; nor is a Zarr v3 group that keeps `multiscales` outside
  `attributes.ome`.

## Example

`examples/jrc-mus-cortex-4-cellmap-fib-sem-organelles.yaml`: CellMap `jrc_mus-cortex-4` on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw `em/fibsem-uint16`, level `s0`: `zyx` 12842×7423×15592 uint16,
8 nm, 1024³ shards of 64³ inner chunks (bytes, zstd, crc32c; index bytes, crc32c). Three labels, each the five
ground-truth crops crop1139 to crop1143 as one array with `grid` = the raw's group, level `s0` of each (uint8,
8 nm, shards of 64³ inner chunks):

- `all` (semantic class ids), the label of the issue's draft binding;
- `ecs` with `class_name: ecs` (binary: extracellular space);
- `cell` with `class_name: cell` (instance ids).

Each opens as 12842×7423×15592, `plane` access, with the crops at raw index (3700, 5500, 3750),
(3350, 4500, 9900), (4700, 3750, 4950), (9650, 3200, 6400) and (6000, 5100, 8300). The five crop groups name 32
to 53 classes each; bound as urls, they showed that only `ecs` and `cell` have a voxel that is not absent and
that no class has an unknown one, which is why these two are the per-class labels.

Tested on that data:

- `harness smoke`: ok, raw and the three labels 12842×7423×15592, no warnings (81 kB; its patch at the volume's
  origin lies outside the crops and in a part of the EM that was never written).
- Read through the label arrays, the blocks of crop1139 (300³) and crop1142 (100×400×400) of `all`, `ecs` and
  `cell` each equal zarr-python's read of that image's own shards voxel for voxel: crop1139 `all` holds the ids 1
  and 60 on the record's 18,642,220 and 8,357,780 voxels, `ecs` 0 and 1 on the counts its `complement_counts`
  state, `cell` 69 instance ids with the stated 18,642,220 absent voxels. A shell of 8 voxels around each block
  is 0, a whole plane outside the blocks is 0 at no request, and a whole plane through crop1139 holds that crop's
  plane and nothing else.
- The raw's 64³ block at crop1139's origin has the record's range 34006–35579 and median 35123.
- `harness crop --n 4` (4 crops, none rejected for content, 76 MB), `harness verify` (4 of 4 ok, with a licence
  added to the test record: the issue's record block has none) and `harness preview`: both crops aimed at an
  annotation landed in crop1143 (z 6025 and 6198), and in their overlays the outlines follow the cell membranes
  of the EM, in the part of the box that lies inside the block.
- The errors quoted above are those of this data: a crop group as url, `class_name: mito` on `ecs` and `cell`
  images, `class_name: ecs` on `all`.

Stores written by zarr-python 3.4 and served by a local range server covered the rest: two crops of `all`,
`ecs` and `cell` images on a grid, read with and without `class_name` and equal to what
`ome-zarr3-http-grid-krokicki-319` returns for the same urls, with the same requests at open; the grid given as
group, `zarr.json` and level array; a coarser level on the grid's `s1`; unsharded gzip chunks beside zstd shards;
`class_name` errors for several urls, for the level read, for a level without `complement_counts` and for an
image without the attribute, with and without a crop group above it; a crop group with an empty semantic and an
empty instance class, a class whose image is missing, 130 class names (100 looked at) and attributes that are not
what CellMap writes (a class name that is a number, counts that are text).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it).
