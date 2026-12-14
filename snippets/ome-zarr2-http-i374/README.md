# ome-zarr2-http-i374

Reads one resolution level of an OME-Zarr v2 image stored as plain objects under an HTTP(S) URL (public `s3://`
included), **in whatever order the store keeps its axes**, one timepoint at a time. It supersedes
`ome-zarr2-http` and reads the same stores with the same params; the one difference is the order of the axes it
presents.

**What was wrong with `ome-zarr2-http`.** It presented an array's axes in the order the store keeps them and
returned `read`'s block in that order. `harness crop` takes the block of one plane as rows of y and columns of x.
For a store kept `z, y, x` that is what it got. For a store kept `x, y, z` (the EM of the COSEM/OpenOrganelle
volume below) it got columns of y and rows of x: the raw of every crop came out transposed, and labels stored
`z, y, x` were drawn mirrored across the diagonal of it (issue 374). This snippet presents every array as
`c z y x` (the axes it has, in that order) and returns blocks in that order, so two stores of one volume are
presented voxel for voxel alike whatever order each is kept in.

- **URL.** Exactly one: a level array's directory (`…/X.zarr/s0`) or its `.zarray` object
  (`…/X.zarr/s0/.zarray`). **Prefer the `.zarray` form in a binding**: it is an object with validators, the
  directory URL is not. The group must be the directory directly above the array, and its `.zattrs`
  `multiscales` must list the array's directory name as a dataset `path`; otherwise open raises, naming the
  levels the group does list. Another level is another array with its own shape and scale.
- **Axes.** The multiscale's `axes` (NGFF 0.4 objects or 0.3 names) say which stored dimension is which; names
  must be distinct letters of `t c z y x` and include `y` and `x`. A multiscale without `axes` (NGFF 0.1/0.2)
  is read as `tczyx` when the array has rank 5. **The presented array has the stored axes, minus the ones the
  params take away, in the order `c z y x`**, with `shape` in that order: an array stored `x, y, z` with shape
  `[3750, 3750, 1794]` is presented `zyx` `[1794, 3750, 3750]`. `read` returns its block in the same order
  (a C-contiguous copy when the stored order differs). Only the multiscale's `axes` are read; a legacy
  top-level `axes` attribute beside it (COSEM groups carry one, in the reverse, N5 order) is not.
- **Voxel size.** The level's `coordinateTransformations` `scale` (times the multiscale's own `scale`, if it
  has one), converted to nm by each spatial axis's `unit` (`angstrom`, `nanometer`, `micrometer`,
  `millimeter`, `centimeter`, `meter`). Reported per spatial axis the array still has; `None` when a scale is
  missing or not positive or a spatial axis has no unit from that list. **Translations are ignored**: the array
  is presented on its own voxel grid from index 0.
