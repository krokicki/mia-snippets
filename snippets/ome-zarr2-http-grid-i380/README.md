# ome-zarr2-http-grid-i380

Reads one resolution level of an OME-Zarr v2 image stored as plain objects under an HTTP(S) URL (public `s3://`
included), as `ome-zarr2-http` does, and adds two things for a label of a CellMap/OpenOrganelle store:

- `params.grid`: an array that is an offset crop of another image (a groundtruth block inside its EM, placed only
  by OME-NGFF `coordinateTransformations`) is presented on that other array's voxel grid, so the two pair shape
  for shape;
- the CellMap annotation encoding: the code the group declares for **"unknown" (255) is returned as 0**, so it
  is never an object id (see "The unknown value" below).

Axes, voxel size and position come from the NGFF `multiscales` of each image group. It never lists the store.

- **URL.** Exactly one: a level array's directory (`…/em/fibsem-uint8/s2`) or its `.zarray` object
  (`…/s2/.zarray`). **Prefer the `.zarray` form in a binding**: it is an object with validators, the directory
  URL is not. The group must be the directory directly above the array, and its `.zattrs` `multiscales` must
  list the array's directory name as a dataset `path`. A URL that is the image group itself, or a directory the
  group does not list, raises with **the group's level names**, so a level is chosen from the error.
- **Axes.** From the multiscale's `axes` (NGFF 0.4 objects or 0.3 names), in storage order; names must be
  distinct letters of `t c z y x` and include `y` and `x`. A multiscale without `axes` (NGFF 0.1/0.2) is read
  as `tczyx` when the array has rank 5. The harness has no time axis: a `t` axis of length 1 is dropped, a
  longer one needs `params.t`.
- **Voxel size and position.** Index → world is the level's `coordinateTransformations` in the order written,
  followed by the multiscale's own (NGFF 0.4): `scale` multiplies, `translation` adds, `identity` does nothing,
  and a level without a translation starts at 0. The voxel size is reported in nm through each spatial axis's
  `unit` (`angstrom`, `nanometer`, `micrometer`, `millimeter`, `centimeter`, `meter`); it is `None` when a scale
  is missing, unreadable or not positive, or a spatial axis has no unit from that list. The position is used
  only by `grid`.
