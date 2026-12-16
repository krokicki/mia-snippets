# ome-zarr2-http-grid-i632

Reads one resolution level of an OME-Zarr v2 image or label stored as plain objects under an HTTP(S) URL
(public `s3://` included), and knows where the level lies: the NGFF `multiscales` of its group give each level a
`scale` and a `translation`. With `params.grid` an array is presented on the voxel grid of another level array,
so that a label pairs with its raw shape for shape. It never lists the store. Written for CellMap /
OpenOrganelle stores (`janelia-cosem-datasets`).

It supersedes `ome-zarr2-http-grid-i402` and reads every array as that one does. What it adds: **`grid` also
takes a level whose voxel size differs from the array's by a whole factor per axis**, and two levels whose
translations are a fraction of a voxel apart. It was written for `jrc_hela-h89-1`, whose nucleus label is
anisotropic (`s0`: z 32, y 64, x 64 nm; every level z half of y/x) over an isotropic EM (8, 16, 32, 64 … nm), so
that no level of the label has the voxel size of any EM level, and whose label and EM translations are 2 to 3 nm
apart. Stored values are copied one voxel at a time and never averaged or interpolated, so label ids come
through as they are.

- **URL.** Exactly one: a level array's directory (`…/nuc/s0`) or its `.zarray` object (`…/nuc/s0/.zarray`).
  **Prefer the `.zarray` form in a binding**: it is an object with validators, the directory URL is not (404 on
  S3). The group is the directory directly above the array, and its `.zattrs` `multiscales` must list the
  array's directory name as a dataset `path`. A URL that is a group, or a path the multiscales does not list,
  raises an error that names the group's level arrays.
- **Axes.** From the multiscale's `axes` (NGFF 0.4 objects or 0.3 names), in storage order: distinct letters of
  `c z y x` with `y` and `x` among them. A `t` axis of length 1 is dropped; a longer one raises (use
  `ome-zarr2-http`, which reads one timepoint).
- **Voxel size and position.** The level's `coordinateTransformations` applied in the order listed (`scale`,
  `translation`), then the multiscale's own, converted to nm by each spatial axis's `unit` (`angstrom`,
  `nanometer`, `micrometer`, `millimeter`, `centimeter`, `meter`). The scale is the voxel size; the translation
  is the position of the centre of voxel 0 (a missing translation is 0), so voxel i spans
  translation + (i − ½) · scale to translation + (i + ½) · scale. Both are `None` when a scale is missing or not
  positive or a spatial axis has no unit from that list; such an array still opens, but cannot take or be a
  `grid`. `voxel_size_nm` is the array's own scale, and **with `grid` the grid's**.