- **`.zarray`.** `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array reports the
  native one), `order` `C` or `F`, no `filters`, `compressor` `null`, `blosc` (any inner codec and shuffle),
  `zlib`, `gzip` or `zstd`, `dimension_separator` `/` or `.`. Anything else raises at open.
- **Access.** `plane` when one chunk spans the whole yx plane, else `chunk`. `open_array` reads `.zarray` and
  the group's `.zattrs` only. `read` fetches the chunk objects under its region, each whole, and keeps up to
  256 MiB of decoded chunks per array. A chunk the server answers **404** for was never written and reads as
  `fill_value`.

## Params

All optional in the schema; give a reason in the binding for each one set. None of them needs
`harness describe`: open's errors say what the file offers.

- `t`: 0-based timepoint. **Required when the store has more than one timepoint** (open raises, saying how many
  there are); a `t` axis of length 1 is dropped without it; an error when the store has no `t` axis. A binding
  lists one raw entry per timepoint it wants, each with its labels at the same `t`.
- `c`: 0-based channel; the array then has no `c` axis. Use it for a label's single channel (the harness
  reads a label at the raw's channel index when the label has a `c` axis, so a one-channel label under a
  multi-channel raw must not keep it) and for a raw whose label belongs to one channel. **Pair a label with
  the channel it was made from**: one raw entry per channel, each with its own labels. Which channel is which
  is the dataset's own statement (its documentation, or the group's `omero` block, which this snippet does not
  read).
- `z`: 0-based z plane; the array then has no `z` axis. For a label's single plane, or the one raw plane a
  2D label is shown on: the plane the dataset names, or one chosen by a measure the binding states.
- `z_project: max`: the array has no `z` axis and each pixel is the maximum over all z planes, in the stored
  dtype. Exclusive with `z`. Only for a raw whose label was made on the maximum intensity projection,
  **with the dataset's own statement of that as the reason**; it is not a way to make shapes match.

`c` and `z` are checked against the axis length at open; an index outside it raises with the range, the stored
axes and the shape. Without `c`, `z` or `z_project` those axes stay and the harness samples over them.

There is no param to override the axes. They are what the group's multiscales say; a store whose multiscales
name the axes wrongly needs another snippet, and the evidence for it is a comparison like the one below.

## Known limits

- **One timepoint per array.** Crops are drawn only from the timepoints a binding lists.
- **A projection costs every z plane.** With `z_project`, a read fetches the chunks of all z planes under its
  box.
- **A plane of an array stored with z first or last costs whole chunks.** Each chunk object under the box is
  read whole (a HEAD and a GET), even for one plane of it: one 256×256 box of the EM below (96³ chunks) is 9 to
  16 chunks, of a label (256³ chunks) 1 to 4.
- **Only `.zarray` is in the binding's `urls`.** The group's `.zattrs` and the chunk objects are read
  through `io` (counted, host-checked, validators recorded) but not prefetched by `harness fetch`.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error.
- Zarr v2 only (no `zarr.json`, shards or consolidated metadata), no filters, no `lz4`/`bz2`/`lzma`
  compressors outside blosc, no pyramid (one level per array), no `labels/` group discovery, no plates or
  wells, and the group must be the array's parent directory.
- Translations are not applied and no array is resampled: a label is bound at the level whose scale is its
  raw's, and a translation that is not a whole number of voxels stays as it is (below: a quarter voxel).

## Example

`examples/figshare-13122509-jrc-choroid-plexus-2-organelles-fib-sem.yaml`: the COSEM volume
`jrc_choroid-plexus-2` on `janelia-cosem-datasets.s3.amazonaws.com`, EM `recon-1/em/fibsem-uint8/s0` with the
six organelle segmentations `recon-1/labels/inference/<class>_seg/s1`.

| array | stored (multiscales axes, `.zarray` shape) | presented |
|---|---|---|
| EM `s0`, uint8, 96³ chunks, zstd | `x, y, z` `[3750, 3750, 1794]`, scale 8 nm | `zyx` `[1794, 3750, 3750]`, 8 nm |
| each label `s1`, 256³ chunks, zstd | `z, y, x` `[1794, 3750, 3750]`, scale 8 nm, translation 2 nm | `zyx` `[1794, 3750, 3750]`, 8 nm |

The labels are bound at `s1` because their `s0` is 4 nm, twice as fine as the EM; `s1` has the EM's 8 nm grid
and shape. Its translation of 2 nm (the centre of two 4 nm voxels) is a quarter of a voxel and is not applied.

**The metadata is right and the two stores are one volume in two orders**: voxel `[x, y, z]` of the EM array is
voxel `[z, y, x]` of a label array. Measured on the data, in six 512×512 boxes drawn at random (z 418 to 1660),
as the mean EM value inside a label's mask minus the mean outside it, in standard deviations of the box
(membranes and organelle interiors are darker than the cytoplasm, so a label that lies on its structure gives a
clearly negative number):

| label | this snippet | `ome-zarr2-http` (raw as the harness took it) |
|---|---|---|
| mito_seg | −0.18 to −0.94 | −0.23 to +0.17 |
| er_seg | −0.45 to −1.00 | −0.20 to +0.09 |
| pm_seg (4 boxes with any) | −0.48 to −1.10 | −0.24 to −0.02 |
| vesicle_seg | −0.42 to −0.94 | −0.26 to +0.27 |

endo_seg and nucleus_seg give no clear number either way (−0.37 to +0.19, and −1.37 to +0.15 in the 4 boxes
with any nucleus): an endosome's lumen and a nucleus are not reliably darker than what surrounds them. In the
same boxes the raw this snippet returns is exactly the transpose of what `ome-zarr2-http` returned, and all six
labels are read identically by both. A mirrored EM, transposed or not, fits worse than the transposed one: in
three further 256×256 boxes mito_seg gives −0.58 to −0.94 transposed and −0.52 at best for any of the four
mirrored variants. Shifting the mito mask by up to 2 voxels in y and x changes its number by at most 0.008, so
the labels sit in place to the voxel.

In the overlays of `harness crop` + `harness preview` the mitochondria outlines lie on the mitochondria, the
plasma membrane and ER outlines on the membranes and the nucleus label fills the nuclei (heterochromatin
clumps); with `ome-zarr2-http` the same outlines lay at the x/y-swapped positions, which is what the review of
the rejected crops reported.

Tested on that data with `harness smoke`, `harness crop --n 8`, `harness preview` and
`harness describe --binding`. Against stores written by zarr-python over a local range server, through the
harness loader: every order of `x y z`, `x y` and `y x`, `x y z c`, `c z y x`, `z c x y` in `C` and `F` order
(presented axes, shape, voxel size, whole reads, the harness's plane-and-box reads, int and stepped
selections, and `harness stage`'s reader giving the same block); an `x, y, z` raw and a `z, y, x` label of one
volume read alike, and `ome-zarr2-http` returning the transpose there; `t`, `c`, `z` and `z_project` on
`tczyx` and on the same data stored `xyzct`, equal to `ome-zarr2-http` on `tczyx`; plane access, a missing
chunk, micrometer units, NGFF 0.3 axes, `.` keys, big-endian; and every error above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
