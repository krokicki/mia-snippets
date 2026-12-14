# ome-zarr2-http-window-i361

Reads one resolution level of an OME-Zarr v2 image (NGFF 0.4 `multiscales`) stored as plain objects under an
HTTP(S) URL (public `s3://` included), and can cut it to the box it shares with a level of **another** image,
placed by the `scale` and `translation` both groups write. That is what pairs a large volume with a small
annotated crop that sits somewhere inside it: the volume is opened with `window` = the crop's level and has the
crop's shape, the crop is opened with `window` = the volume's level, and the two match voxel for voxel. Written
for the CellMap / COSEM stores (`janelia-cosem-datasets`), where `recon-1/em/fibsem-uint8` is the whole cell and
`recon-1/labels/groundtruth/cropN/<class>` are 200³ to 800³ blocks. It never lists the store.

- **URL.** Exactly one: a level array's directory (`…/em/fibsem-uint8/s0`) or its `.zarray` object
  (`…/em/fibsem-uint8/s0/.zarray`). **Prefer the `.zarray` form in a binding**: it is an object with validators,
  the directory URL is not. The image group must be the directory directly above the array, and its `.zattrs`
  `multiscales` must list the array's directory name as a dataset `path`. A URL that is the group, or an array
  the group does not list, raises with the group's level names.
- **Axes.** From the multiscale's `axes` (NGFF 0.4 objects or 0.3 names), in storage order: distinct letters of
  `c z y x` that include `y` and `x`. An image with a `t` axis is not read here (`ome-zarr2-http` reads one
  timepoint at a time).
- **Scale and translation.** The level's `coordinateTransformations` followed by the multiscale's own, as NGFF
  0.4 orders them (`scale`, `translation`, `identity`; a level without a translation is at 0). Each spatial axis
  is converted to nm by its `unit` (`angstrom`, `nanometer`, `micrometer`, `millimeter`, `centimeter`, `meter`).
  The translation is the position of voxel 0 (its centre, in the CellMap stores).
- **Voxel size.** The scale in nm for the spatial axes; `None` when the level has no positive scale or a spatial
  axis has no unit from that list.
