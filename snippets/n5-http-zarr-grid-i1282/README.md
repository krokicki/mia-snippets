# n5-http-zarr-grid-i1282

Reads one N5 dataset (one scale level of a group) stored as plain objects under an HTTP(S) URL (public `s3://`
included), as `n5-http-i354` does, and can present it **on the voxel grid of a level array of an OME-Zarr v2
image**, also when the two voxel sizes differ by a whole factor per axis. It is for a label kept as N5 whose raw
is only readable as OME-Zarr and is finer: a COSEM/OpenOrganelle segmentation at 40 × 40 × 70 nm of a TEM volume
at 4 × 4 × 70 nm. This is `ome-zarr2-http-grid-i631`'s `grid` with N5 as the stored side.

- `params.grid`: the dataset is presented with the spatial shape and voxel size of that Zarr level array. **Each
  grid voxel is read from the one stored voxel that holds its centre.** A stored value is repeated or left out;
  two values are never mixed, so an id stays an id. Grid voxels outside the dataset read 0.
- `params.residual`: how far the two grids' voxel edges may lie apart. Without it only a placement on whole
  voxels opens.
- `params.translate`: replaces the dataset's stated `translate` on the axes it names, when the file's own is
  known to be wrong.

SPEC §2 says a snippet does not resample. What this one does is nearest-neighbour indexing of stored voxels,
which issue 1282 asks for because no reader could otherwise pair these arrays; it is stated here and in the
binding, and it never interpolates. It never lists the store and reads no chunk of the grid array.

## The N5 dataset

- **URL.** Exactly one: the dataset's directory (`…/labels/nucleus_seg/s0`) or its `attributes.json` object.
  **Prefer the `attributes.json` form in a binding**: it is an object with validators, the directory URL is not.
  A URL that is an N5 group, or that answers 404, raises with **the datasets under it** (those the group's
  `multiscales` name, else `s0`, `s1`, … as far as they answer), each with its shape, type, voxel size and
  translate, so a level is chosen from the error.
- **Axes.** N5 lists dimensions x first; the array is presented with them reversed: 2 dimensions are `yx`, 3
  `zyx`, 4 `czyx`. A `transform.axes` that names another order raises.
- **`attributes.json`.** `dimensions`, `blockSize`, `dataType` (the eight integer types, `float32`, `float64`)
  and `compression.type` `raw`, `gzip`, `bzip2`, `xz`, `zstd` or `blosc` (any blosc codec and shuffle). Anything
  else raises at open.
- **Voxel size and position.** From `transform` (COSEM / OpenOrganelle: `axes`, `scale`, `translate`, `units`,
  in the presented order), in nm through `units` (nm, µm, mm, Å); `translate` is the position of the **centre**
  of voxel 0, so voxel 0 starts half a voxel before it. Without `transform` the voxel size comes from
  `pixelResolution` (x first), which states no position, and not when `downsamplingFactors` are other than 1.
  **An array opened with `grid` reports the grid array's voxel size**, the size of the voxels it returns.
- **Blocks.** Named `<dataset>/<x>/<y>/<z>` by grid position; each is its N5 header (mode 0, or mode 1 holding a
  full block), then the compressed voxels, big-endian, x fastest. A block has the size its own header gives: an
  edge block cut at the dataset's end and one padded to `blockSize` both read; a block shorter than the dataset
  needs there raises. A block the server answers **404** for was never written and reads as 0.
- **Reads.** `open_array` reads `attributes.json` (and, with `grid`, the grid's `.zarray` and its group's
  `.zattrs`) and no block. `read` fetches the blocks that hold a stored voxel it returns, each whole, together
  where the harness has `io.read_many`, and keeps up to 128 MiB of decoded blocks per array. **A read that lies
  wholly outside the dataset's extent makes no request.**
- **Access.** Always `chunk`: a read costs the blocks under its box. A whole plane of a placed array can be far
  larger than memory (22032 × 140184 voxels in the example), so it is not offered as `plane`.
- **Scales.** None are offered (`scales`, SPEC §2): a coarser N5 level would have to be placed on a coarser level
  of the grid's image, and where the two do not share an origin the spec says not to offer it.

## The grid (`params.grid`)

The url of a level array of an OME-Zarr v2 image: its directory (`…/em/tem-uint8/s0`) or its `.zarray`. Only
`.zarray` (`zarr_format: 2`, `shape`) and the `.zattrs` of the group one directory up are read. The group's
`multiscales` must list the array's directory name as a dataset `path`; its `axes` (NGFF 0.4 objects or 0.3
names, letters of `t c z y x`) give the order and each spatial axis's `unit` (nm, µm, mm, Å by their NGFF names
or abbreviations). Index → world is the level's `coordinateTransformations` in the order written, then the
multiscale's own: `scale` multiplies, `translation` adds (the centre of voxel 0). A url that is the image group
raises with **the group's level names**; an N5 dataset or a Zarr v3 array is refused. The grid must have the
dataset's spatial axes; its `c` and `t` axes are ignored, and a `c` axis of the N5 dataset is presented as
stored.

Per spatial axis, with `s` the dataset's voxel size and `g` the grid's, one of two cases must hold (to 10⁻⁶
relative), and the axes need not agree on which:

| | condition | what a grid voxel reads | in errors |
|---|---|---|---|
| repeat | `s = k·g`, k = 1, 2, 3, … | grid index `i` reads stored index `(i − first) // k`: each stored voxel fills k grid voxels | `*k` |
| pick | `g = k·s`, k = 2, 3, … | grid index `i` reads stored index `i·k + first + pick`: one stored voxel in k | `/k` |