- **`.zarray`.** `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array reports the
  native one), `order` `C` or `F`, no `filters`, `compressor` `null`, `zstd`, `blosc`, `zlib` or `gzip`,
  `dimension_separator` `/` or `.`. Anything else raises at open, naming what was found.
- **Access.** `chunk`; `plane` only for an array without `grid` whose chunks each span a whole yx plane.
  `open_array` reads the array's `.zarray` and `.zattrs`, its group's `.zattrs`, and with `grid` the other
  array's `.zarray` and group `.zattrs`; for a CellMap class array without counts of its own, also the
  `.zattrs` and `.zarray` of the group's first level (`empty`); no chunk. `read` works out which stored voxel
  each voxel of its region reads and fetches **only the chunk objects that hold one of them**, each whole, and
  decodes them; up to 128 MiB of decoded chunks are kept per array. A region wholly outside the stored array
  costs no request. Where one stored plane in k is read, a chunk that holds only planes that are not read is
  not fetched.
- **Missing chunks.** A chunk object the server answers **404** for was never written and reads as
  `fill_value` (`null` reads as 0), as in Zarr. Only 404 means that; any other status raises.

## Params

All optional. Give a reason in the binding for each one set. None needs any tool but this snippet's errors.

### `grid`

URL of another level array, in either URL form. The opened array is **presented on that array's voxel grid**:
along z, y and x it has that array's shape and voxel size (a `c` axis of its own stays). The rule, per axis and
from both groups' multiscales alone:

> **A voxel of the grid reads the one stored voxel whose extent holds the grid voxel's centre.** A centre that
> lies on the face between two stored voxels (to a thousandth of a stored voxel) reads the lower one. A centre
> outside the stored array reads `fill_value` (0 with `values`).

In numbers: grid voxel g is centred at T + g · S (the grid level's translation and scale); it reads stored
index ⌈(T + g · S − (t − s/2)) / s⌉ − 1 with the array's own translation t and scale s, which is the floor of
that quotient except on a face. A part of the array that no grid voxel's centre reaches is not read.

- **The two voxel sizes must differ by a whole factor along every axis** (1 included, to one part in a
  million; the factor may differ between axes and go either way):
  - *equal sizes*: one stored voxel per grid voxel, as `ome-zarr2-http-grid-i402` places it;
  - *stored voxel k grid voxels long*: each stored voxel is read on k grid voxels (a label pixel shown on
    2 × 2 raw pixels). No stored voxel is lost;
  - *grid voxel k stored voxels long*: **one stored voxel in k is read, the one at the grid voxel's centre,
    and the other k − 1 are not read at all**. For odd k that is the middle one. For even k the centre is at
    the face between the two middle ones, and the translations decide the side: the lower one when the centre
    is on the face or below it, the upper one when above.

  Any other ratio (z 32 nm on a grid of 48) raises: reading it would take some stored voxels once and others
  twice.
- **The voxel faces of the two must lie within a quarter of the larger of the two voxels of each other**
  (measured from a face of the coarser lattice to the nearest face of the finer). Two levels made from the
  same full-resolution volume nest: their faces coincide, or miss by a few nm when the two groups state their
  translations differently, as here (3 and 2 nm). Two levels of equal voxel size that lie half a voxel apart
  (the case `ome-zarr2-http-grid-i402` names: a crop's `s2` on EM `s4`, both 128 nm, x 462.5 voxels apart) are
  on different lattices and are refused, as before. With a factor of 2 or more the misfit can never pass the quarter, and what is read is
  displaced by at most half the finer voxel.
- The two must overlap.

When a pair does not fit, the error lists **the voxel size of every level of both groups and every pair of
levels that can be read on one grid, with its factors** (`s0 on s3 (z 2:1, y 1:1, x 1:1)`: along z two voxels
of the array in one of the grid's), so the binding is corrected from the error alone. To see the list without
a failing pair in hand, bind `grid` to a level of the other group and read the error, or choose from the two
groups' `.zattrs`.

**How to choose it.**

1. **Label on its raw:** `grid` on the **label**, with the URL of the raw level. The label takes the raw's
   shape and reads `fill_value` outside its own extent. Use it when the label covers most of its raw, or when
   no level of the label has a raw level's voxel size. **Which raw level**: prefer one of the label's own voxel
   size along the axes of the crop plane (y and x), so that label pixels and raw pixels are the same pixels;
   a raw level finer than the label shows each label voxel as a block of k raw voxels, and one coarser than
   the label drops k − 1 label voxels in k.
2. **Raw under a block (CellMap ground-truth crops):** `grid` on the **raw**, with the URL of the label level
   of the raw's own voxel size. The raw is presented as the part of it that lies under the block, so every crop
   lies where something was annotated; further labels of the same crop take `grid` = the first label, so that
   their placement is checked. **Give a raw a `grid` of its own voxel size only**: this snippet copies voxels
   and does not average, so a raw read on a coarser grid would be every k-th voxel, not a downsampled image.
   The store's own coarser level is the downsampled one.

### What a grid voxel reads in `jrc_hela-h89-1`

Label `nuc/s0`: scale z 32, y 64, x 64 nm, translation z 15, y 30, x 30 nm, `zyx` 1544 × 125 × 781; label plane
i spans z −1 + 32 i to 31 + 32 i nm, label pixel i spans y (x) −2 + 64 i to 62 + 64 i. Every EM level's first
voxel starts at −4 nm. The faces are 3 nm (z) and 2 nm (y, x) apart on every level, less than an EM `s0` voxel.

| `grid` | EM voxel, shape | factors (label : EM) | EM index j reads label z | y, x |
|---|---|---|---|---|
| `em/fibsem-uint16/s0` | 8 nm, 6178 × 1000 × 6250 | z 1:4, y 1:8, x 1:8 | ⌊j/4⌋ | ⌊j/8⌋ |
| `…/s1` | 16 nm, 3089 × 500 × 3125 | z 1:2, y 1:4, x 1:4 | ⌊j/2⌋ | ⌊j/4⌋ |
| `…/s2` | 32 nm, 1544 × 250 × 1562 | z 1:1, y 1:2, x 1:2 | j | ⌊j/2⌋ |
| **`…/s3`** (the example) | 64 nm, 772 × 125 × 781 | z 2:1, y 1:1, x 1:1 | **2j** (2j + 1 is not read) | j |
| `…/s4` | 128 nm, 386 × 62 × 390 | z 4:1, y 2:1, x 2:1 | 4j + 1 | 2j |
| `…/s5` | 256 nm, 193 × 31 × 195 | z 8:1, y 4:1, x 4:1 | 8j + 3 | 4j + 1 |

On `s3`: EM plane j is centred at 28 + 64 j nm and spans −4 + 64 j to 60 + 64 j; label planes 2j and 2j + 1 span
−1 + 64 j to 31 + 64 j and 31 + 64 j to 63 + 64 j. The centre lies in plane 2j, 3 nm below the face, and plane
2j is also the one that shares most of the EM plane's extent (32 of 64 nm, against 29 for 2j + 1). In y and x the
centre 28 + 64 j lies in label pixel j. On `s0` the last two EM planes (6176, 6177) lie past the label's last
plane and read 0.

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

The choice applies to everything `read` returns: a `fill_value` that is the unknown value (an unwritten chunk, the
grid outside a placed block) reads as absent too with `absent`.

### `values`

A list of whole numbers: the stored values that together are one class. The array then reads **1 where the
stored value is one of them and 0 everywhere else**, in its stored integer type, which is the encoding CellMap's
own semantic class arrays have (`absent` 0, `present` 1). Voxels outside a placed block read 0; a chunk that was
never written holds `fill_value`, which is mapped like any stored value. Bind the result with
`segmentation_type: binary`: class ids are not object ids, and this snippet makes no objects from them.

It is for a block's array of class ids, `cropN/all`, when a class has no array of its own in that block or its
own array is stated empty while `all` holds it (see `empty`).

- **How to choose it.** The store does not say which value of `all` is which class, and this snippet does not
  assume a table. Take the values from the dataset: in a block where the class has an array of its own, the
  voxels of `all` holding the class's values are the nonzero voxels of that array (`jrc_sum159-4`: 3 and 4 against
  `mito`, in ten blocks). Say in the binding which blocks were compared.
- **What the array offers.** Anything that is not a list of distinct whole numbers the array's type can hold
  (bind `values: "?"`) raises an error that lists the type's range, **the values the coarsest level of the group
  holds with their voxel counts** (that level is read whole, at most 16 MiB; a value on few voxels of a finer
  level may be missing from it), the class names of the block (`cropN/.zattrs`
  `cellmap.annotation.class_names`) and how the values of a class are found. This is the one case in which
  `open_array` reads voxels, and only to fail.
- A value that the level bound does not hold reads as an empty label without an error: look at the error's list,
  or at `harness describe --binding`, before trusting one.
- Not together with `unknown` or `empty` (every voxel not named reads 0, so neither has anything to decide), and
  not on a float or bool array.

### `empty`

A CellMap class array counts its voxels by reserved value in `.zattrs` `complement_counts`. When those counts
give **every voxel as absent** (or unknown), the store itself states that the label is 0 everywhere. The counts
are the level's own, or, for a level without attributes (`s1`…), those of the group's first level, which the
others were made from.

Such an array **opens only with `empty: keep`**; without it the error states the class, the counts and the
level they come from, and names the block's `all` array. It is not allowed on any other array.

- **Why it is asked.** An empty class array is right where the block was annotated for the class and holds none
  of it (`jrc_sum159-4` crop187: `all` is annotated on every voxel and holds no mitochondrion value). The store
  writes the same array for a class that the block's `all` array does hold: `crop211/mito` states 512 000 000
  absent voxels of 512 000 000, and `crop211/all` marks the mitochondria of the block with 3 and 4. Bound as it
  is, that array puts an empty mito label over every mitochondrion, and a crop reviewer cannot tell it from a
  reader that lost the label.
- **How to choose it.** Open the block's `all` array with `values: "?"` and look at the raw. If `all` holds the
  class's values, bind `all` with `values` and leave the class array out. If `all` is annotated where the class
  could be (no 0 there, or the class's region is another class) and holds none of its values, set `empty: keep`.
  Give what was compared as the reason.
- Only a wholly empty array is asked about. An array that states some voxels of its class is read as it is,
  and whether it marks all of them is not something the file says.

## Known limits

- **A grid voxel k stored voxels long drops k − 1 stored voxels in k.** An object that lies only on voxels
  that are not read does not appear, and an id is never made up for it by a vote among the k. In the example
  (z 2:1) the odd label planes are not read: they hold 3 013 223 nonzero voxels, and 32 338 of their voxels
  differ from the even plane below them.
- **A stored voxel k grid voxels long is read as a block of k grid voxels.** Edges are as coarse as the stored
  array, whatever the grid's voxel size.
- **A misfit below the limit is not corrected.** The label is read where its centres fall, up to a quarter of
  a voxel (equal sizes) or half the finer voxel (a factor of 2 or more) from where its translation puts it;
  3 and 2 nm in the example.
- **A raw on a grid of another voxel size is every k-th voxel or a repeated voxel**, not a resampled image
  (see `grid`, way 2). The snippet cannot tell a raw from a label and does not refuse it.
- **"Absent", "not annotated" and "outside the array" all read as 0** once `unknown` is `absent` and a label
  is placed on a larger grid. Bind the raw under the block (way 2 above) to keep crops inside what was
  annotated.
- **One raw entry per crop** with way 2. Classes that were not annotated in a crop have no array there; which
  classes a crop has is in the crop group's `.zattrs` (`cellmap.annotation.class_names`), which this snippet
  reads only for the error of `values`, since it cannot list a store.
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
- The id-to-class map of a crop's `all` array is not stated in the store, so `all` reads as plain numbers
  without `values`, and the binding takes the values of a class from the data (see `values`).
- `values` makes one class of 0 and 1 per binding entry; it does not keep several classes apart in one label
  and does not number objects.

## Example

`examples/figshare-26513119-jrc-hela-h89-1-nuclei-fib-sem.yaml`: FIB-SEM `jrc_hela-h89-1` on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw: `em/fibsem-uint16/s3`, `zyx` 772 × 125 × 781 uint16, zstd chunks
of 128 × 125 × 128, 64 nm, translation 28 nm. Label: `labels/inference/segmentations/nuc/s0`, 1544 × 125 × 781
uint8, zstd chunks of 64³, z 32 / y 64 / x 64 nm, translation 15 / 30 / 30 nm, CellMap encoding absent 0 /
unknown 255 with no counts for the level, bound with `grid` = the raw level and `unknown: absent`. The label
opens as `zyx` 772 × 125 × 781 at 64 nm, `chunk`. EM `s3` is the level with the label's y and x voxel size, so
only z differs.

Tested on that data:

- `harness smoke`: ok, raw and label both 772 × 125 × 781, no warnings, 1.5 MB fetched.
- The stored label read whole (no `grid`, `unknown: keep`) holds 0 (144 701 628 voxels), 1 (4 910 640) and
  2 (1 120 732) and no 255; id 1 lies on label planes z 396 to 865, id 2 on planes 0 to 200.
- **The label read whole on EM `s3` equals the stored array's planes 0, 2, 4, …** voxel for voxel (values 0, 1,
  2). On EM `s2`, planes z 700 to 739 equal the stored planes with every pixel repeated 2 × 2 in y and x. On EM
  `s0`, a 256 × 256 patch of plane 3000 equals stored plane 750 at y ⌊j/8⌋, x ⌊j/8⌋. It also opens on `s1`, `s4`
  and `s5` with their shapes.
- **Against the raw**: on EM `s3` plane z 386 and in the xz section at y 60, the outlines of ids 1 and 2 follow
  the nuclear envelope seen in the EM (chromatin and nucleoli inside the outline, cytoplasm outside), in z as
  well as in y and x.
- `harness crop --n 4` (seed `s1`): 4 crops of 125 × 125 (the raw is 125 pixels in y) after 11 draws without a
  label, 13 MB fetched; `harness verify` objects only to the licence, which the issue's copy of the record does
  not carry.

Over a local range server, against arrays written for the purpose:

- **As `ome-zarr2-http-grid-i402`**: the same axes, shape, dtype, access, voxel size and voxels on 26 regions
  each (ints, slices, steps, negative steps, out-of-range bounds), and the same errors word for word, for a raw,
  a lower level, a plane-chunked array, a label with both `unknown` choices, a label on its raw, a raw under a
  block, an `all` array with `values` on a block and on a grid, and the refusals of `unknown`, `values`,
  `empty`, a group URL and a missing `grid`; with zstd, zlib and no compressor, `.` and `/` keys, `F` order, a
  big-endian dtype, unwritten chunks and a `fill_value` other than 0.
- **Whole factors**, each compared on the whole array and on 41 regions with a reference worked out voxel by
  voxel in exact fractions from the rule above: the three pairs of this dataset in miniature (label on EM `s3`,
  `s2`, `s0`) and label `s1` on EM `s4`; lattices that nest exactly with factor 2 (every centre on a face: the
  lower voxel) and factor 3 (the middle voxel), mixed directions per axis; a block inside a larger grid; a block
  that sticks out of the grid; the two groups in different units; an unwritten chunk.
- **Requests**: with 8 stored planes per grid plane and chunks 2 planes deep, three grid planes cost three chunk
  objects (those holding the planes read); reads wholly outside a placed block cost none.
- **Refusals**: a factor that is not whole (z 32 on 48 nm; the error lists `s0 on s3 (z 2:1, y 1:1, x 1:1)`,
  `s0 on s2 (z 1:1, y 1:2, x 1:2)` and the other pairs that fit, and leaves out those that do not), equal voxel
  sizes half a voxel apart and just over a quarter apart (a quarter passes), arrays that do not overlap, an
  empty `grid`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
