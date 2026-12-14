# ome-zarr2-http-grid-i365

Reads one resolution level of an OME-Zarr v2 image or label stored as plain objects under an HTTP(S) URL
(public `s3://` included), and knows where the level lies: the NGFF `multiscales` of its group give each level a
`scale` and a `translation`. With `params.grid` an array is presented on the voxel grid of another level array,
so that a ground-truth block that covers a small part of its raw pairs with it shape for shape. It never lists
the store. Written for CellMap / OpenOrganelle stores (`janelia-cosem-datasets`), where every ground-truth crop
is such a block and its position is stated nowhere else.

- **URL.** Exactly one: a level array's directory (`…/crop355/mito/s0`) or its `.zarray` object
  (`…/crop355/mito/s0/.zarray`). **Prefer the `.zarray` form in a binding**: it is an object with validators,
  the directory URL is not (404 on S3). The group is the directory directly above the array, and its `.zattrs`
  `multiscales` must list the array's directory name as a dataset `path`. A URL that is a group, or a path the
  multiscales does not list, raises an error that names the group's level arrays.
- **Axes.** From the multiscale's `axes` (NGFF 0.4 objects or 0.3 names), in storage order: distinct letters of
  `c z y x` with `y` and `x` among them. A `t` axis of length 1 is dropped; a longer one raises (use
  `ome-zarr2-http`, which reads one timepoint).
- **Voxel size and position.** The level's `coordinateTransformations` applied in the order listed (`scale`,
  `translation`), then the multiscale's own, converted to nm by each spatial axis's `unit` (`angstrom`,
  `nanometer`, `micrometer`, `millimeter`, `centimeter`, `meter`). The scale is `voxel_size_nm`; the translation
  is the position of voxel 0 (a missing translation is 0). Both are `None` when a scale is missing or not
  positive or a spatial axis has no unit from that list; such an array still opens, but cannot take or be a
  `grid`.
