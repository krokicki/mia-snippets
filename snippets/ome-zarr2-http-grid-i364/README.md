# ome-zarr2-http-grid-i364

Reads one resolution level of an OME-Zarr v2 image stored as plain objects under an HTTP(S) URL (public `s3://`
included): `.zarray`, the image group's `.zattrs` and one object per chunk. It never lists the store. What it
adds to a plain level reader is `params.grid`: the array is presented on the voxel grid of a level of **another
image**, placed by the `scale` and `translation` that the NGFF `multiscales` of the two image groups state. A
label that is an offset crop of its raw (a CellMap `labels/groundtruth/crop*/<class>` image inside its
`em/fibsem-uint8`) then pairs with the raw voxel for voxel.

- **URL.** Exactly one: a level array's directory (`…/em/fibsem-uint8/s2`) or its `.zarray` object
  (`…/em/fibsem-uint8/s2/.zarray`). **Prefer the `.zarray` form in a binding**: it is an object with
  validators, the directory URL is not (404). The image group must be the directory directly above the array,
  and its `.zattrs` `multiscales` must list the array's directory name as a dataset `path`. A URL that is the
  image group itself raises with the group's levels and their scales, so the level can be chosen from the error.
- **Axes.** From the multiscale's `axes` (NGFF 0.4 objects or 0.3 names), in storage order: distinct letters of
  `c z y x`, with `y` and `x` among them. An image with a `t` axis is not read (the harness has no time axis).
- **Voxel size.** The level's `coordinateTransformations` `scale` (times the multiscale's own, if it has one),
  converted to nm by each spatial axis's `unit` (`angstrom`, `nanometer`, `micrometer`, `millimeter`,
  `centimeter`, `meter`). `None` when the level has no scale, a scale is not positive, a transformation is
  anything but a `scale`, `translation` or `identity` given as numbers, or a spatial axis has no unit from
  that list.
- **Position.** The level's `translation` (0 when it has none) is the position of its voxel 0, in the axes'
  units; index × scale + translation is where a voxel is. Only `grid` uses it.