- **`.zarray`.** `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array reports the
  native one), `order` `C` or `F`, no `filters`, `compressor` `null`, `blosc`, `zlib`, `gzip` or `zstd`,
  `dimension_separator` `/` or `.`. Anything else raises at open.
- **Reads.** `open_array` reads `.zarray` and the group's `.zattrs` (of both arrays, with `grid`) and no chunk.
  `read` fetches the chunk objects under the part of its region that lies inside the stored array, each whole,
  and keeps up to 256 MiB of decoded chunks per array. A chunk the server answers **404** for was never written
  and reads as `fill_value`. **A read that lies wholly outside a placed array's extent makes no request.**
- **Access.** `plane` when one chunk spans the whole yx plane, and also for an array placed with `grid` whose
  own yx plane holds at most 2²⁰ voxels (1024×1024); else `chunk`. The second case is a choice, made for
  labels: a whole plane of the presented array costs only the chunks under the array's own plane (81 small
  objects for the example's 550×550 block of 64³ chunks; the rest is `fill_value` at no request), and the
  harness searches a `plane` label's plane for annotations when it aims a crop, where for a `chunk` label it
  tests only the box it drew.

## The unknown value

A CellMap annotation group says in its `.zattrs` which stored values are not objects:
`cellmap.annotation.annotation_type.encoding`, here `{"absent": 0, "unknown": 255}` ("absent": the annotator
saw no nucleus; "unknown": the annotator did not decide). The harness knows one such value, 0, and reads every
other value of an instance label as an object id. So this snippet returns **a voxel that holds the `unknown`
code as 0**; an `absent` code other than 0 would be returned as 0 too. The array is then nonzero exactly where
an object was annotated, and 255 never appears as a 255th nucleus.

- The codes are read from the `.zattrs` of the **image group** (the document that also holds `multiscales`), at
  no extra request. Only whole-number codes that the array's integer dtype can hold are used. A group without
  that encoding (the EM, any other OME-Zarr image) gets its stored values unchanged, 255 included.
- It applies to everything `read` returns: stored voxels, unwritten chunks and the grid outside a placed array
  (a store whose `fill_value` is the unknown code reads as 0 there).
- What is lost: "unknown" and "not annotated" (outside the block) cannot be told from "absent" in what this
  reader returns. A crop over such voxels shows background where the EM may show the structure.
- **The example's array holds no 255**: its stored values are 0, 1 and 2, and `s0/.zattrs` gives
  `complement_counts.unknown: 0`. The rule changes no voxel of it; it was tested on synthetic stores (below).
- `ome-zarr2-http-grid-i363` is the same reader without this rule (stored values as they are).

## Params

All optional; give a reason in the binding for each one set. None needs anything but the record's URLs and the
errors this snippet raises.

- `grid`: URL of another OME-Zarr v2 level array, in either URL form; for a label, **the level of its raw that
  has the label's voxel size**. The opened array then has the grid array's shape on every spatial axis. Its
  voxel 0 sits at index `(translation − grid translation) / scale` per spatial axis; inside its own extent it
  returns its stored voxels, everywhere else its `fill_value`, and a part that sticks out of the grid is not
  reachable. Required of the two arrays, checked at open:
  - the same spatial axes (matched by name; `t` and `c` take no part, a `c` axis keeps its own length);
  - a readable scale and translation on both levels (a rotation, an affine or a transformation given by `path`
    raises; the error shows what the level has);
  - units that can be compared on every spatial axis: the same unit string on both (or none on both) is
    compared as written, two different length units from the list above through nm;
  - equal voxel sizes (to 10⁻⁶ relative). **Otherwise the error lists every level of the grid's image with its
    scale and translation and names the level that has the array's voxel size**: that is how the level is
    chosen, with no other tool. Binding the raw's full-resolution level as `grid` and reading the error is
    enough;
  - a shift that is a whole number of voxels (to 10⁻³ voxel); otherwise the error gives the fractional index and
    both arrays' scales and translations. Take the grid level's own translation into account when checking by
    hand: a downsampled level usually carries one (here s2 starts at 6 nm, not 0);
  - an overlap: an array that lies wholly outside the grid raises.

  Use it also for a label that already has the raw's shape, so that the translations are checked instead of
  assumed (the shift is then 0).
- `t`: 0-based timepoint; the array then has no `t` axis. Required when the array has more than one timepoint
  (the error gives the range), an error when it has no `t` axis.
- `c`: 0-based channel; the array then has no `c` axis. Without it the `c` axis stays. The error gives the
  range.

`ome-zarr2-http`'s `z` and `z_project` are not here: use that snippet for a 2D label on a plane or a projection
of a 3D raw.

## Known limits

- **Outside a placed block, "not annotated" reads as background.** With `grid`, a label that covers only a block
  of its raw returns `fill_value` (0) for the rest of the raw's grid. A crop drawn there, or one that only
  partly overlaps the block, has an empty or cut label although the raw may show the structure (in the example a
  second nucleus is cut by the block's y edge on plane z 1366). The block is 584×550×550 of 1658×1538×1186,
  5.8 % of the raw level. The label is valid only inside its block; keeping samples to it is the plan's work
  (the `labelled` filter of `harness stage`), not this reader's.
- **Unknown reads as background** (above), and only for a group that declares the CellMap encoding. A label
  whose 255 means "unknown" by convention alone keeps its 255.
- `grid` works on any array, a raw included (the raw is then presented with the label block's shape), but the
  planes and boxes the harness records are then indices on the label's grid, not the raw's own.
- **Only `.zarray` is in the binding's `urls`.** The groups' `.zattrs`, the chunk objects and the `grid` array's
  metadata are read through `io` (counted, host-checked, validators recorded) but not prefetched by
  `harness fetch`, so an offline re-stage from the cache cannot reach them.
- The two arrays must have the same voxel size: nothing is resampled. A label at 4× the raw's voxel size pairs
  with the raw's level at that size, not with its full resolution.
- The axes of the two images are assumed to point the same way, as their names say.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error.
- Each chunk object is read whole (a HEAD and a GET), even for one row.
- Zarr v2 only (no `zarr.json`, shards or consolidated metadata), no filters, no `lz4`/`bz2`/`lzma` compressors
  outside blosc, no pyramid (one level per array), no plates or wells, and the group must be the array's parent
  directory. `omero` channel names and the array's own `.zattrs` are not read.

## Example

`examples/figshare-24164004-jrc-mus-kidney-glomerulus-2-fib-sem.yaml`: jrc_mus-kidney-glomerulus-2 on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw: `em/fibsem-uint8/s2`, `zyx` 1658×1538×1186 uint8, zstd chunks of
64×128×128, 16 nm, multiscales translation [6, 6, 6] nm. Label: `labels/groundtruth/crop421/nuc/s0`,
584×550×550 uint8, zstd chunks of 64³, 16 nm, translation [17190, 4022, 3222] nm, CellMap encoding absent 0 /
unknown 255, bound with `grid` = the raw level. The shift is (17190 − 6, 4022 − 6, 3222 − 6) / 16 =
**(1074, 251, 201)**, whole only because the grid level's own 6 nm is subtracted. The label opens as `zyx`
1658×1538×1186, `plane`; its block ends exactly at the raw's last z plane (1074 + 584 = 1658).

Tested on that data:

- `harness smoke`: ok, both arrays 1658×1538×1186, no warnings, 16 kB fetched.
- The placed label read over z 1068–1657, y 242–809, x 192–759 equals the stored 584×550×550 array (read
  through this snippet without `grid`: values 0, 1, 2 with 145178758 zeros, the `.zattrs`
  `complement_counts.absent`; no 255) at index (1074, 251, 201) voxel for voxel, and is 0 around it.
- Six reads wholly outside the block, among them whole planes below it and the strips beside it, return zeros
  and fetch 0 bytes.
- Against the raw at that index: on plane z 1366 and in the xz section at y 526 the label's outline follows the
  nuclear envelope seen in the EM (dark heterochromatin and nucleoli inside the outline, cytoplasm outside), in
  z as well as in y and x.
- `harness crop --n 4` (seed `s1`): 4 crops, 23 MB fetched, two placed on an annotation after 3 skipped draws
  (their outlines follow nuclei in `harness preview`) and two random with empty labels; `harness verify` then
  objects only to the licence, which the issue's copy of the record does not carry.

Other cases were checked against stores written by zarr-python over the harness's local range server: zstd,
blosc, zlib, gzip and uncompressed chunks, `.` and `/` keys, `F` order, big-endian and multi-byte dtypes, missing
chunks, the unknown code in stored voxels, as `fill_value` and outside a placed block, encodings that are not
used (a code the dtype cannot hold, a float code, a float array, no encoding), blocks sticking out of the grid,
the multiscale's own scale and translation, a translation written before the scale, images in different units,
without units and with an unknown unit, `t` and `c` with `grid`, and every error above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