- **`.zarray`.** `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array reports the
  native one), `order` `C` or `F`, no `filters`, `compressor` `null`, `zstd`, `blosc`, `zlib` or `gzip`,
  `dimension_separator` `/` or `.`. Anything else raises at open, naming what was found.
- **Access.** `chunk`; `plane` only for an array without `grid` whose chunks each span a whole yx plane.
  `open_array` reads the array's `.zarray` and `.zattrs`, its group's `.zattrs`, and with `grid` the other
  array's `.zarray` and group `.zattrs`; no chunk. `read` fetches the chunk objects under the part of its
  region that lies inside the stored array, each whole, and decodes them; up to 128 MiB of decoded chunks are
  kept per array. A region wholly outside the stored array costs no request. A 200×200 patch of a 64³-chunked
  label costs 16 chunk objects, the same patch of the 128³-chunked EM at most 9.
- **Missing chunks.** A chunk object the server answers **404** for was never written and reads as
  `fill_value` (`null` reads as 0), as in Zarr. Only 404 means that; any other status raises.

## Params

Both optional. Give a reason in the binding for each one set.

### `grid`

URL of another level array, in either URL form. The opened array is **presented on that array's voxel grid**:
along z, y and x it has that array's shape (a `c` axis of its own stays), its voxel 0 sits at index

    (translation − grid translation) / scale        per spatial axis, both from the groups' multiscales

and every voxel outside its own extent reads as `fill_value`. A part that sticks out of the grid is not
reachable. Nothing is resampled and nothing is rounded:

- **The two voxel sizes must be equal** (to one part in a million). An array is only placed on a level of its
  own voxel size.
- **The shift must be a whole number of voxels** (to a thousandth of a voxel). The translations are taken as
  each multiscales states them for the level bound, which in these stores is the centre of voxel 0: a level
  downsampled by 2ᵏ carries a centre shift of (2ᵏ − 1)/2 of the full-resolution voxel (EM `s2`: 32 nm voxels,
  translation 12 nm). **No half-voxel correction is applied or assumed.** Two levels that were both made this
  way and share a grid differ by whole voxels with the shifts included (crop355 `s0` on EM `s2`:
  (352012 − 12) / 32 = 11000); two that do not share a grid come out at a fraction and are refused (crop355
  `s2` on EM `s4`, both 128 nm: x 462.5).
- The two must overlap.

When the pair does not fit, the error lists **the voxel size of every level of both groups and every pair of
levels that does lie on one grid** (`s1 on s0`), so the binding is corrected from the error alone.

**How to choose it.** There are two ways to pair a ground-truth block with its raw, and both use the same
param:

1. **Raw under the block (what the example binds):** `grid` on the **raw**, with the URL of the label level.
   The raw is presented as the part of it that lies under the block, with the block's shape; the label needs
   no `grid`, and further labels of the same crop take `grid` = the first label, so that their placement is
   checked instead of assumed. Bind one raw entry per crop. Every crop the harness draws then lies inside
   the annotated block. Use this when the block is a small part of the raw and the rest of the raw was not
   annotated, as in CellMap crops: on the whole raw the label would read 0 outside the block, which the
   file's encoding defines as *absent*, where in fact nothing was looked at, and a random crop would almost
   never hold an annotation (crop355 is one voxel in 53000 of EM `s2`).
2. **Label on the whole raw:** `grid` on the **label**, with the URL of its raw level. The label takes the
   raw's shape and reads `fill_value` outside its block. Use this when the label covers most of its raw, or
   when unannotated really means background.

Either way the label level and the raw level must have the same voxel size. A crop annotated finer than the
raw's finest level (the 4 nm crops over an 8 nm EM `s0`) has no raw on its `s0` grid: bind the label's own
coarser level of the raw's voxel size (`…/crop333/mito/s1`, 8 nm, with EM `s0`). That level was downsampled by
whoever wrote the store; this snippet does not make it.

### `unknown`

A CellMap annotation states what its values mean in `.zattrs` `cellmap.annotation`: `class_name`, and
`annotation_type` with a `type` (`instance_segmentation`: values are object ids; `semantic_segmentation`:
`present` 1) and an `encoding` of reserved values, `absent` 0 and **`unknown` 255: voxels that were not
annotated. 255 is not an object id and not a class.** The level array's own `.zattrs` add `complement_counts`,
the number of voxels holding each reserved value; a level without attributes of its own (the downsampled
`s1`…) takes the `annotation_type` of its group, which has no counts.

- When the encoding has an `unknown` value and the level's `complement_counts` say **`unknown: 0`**, nothing
  has to be decided and the param is left out (crop355 `mito/s0` and `perox/s0`).
- Otherwise (the counts say there are such voxels, or do not say) **open raises until the binding sets
  `unknown`**, and the error states the class name, the annotation type, the encoding and the counts:
  - `absent`: those voxels read as the encoding's `absent` value (0), so they are not drawn as an object;
  - `keep`: they read as stored (255).
- **How to choose it:** bind without it; the error says whether it is needed. To see what an array states
  without needing it, bind `unknown: "?"`: any value other than the two raises the same description. `absent`
  is the choice for a label the harness encodes as objects or classes; give `keep` only when 255 is to be
  told from background downstream. The description's `type` is also where the binding's
  `segmentation_type` comes from (`instance_segmentation` → `instance`).
- On an array whose attributes reserve no `unknown` value (a raw, a crop's `all` array), setting it is an
  error.

Only the array's own values are mapped; voxels outside a placed block read as `fill_value` in either case.

## Known limits

- **"Absent", "not annotated" and "outside the block" all read as 0** once `unknown` is `absent` and a label
  is placed on a larger grid. Bind the raw under the block (way 1 above) to keep crops inside what was
  annotated.
- **One raw entry per crop.** With way 1 a binding lists the same EM level once for each ground-truth crop,
  each with that crop's labels. Classes that were not annotated in a crop have no array there; which classes a
  crop has is in the crop group's `.zattrs` (`cellmap.annotation.class_names`), which this snippet does not
  read, since it cannot list a store.
- **A block smaller than 256 pixels is cropped whole** by the harness (200×200 for crop355).
- **Only `.zarray` is in the binding's `urls`.** The `.zattrs` documents, the chunk objects and the `grid`
  array are read through `io` (counted, host-checked, validators recorded) but are not prefetched, so an
  offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error, and a level
  without `.zattrs` too.
- Each chunk object costs a HEAD and a GET and is read whole, even for one row.
- Zarr v2 only (no `zarr.json`, shards or consolidated metadata), no filters, no `lz4`/`bz2`/`lzma`
  compressors outside blosc, one level per array, no time series, and the group must be the array's parent
  directory. Rotations, affines and axis permutations between the two groups are not read: only scale and
  translation.
- The id-to-class map of a crop's `all` array is not stated in the store, so `all` reads as plain numbers.

## Example

`examples/figshare-24135486-jrc-mus-liver-zon-2-fib-sem.yaml`: mouse liver FIB-SEM `jrc_mus-liver-zon-2` on
`janelia-cosem-datasets.s3.amazonaws.com`. The raw is EM level `s2` (`zyx` 13334×4866×6562 uint8, zstd chunks of
128³, 32 nm, translation 12 nm) with `grid` = `crop355/mito/s0`, which presents the 200³ voxels from index
z 11000, y 2600, x 1850. The labels are `crop355/mito/s0` (the grid itself, no params) and `crop355/perox/s0`
(`grid` = the mito level, shift 0): 200³ uint8, zstd chunks of 64³, 32 nm, instance ids.

Tested on that data:

- `harness smoke`: ok, raw and both labels 200×200×200.
- `harness crop --n 4`: 4 crops of 200×200 from 4 draws, none rejected; `harness verify` finds only that the
  issue's record block has no licence; `harness preview` shows the mito outlines on the mitochondria (cristae
  inside each outline) and the perox outlines on the small dense bodies beside them, on every plane looked at.
- Read whole, `mito/s0` has 37 ids over 1 009 412 voxels and 6 990 588 zeros, `perox/s0` 34 ids over 42 245
  voxels and 7 957 755 zeros: the zero counts are exactly the files' `complement_counts.absent`, and no voxel
  is 255, as `unknown: 0` says. `harness describe --binding` measures a median of 1 connected component per
  id on four of five planes of mito (1.5 on the fifth) and on every labelled plane of perox.
- The other direction, the issue's test read: raw EM `s2` without params and both labels with `grid` = the EM
  `s2` URL. `harness smoke` is ok with all three at 13334×4866×6562; the placed label equals the block at
  z 11000…11199, y 2600…2799, x 1850…2049 on the planes compared, is 0 on the planes before and after and in
  a 400×400 window around it, and a read outside it fetches nothing.
- The 4 nm crops: `crop333/mito/s0` (4 nm) on EM `s0` (8 nm) is refused with the levels of both groups and
  `s1 on s0` as the pair that fits; `crop333/mito/s1` asks for `unknown` (no counts on `s1`) and with it opens
  on EM `s0` (shift z 25460, y 10945, x 13200); EM `s0` with `grid` = that level reads the 200³ under it.
  Read through the multiscales, all 11 crops at 32 nm lie whole voxels from EM `s2` with their `s0`, and all
  8 crops at 4 nm (333, 340–342, 368–370, 376) lie whole voxels from EM `s0` with their `s1`.

Other chunkings, `.` keys, `F` order, big-endian, blosc, zlib, gzip, uncompressed and missing chunks, a `c`
axis, a `t` axis of length 1, units, multiscale-level transformations, blocks sticking out of the grid in both
directions, the refusals (other voxel size, half-voxel shift, no overlap, no unit, other axes) and every
`unknown` case (counts 0, counts above 0, no counts, `absent`, `keep`, `?`, semantic encoding, no encoding)
were checked against arrays written over a local range server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