- **`.zarray`.** `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array reports the
  native one), `order` `C` or `F`, no `filters`, `compressor` `null`, `zstd`, `blosc`, `zlib` or `gzip`,
  `dimension_separator` `/` or `.`. Anything else raises at open, naming what was found.
- **Access.** `plane` when one chunk spans the stored array's whole yx plane, else `chunk`. `open_array`
  reads `.zarray` and the group's `.zattrs` (and the grid array's two, with `grid`) and no chunk. `read`
  fetches the chunk objects under its region, each whole, and decodes them; nothing else. Up to 128 MiB of
  decoded chunks are kept per array, so neighbouring planes of the same chunks are not fetched again. A read
  that lies wholly outside a placed array's extent costs no request.
- **Missing chunks.** A chunk object the server answers **404** for was never written and reads as
  `fill_value` (`null` reads as 0), as in Zarr. Only 404 means that; any other status raises.

## Params

- `grid` (optional): URL of a level array of another OME-Zarr v2 image, in either URL form. The opened array
  then has the **grid array's size on z, y and x** (a `c` axis keeps its own). Its voxel 0 sits at index
  `(translation − grid translation) / scale` on each spatial axis, with both levels' values converted to nm
  (or compared as they are, when both images give the axis the same unit that is not a length from the list
  above, or none). Inside its own extent it returns its stored voxels; a voxel of the grid it does not cover
  reads as its `fill_value`; a part of it that sticks out of the grid is not reachable. Open raises unless
  - both levels have a scale, and the two images have the same spatial axes,
  - the scales are equal (to 1 part in 10⁶): **an array is only placed on a level of its own voxel size**,
  - the shift is a whole number of voxels (to 1/1000 of a voxel, which absorbs float rounding of
    micrometre values and nothing else),
  - the two overlap.

  Each of these errors gives both levels' scale and translation, and the scale error lists every level of
  both images with its scale, e.g. `…/em/fibsem-uint8 has s0 (scale [8.0, 8.0, 8.0]), s1 (scale [16.0, 16.0,
  16.0]), s2 (scale [32.0, 32.0, 32.0]), …`. **How to choose it:** read the two image groups' `.zattrs`
  (`curl <image>/.zattrs`; `multiscales[0].datasets[].coordinateTransformations`) and bind the pair of levels
  whose scales are equal; or bind any two levels with `grid` and take the pair from `harness smoke`'s error.
  Nothing else is needed, and `harness describe` is not.

  **Which array takes it.** The param works both ways and the binding decides, with a reason:
  - *On the raw, `grid` = its label* (the example): the raw is the block of itself that the label covers.
    Every voxel of the pair was annotated. Use this for a label that covers a small block of a large raw and
    says nothing about the rest.
  - *On the label, `grid` = its raw*: the label has the raw's shape and reads `fill_value` outside its
    block. Use this only when the label's `fill_value` is true out there (the block holds every object of the
    class), or with a plan that keeps samples to the block; see the first limit below.
  - With several label images of one crop (other classes of the same `crop*` group), each label that has the
    crop's grid needs no param; give `grid` to those whose grid differs.

## What the label values mean (CellMap)

The label arrays this was written for carry their encoding in `.zattrs` `cellmap.annotation`: for
`crop472/nuc`, `annotation_type` `{type: instance_segmentation, encoding: {absent: 0, unknown: 255}}`,
`class_name: nuc`. So `0` is "annotated, no nucleus here", `1…254` are instance ids, and **`255` is "not
decided"**, not an instance. The snippet returns the stored values and does not read or remap this attribute:
a 255 voxel would reach the harness as instance 255. The level array's own `.zattrs` counts them
(`cellmap.annotation.complement_counts: {absent: …, unknown: …}`); bind an array as it is only when `unknown`
is 0, as it is for `crop472/nuc/s0` (absent 8807533, unknown 0; the values read are 0 to 8). "Absent" is a
statement about the crop: outside it the image says nothing, which is why the example cuts the raw to it.

## Known limits

- **Outside a placed label, "not annotated" reads as background.** With `grid` on the label, everything
  outside its block is `fill_value` (0), although the raw is full of the same structures there. For the
  example, crop472 is 0.014 % of EM `s2`, and sections through it show unlabelled nuclei right beside the
  block's faces. A crop job over such a pair draws nearly all its crops with an empty label (its search for
  an annotation tests only the drawn box of a chunked label). The reader cannot mark the difference; the
  binding avoids it by giving `grid` to the raw.
- **A raw cut to its label is as small as the label.** 300×200×200 for the example: its crops are whole
  200×200 planes (the harness crops a raw smaller than its patch whole). Whether that serves a buffer is the
  plan's decision.
- **One level, one pair of levels.** No resampling: a label is placed only on a level with its own scale, and
  an image without such a level (a label annotated at a voxel size the raw's pyramid does not have) cannot be
  paired by this snippet.
- **Only `.zarray` is in the binding's `urls`.** The group's `.zattrs`, the chunk objects and the `grid`
  array's metadata are read through `io` (counted, host-checked, validators recorded) but are not prefetched
  by `harness fetch`, so an offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key (a bucket without public `ListBucket`) makes an
  unwritten chunk an error, not `fill_value`.
- Each chunk object costs a HEAD and a GET and is read whole, even for one row.
- Zarr v2 only (no `zarr.json`, shards or consolidated metadata), no filters, no `lz4`/`bz2`/`lzma`
  compressors outside blosc, no `t` axis, no `labels/` group discovery, no plates or wells; the group must be
  the array's parent directory; rotations, affines and transformations given by `path` are not read.

## Example

`examples/figshare-24020799-jrc-mus-kidney-3-fib-sem.yaml`: CellMap `jrc_mus-kidney-3` on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw `em/fibsem-uint8/s2` (`zyx` 5096×3774×4480 uint8, zstd chunks
64×128×128, scale 32 nm, translation 12 nm) and label `labels/groundtruth/crop472/nuc/s0` (`zyx` 300×200×200
uint8, zstd chunks 64³, scale 32 nm, translation [83212, 51884, 76812] nm). The raw is bound with `grid` = the
label, so both open as 300×200×200 at 32 nm: the block of EM `s2` from index (2600, 1621, 2400).

Tested on that data:

- `harness smoke` passes (raw and label 300×200×200, a 200×200 patch each, 6.6 MB fetched). `harness crop
  --n 4` makes four whole-plane crops whose label outlines lie on the nuclear envelopes. `harness verify`
  passes them when the record names a licence; the Record block of the issue has none, and with it verify's
  only error is `crop.json has no licence`.
- The placement. `raw.read` at the block equals EM `s2` read without `grid` at index (2600, 1621, 2400).
  Sections through the block with 128 voxels of EM around it (xy at three z, zy through the middle) show the
  label's outlines following the nuclear envelopes and ending straight at the block's faces, where the nuclei
  go on unlabelled.
- The other way round (label with `grid` = EM `s2`, the raw as it is) also passes smoke: both 5096×3774×4480,
  the label's stored voxels at (2600, 1621, 2400) equal to the label read alone, 0 around them, and a read far
  from the block costs no request.

zstd chunks and `/` keys are what the real data has. `.` keys, `F` order, big-endian and float dtypes, zlib,
gzip, blosc and uncompressed chunks, missing chunks, a `c` axis, micrometre units against nanometres, a
multiscale-level scale, NGFF 0.3 axes, `identity` and unreadable transformations, placements clipped by the grid
on either side, strided and reversed reads, and the `grid` and URL errors above were checked against arrays
written by zarr-python over a local range server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
