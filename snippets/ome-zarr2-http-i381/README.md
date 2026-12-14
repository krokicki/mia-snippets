# ome-zarr2-http-i381

Reads one resolution level of an OME-Zarr v2 image stored as plain objects under an HTTP(S) URL (public `s3://`
included) and **presents it in the order c, z, y, x, whatever order the store keeps its axes in**. Axes and
voxel size come from the NGFF `multiscales` of the image group; `params.axes` replaces the axis names when the
dataset shows them wrong. One timepoint at a time (`params.t`); `c` and `z` can be fixed the same way, and
`z_project: max` turns a z stack into its maximum intensity projection. It never lists the store.

Supersedes `ome-zarr2-http`, and reads what it read with the same params. What changed:

- **`read` returns rows y, columns x.** `ome-zarr2-http` presented an array in its storage order and returned
  each block in that order. `harness crop` takes the block a reader returns as rows y, columns x, so an array
  stored with x before y (`x, y, z`) came out transposed, and a label stored reversed relative to its raw
  (`z, y, x` against `x, y, z`) was drawn mirrored about the diagonal of every crop while both arrays passed
  smoke with matching shapes. Here the presented `axes` are always in the order c, z, y, x and every block is
  transposed into it, so two arrays that name their axes alike pair voxel for voxel however each is stored.
  For a store kept in the order t, c, z, y, x nothing changes.
- **`params.axes`**, for a store whose multiscales name its axes wrongly.
- Errors name the stored axes and shape, and a url that is not one of the group's levels lists the levels.

## What it reads

- **URL.** Exactly one: a level array's directory (`…/X.ome.zarr/0`) or its `.zarray` object
  (`…/X.ome.zarr/0/.zarray`). **Prefer the `.zarray` form in a binding**: it is an object with validators,
  the directory URL is not. The group must be the directory directly above the array, and its `.zattrs`
  `multiscales` must list the array's directory name as a dataset `path`; otherwise open raises and lists
  the paths the group has. Another level is another array with its own shape and scale.
- **Axes.** From the multiscale's `axes` (NGFF 0.4 objects or 0.3 names), one per stored dimension: distinct
  names from `t c z y x`, with `y` and `x` among them, in any order. A multiscale without `axes` (NGFF 0.1/0.2)
  is read as `tczyx` when the array has rank 5. `params.axes` replaces the names. The array the harness sees
  has those axes, minus the ones the params take away, in the order c, z, y, x.
- **Voxel size.** The level's `coordinateTransformations` `scale` (times the multiscale's own `scale`, if it
  has one), converted to nm by each spatial axis's `unit` (`angstrom`, `nanometer`, `micrometer`,
  `millimeter`, `centimeter`, `meter`). A scale and a unit belong to a stored dimension, so with `params.axes`
  each letter gets the scale and unit of its position. `None` when a scale is missing or not positive or a
  spatial axis has no unit from that list. Translations are ignored: two levels on one grid have the same
  scale and translation, which the binder reads from the two `.zattrs`.