`first` is where voxel 0 of one starts on the other, rounded to a whole voxel of the finer of the two; what the
rounding leaves is the **residual**, from −0.5 to 0.5 of that finer voxel. `pick` is the stored voxel that holds
the grid voxel's centre (`k // 2`; for an even k with no residual the centre lies on an edge and the upper voxel
is read). When no whole factor fits, the error lists **the levels of the grid's image with the factor each
would give** and names those the dataset can be placed on. A dataset that would lie wholly outside the grid
raises with the grid indices it would fill.

## How the params are chosen

None needs `harness describe`: open without the param and read the error.

- **`grid`**: the `.zarray` url of the raw level the label pairs with, as the raw's binding has it. Reason in
  the binding: which level, and the factors the smoke error or this README's table give.
- **`residual`**: open with `grid` alone first. If the edges coincide it opens. If not, the error states the
  distance per axis as a part of a finer voxel and in nm, and **the smallest value to set**, e.g. `set
  params.residual to at least 0.375`. Set it only with a reason for accepting that distance (how it compares with
  the label's own voxel, and a check on the data). 0.49 is the most; a residual of exactly half a voxel cannot be
  placed, because the centre of a grid voxel would lie on the edge between two stored voxels.
- **`translate`**: a mapping of spatial axes to nm, e.g. `{z: 0}` or `{y: 18, x: 18}`: the centre of the
  dataset's voxel 0 on those axes, used in place of `transform.translate`; other axes keep the file's. Leave it
  out unless the file's value is shown to be wrong, and say in the binding's reasons what shows it (another copy
  of the same array that states otherwise, a unit slip that the level pattern exposes, a measurement on the
  data). It is also how a dataset with `pixelResolution` but no `transform` is placed: then every spatial axis
  must be named. An axis the dataset lacks raises with its spatial axes and what it states. `residual` and
  `translate` without `grid` raise: they have no meaning for an array presented as stored.

## Known limits

- One dataset per array; no group, no pyramid, no time axis. N5 varlength blocks that are not full, object and
  string types, and LZ4 compression are not read.
- The grid must be OME-Zarr v2 with NGFF `multiscales`; to place an N5 dataset on another N5 dataset's grid of
  the same voxel size use `n5-http-i354`.
- Placement is by the stated numbers (or `translate`): the snippet cannot tell whether a stated translate is
  true. Rotations, shears and per-axis flips are not read.
- A read spanning very many blocks is fetched in batches of 64 blocks and pasted as it goes; the result itself
  must fit in memory.

## The dataset it was written for

`figshare-22304002-celegans-dauer-tem-nuclei` (`examples/`): nuclei of a whole C. elegans dauer, N5
`jrc_dauer-larva.n5/labels/nucleus_seg/s0` (x y z 14018 × 2203 × 581, uint16, blocks 128 × 128 × 32, blosc
zstd), on the raw `jrc_dauer-larva.zarr/recon-1/em/tem-uint8/s0` (z y x 581 × 22032 × 140184, 4 × 4 × 70 nm).
The N5 copy of the raw the record names answers 404.

- **Placement.** The N5 states `scale [70, 40, 40]`, `translate [-70, 4.5, 4.5]` nm (z y x); the raw's
  multiscales state scale `[70, 4, 4]`, translation `[0, 0, 0]`. Factors z ×1, y ×10, x ×10. A label voxel
  starts at −15.5 + 40 j nm in y and x, a raw voxel at −2 + 4 i nm: the edges lie 1.5 nm from the nearest raw
  voxel edges, a residual of 0.375 raw voxel, which the binding accepts. Grid index (z, y, x) reads stored voxel
  (z + 1, (y + 3) // 10, (x + 3) // 10): stored plane 0 lies before the raw, raw plane 580 has no label plane,
  and the last 5 raw rows and 7 raw columns read 0.
- **The store states this label's position twice, differently.** Its Zarr copy
  (`jrc_dauer-larva.zarr/recon-1/labels/inference/nucleus_seg/s0`, same shape and type) has translation
  `[0, 0, 0]`. And 4.5 may be a unit slip: 4.5 raw voxels (18 nm) is the centre of a 10 × 10 block of raw
  voxels, which would put label voxel j exactly on raw voxels 10 j … 10 j + 9. The snippet applies what the N5
  states; `params.translate` is there for a binding that has grounds for another reading
  (`{z: 0}`, `{y: 18, x: 18}`).
- **What was checked on the data.** In z the two copies differ by a whole plane. Over 20 nuclei, three planes
  each, the mean raw profile across the label's outline (raw level s2) has its largest contrast on the raw plane
  one before the stored label plane and falls off on both sides (raw plane − label plane = −2, −1, 0, +1, +2:
  11.0, 13.5, 10.2, 6.5, 3.0 grey levels along y; 7.7, 11.2, 7.8, 2.7, 1.5 along x), and an overlay of one
  nucleus's outline follows the envelope more closely on that plane: the N5's z translate −70 fits the data, the
  Zarr copy's 0 does not. In y and x the readings (4.5, 0 and 18 nm) differ by at most 18 nm, under half a label
  voxel, and the same measurement did not tell them apart, so the binding keeps the file's value.
- **Sparse labels.** Level s4 read whole has 714 ids, on stored planes 29 to 560. A plane of the presented array
  is 22032 × 140184 voxels, more than the crop job searches whole for an annotation, so it tests only the boxes
  it draws: `harness crop --n 4` on the example made 4 crops, all placed `random` and all background.

Tested with `harness smoke` on the example (ok, both arrays zyx 581 × 22032 × 140184), with `harness crop` and
`verify` on it, and against synthetic N5 stores over the harness's range server: every compression, cut and
padded edge blocks, unwritten blocks, both factor directions against a reference that maps each grid voxel's
centre to a stored voxel, steps and reversed slices, `translate`, and each error named above.