- **`.zarray`.** `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array reports the
  native one), `order` `C` or `F`, no `filters`, `compressor` `null`, `zlib`, `gzip`, `blosc` or `zstd`,
  `dimension_separator` `.` or `/`. Anything else raises at open, naming what was found.
- **Access.** `chunk`, or `plane` when one stored chunk spans the whole y/x plane. `open_array` reads `.zarray`
  and the group's `.zattrs` only (of the window too). `read` fetches the chunk objects its region touches, each
  whole, and keeps up to 128 MiB of decoded chunks. A 200×200 plane of a 64³-chunked crop is 16 chunk objects.
- **Missing chunks.** A chunk object the server answers **404** for was never written and reads as `fill_value`
  (`null` reads as 0), as in Zarr. Only 404 means that.
- **CellMap `unknown`.** A group whose `.zattrs` holds `cellmap.annotation.annotation_type.encoding` (every
  per-class array: `{"absent": 0, "unknown": 255}` for instance classes, with `"present": 1` for semantic ones)
  names the value of voxels nobody annotated. In an integer array those voxels read as **0**: 255 is not an
  object id or a class. `absent` must be 0 (open raises otherwise). A group without that encoding, such as
  `cropN/all`, is returned as stored.

## Params

- `window` (optional): URL of a level array of another OME-Zarr v2 image, in either URL form. The opened array
  is the part of the stored one that lies inside the window array: its first voxel is stored index
  `(window translation − own translation) / scale` (clipped to the array) and its shape is the overlap. It
  needs, for every spatial axis of the array, a scale and translation on both sides, **the same scale**, and a
  shift of a **whole number of voxels**; arrays that do not overlap raise too. Non-spatial axes (`c`) are left
  whole.

  How to choose it, without any other tool: set it on the raw with the label's level, and on the label with the
  raw's level, each naming the other. If the two levels do not fit, the error lists **every level of both
  groups with its scale and translation in nm, and the pairs of levels that do fit**
  (`Levels that fit each other: s1 with window s0`); bind one of those pairs. The level is in the URL, so
  choosing a pair means changing `s0` to `s1` in the URLs. Setting it on the label as well costs two small
  requests, checks the placement from the label's side, and keeps the shapes equal when a crop sticks out of the
  volume (both then present the overlap). One raw entry per crop: several labels of the same crop (its classes)
  pair with the same windowed raw, since they share the crop's translation.

  Without `window` the level is read as stored, like `ome-zarr2-http` does (the whole EM volume, for crops
  without labels).

`segmentation_type` is the binding's, not this snippet's; in the CellMap stores the class group's `.zattrs`
says it: `annotation_type.type` `instance_segmentation` (ids 1…n) or `semantic_segmentation` (0/1, binary).

## Known limits

- **The raw is only as large as the crop.** A raw windowed by a 200³ crop is 200×200 per plane, so the harness
  crops it whole (one 200×200 crop per z plane). That is the annotated region; the rest of the volume has no
  label, and an unwindowed binding of the volume would give crops whose labels are empty without saying that
  nothing was annotated there.
- **Unknown reads as background.** After the 255 → 0 mapping an unannotated voxel cannot be told from an
  annotated background voxel. The harness has no "ignore" value to keep it in.
- **Same scale only.** No resampling: a crop whose finest level is finer than the volume's (4 nm `s0` crops on
  an 8 nm EM) is bound at the level that has the volume's voxel size (`s1`), and the 4 nm annotation is not
  read against the EM. Levels of the two pyramids that share a scale can still lie half a voxel apart (crop186
  `s2` against EM `s1`); those are refused, not rounded.
- **`cropN/all` ids are not named in the store.** The multi-class array reads as stored (crop186 `all/s1`: ids
  1, 2, 3, 4, 8, 9, 10, 11, 12, 13, 16, 17, 35), but neither `all/.zattrs` nor the crop's `class_names` list
  gives the id of a class: id 35 covers the voxels of the `cyto` array, which is the 34th name of that list,
  while the 35th (`mt_in`) is empty in this crop. Bind the per-class arrays when classes need names.
- **Only `.zarray` is in the binding's `urls`.** The group's `.zattrs`, the chunk objects and the window array
  are read through `io` (counted, host-checked, validators in `io.validators`) but are not prefetched, so an
  offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error.
- Each chunk object costs a HEAD and a GET, and is read whole even for one row.
- Zarr v2 only: no `zarr.json` (v3), no shards, no consolidated metadata, no filters, no structured or string
  dtypes, no `lz4`/`bz2`/`lzma`. No `t` axis. Transformations other than `scale`, `translation` and `identity`
  written as numbers in the attributes leave the level without a placement (no voxel size, no `window`).

## Example

`examples/figshare-20134103-jrc-sum159-4-fib-sem.yaml`: jrc_sum159-4 on `janelia-cosem-datasets.s3.amazonaws.com`.
Raw `em/fibsem-uint8/s0` (stored `zyx` 5975×1062×11875 uint8, 8 nm, translation 0, zstd chunks of 64³) windowed by
`labels/groundtruth/crop186/mito/s1` (200³ uint8, 8 nm, translation 23256/6000/24728 nm): the raw opens as
200×200×200, its voxel 0 being stored voxel 2907/750/3091, and the label as the same shape with instance ids
1 to 4.

Tested on that data with `harness smoke`, `harness crop --n 4` (4 crops, none rejected), `harness verify` and
`harness preview` (the mitochondria outlines lie on the mitochondria of the raw). With the record block as the
issue gives it, verify's one finding on each crop is `crop.json has no licence`: that block has no `license`
key. With a licence added to a local copy of the record all 4 crops verify. Checked beyond the binding: a plane of the windowed
raw equals the same box cut from the stored chunks read independently, and the label equals the stored array;
`crop186/all/s1` and `crop186/cyto/s1` open on the same window; all 18 crops' `all` arrays open against EM `s0`
with the raw windowed to them, 17 at their level `s1` (200³) and crop211 at `s0` (800³, its 8 nm level), and
each crop's other level is refused with the fitting pair named. No voxel with the value 255 was met in the
arrays read; the mapping, the other compressors, `.` separators, big-endian and multi-byte dtypes, missing
chunks, a crop that sticks out of its volume, a `c` axis, micrometre units and a multiscale-level scale were
checked against arrays written by zarr-python over a local range server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