- **`.zarray`.** `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array reports the
  native one), `order` `C` or `F`, no `filters`, `compressor` `null`, `blosc` (any inner codec and shuffle),
  `zlib`, `gzip` or `zstd`, `dimension_separator` `/` or `.`. Anything else raises at open.
- **Access.** `plane` when one chunk spans the whole yx plane, else `chunk`. `open_array` reads `.zarray` and
  the group's `.zattrs` only. `read` fetches the chunk objects under its region, each whole, and keeps up to
  256 MiB of decoded chunks per array. A chunk the server answers **404** for was never written and reads as
  `fill_value`.

## Params

All optional in the schema; give a reason in the binding for each one set. None needs `harness describe`'s
format parsers: `.zarray` and the group's `.zattrs` are small JSON objects, and an error of this snippet states
the stored axes and shape.

- `axes`: one letter from `t c z y x` per stored dimension, **in storage order** (the order of `.zarray`
  `shape`), replacing the names the multiscales state. Leave it out unless the dataset itself shows the names
  to be wrong: physical extents it states that fit the shape only under other names, another copy of the same
  volume, or a label that fits its raw only when transposed. Two arrays that are each other's transpose and
  whose names already say so (`x, y, z` and `z, y, x`) pair without it; the names then only decide which plane
  is called yx and cropped. A value that does not fit raises an error with the shape and the names the
  multiscales give (`axes: "?"` shows them).
- `t`: 0-based timepoint. **Required when the store has more than one timepoint** (the error gives the
  range); a `t` axis of length 1 is dropped without it; an error when the store has no `t` axis. A binding
  lists one raw entry per timepoint it wants, each with its labels at the same `t`.
- `c`: 0-based channel; the array then has no `c` axis. Use it for a label's single channel (the harness
  reads a label at the raw's channel index when the label has a `c` axis, so a one-channel label under a
  multi-channel raw must not keep it) and for a raw whose label belongs to one channel: one raw entry per
  channel, each with the labels made from it.
- `z`: 0-based z plane; the array then has no `z` axis. For a label's single plane, or the one raw plane a
  2D label is shown on: the plane the dataset names, or one chosen by a measure the binding states.
- `z_project: max`: the array has no `z` axis and each pixel is the maximum over all z planes, in the stored
  dtype. Exclusive with `z`. Only for a raw whose label was made on the maximum intensity projection, **with
  the dataset's own statement of that as the reason**; it is not a way to make shapes match.

`t`, `c`, `z` and `z_project` name axes after `axes` is applied. Indices are checked against the axis length
at open, and the error gives the range.

## Known limits

- **A transposed pair needs right names, not right shapes.** Label and raw are paired by axis name. Two
  stores that both name their axes `z, y, x` while one is stored reversed fail smoke when the shape is not
  cubic, and pair wrongly without any error when it is: look at a crop.
- **One timepoint per array**, and a projection costs every z plane's chunks under its box.
- **Only `.zarray` is in the binding's `urls`.** The group's `.zattrs` and the chunk objects are read
  through `io` (counted, host-checked, validators recorded) but not prefetched by `harness fetch`.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error.
- Each chunk object is read whole (a HEAD and a GET), even for one row.
- Zarr v2 only (no `zarr.json`, shards or consolidated metadata), no filters, no `lz4`/`bz2`/`lzma`
  compressors outside blosc, no pyramid (one level per array), no resampling onto another level's grid, no
  `labels/` group discovery, no plates or wells, and the group must be the array's parent directory.
- `omero` channel names are not read; which channel is which is the binder's knowledge.

## Example

`examples/figshare-25355689-jrc-mus-epididymis-2-nuclei-fib-sem.yaml`: the FIB-SEM volume of mouse epididymis
`jrc_mus-epididymis-2` on `janelia-cosem-datasets.s3.amazonaws.com` and its nucleus segmentation, both at 64 nm.

| | stored shape | multiscales names | `axes` | presented |
|---|---|---|---|---|
| EM `em/fibsem-uint8/s4` (uint8, zstd, chunks 64×128×128) | 109×320×326 | x, y, z | `zyx` | zyx 109×320×326 |
| label `labels/inference/segmentations/nuc/s0` (uint16, zstd, chunks 128³) | 326×320×109 | z, y, x | `xyz` | zyx 109×320×326 |

- **What was wrong.** The crops `ome-zarr2-http` made of this pair were rejected: contours beside and across
  the dark nuclei. Reproduced with that binding (16 crops, 109×109): in every crop the label fits the EM only
  after transposing it within the crop. EM under the mask as written 14,000 to 57,000 (of 65,535, the crop's
  stretch; no darker than the rest in most crops), transposed 6,800 to 20,100 against 48,800 to 57,300
  outside. The same 16 boxes read with this snippet and no `axes` give exactly the transposed figures as
  written.
- **The pairing.** The label is the EM's transpose: with it transposed onto EM s4, the EM has mean 45 inside
  the mask and 131 outside, and 96% of the mask's voxels are darker than 80 (the nuclei are the darkest structures). Each of the 7 mirrored placements gives 122 to 130 inside, and a shift
  of 2 or 4 voxels fits worse than in place. Both groups give scale 64 nm and translation 30 nm on every axis.
- **The names.** The multiscales name the EM's stored axes x, y, z and the label's z, y, x. That already
  makes them each other's transpose, and with this snippet the pair is right without `axes` too, on 109×109
  crops of the plane those names call yx. The record names them the other way round (EM z, y, x), from the
  extents the Figshare record states (x, y, z = 20.9 × 20.5 × 7.0 µm against s0 1757×5123×5226 at 4 nm). The
  N5 copy of the EM agrees: s0 `dimensions` [5226, 5123, 1757], which N5 lists x first, and the group
  attribute `axes` [z, y, x]. The binding follows the record, so a crop is 256×256 of the 320×326 plane.
- **With this snippet**, `harness crop --n 16`: 16 crops of 256×256, EM under the mask 7,200 to 22,500
  against 51,600 to 56,500 outside in every one, and the contours of `harness preview` lie on the outlines of
  the dark elongated nuclei. `harness verify` passes them (with a record that carries a licence; the issue's
  record block has none).

Tested on that data with `harness smoke`, `harness crop`, `harness verify`, `harness preview` and
`harness describe --binding`. Against stores written by hand over the harness's local range server: twelve
storage orders of two to five axes (among them `xyz`, `yxz`, `xy`, `xyzc`, `zcxy`, `xyzct`), each with `/` and
`.` keys, `C` and `F` order, little- and big-endian, zstd, zlib, gzip, blosc and uncompressed chunks, whole
reads and boxes compared with numpy; a label stored reversed on its raw, with and without `axes`; `t`, `c`,
`z` and `z_project` on a `tczyx` store and on the same store written x-first; a missing chunk; NGFF 0.3 and
pre-0.3 axes; and the errors. The data of `ome-zarr2-http`'s own example (`allencell.s3.amazonaws.com`) was
not reachable from this job; its layout (`tczyx`, one yx plane per chunk, `t`, `c`, `z`, `z_project`) is the
one of those synthetic stores that takes the unchanged path.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
