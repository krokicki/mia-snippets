# ome-zarr2-http-grid-i631

Reads one resolution level of an OME-Zarr v2 image stored as plain objects under an HTTP(S) URL (public `s3://`
included), as `ome-zarr2-http-grid-i380` does, and places it on another array's voxel grid **also when the two
voxel sizes differ by a whole factor per axis**. It is for a label whose pyramid shares no voxel size with its
raw's: an anisotropic CellMap/OpenOrganelle segmentation (32 × 64 × 64 nm, each level halving all axes) of an
isotropic EM (8, 16, 32, 64 nm).

- `params.grid`: the array is presented with the shape and voxel size of that other level array. **Each grid
  voxel is read from the one stored voxel that holds its centre**, by both images' OME-NGFF
  `coordinateTransformations`. A stored value is repeated or left out; two values are never mixed, so an id stays
  an id.
- `params.residual`: how far the two grids' voxel edges may lie apart. Without it only a placement on whole
  voxels opens.
- the CellMap annotation encoding: the code the group declares for **"unknown" (255) is returned as 0**, as in
  `ome-zarr2-http-grid-i380` (see "The unknown value").

SPEC §2 says a snippet does not resample. What this one does is nearest-neighbour indexing of stored voxels,
which issue 631 asks for because no reader could otherwise pair these arrays; it is stated here and in the
binding, and it never interpolates.

Axes, voxel size and position come from the NGFF `multiscales` of each image group. It never lists the store.

- **URL.** Exactly one: a level array's directory (`…/em/fibsem-uint16/s0`) or its `.zarray` object
  (`…/s0/.zarray`). **Prefer the `.zarray` form in a binding**: it is an object with validators, the directory
  URL is not. The group must be the directory directly above the array, and its `.zattrs` `multiscales` must
  list the array's directory name as a dataset `path`. A URL that is the image group itself, or a directory the
  group does not list, raises with **the group's level names**, so a level is chosen from the error.
- **Axes.** From the multiscale's `axes` (NGFF 0.4 objects or 0.3 names), in storage order; names must be
  distinct letters of `t c z y x` and include `y` and `x`. A multiscale without `axes` (NGFF 0.1/0.2) is read
  as `tczyx` when the array has rank 5. The harness has no time axis: a `t` axis of length 1 is dropped, a
  longer one needs `params.t`.
- **Voxel size and position.** Index → world is the level's `coordinateTransformations` in the order written,
  followed by the multiscale's own (NGFF 0.4): `scale` multiplies, `translation` adds, `identity` does nothing,
  and a level without a translation starts at 0. The translation is the position of the **centre** of voxel 0
  (NGFF), so voxel 0 starts half a voxel before it. The voxel size is reported in nm through each spatial
  axis's `unit` (`angstrom`, `nanometer`, `micrometer`, `millimeter`, `centimeter`, `meter`); it is `None` when
  a scale is missing, unreadable or not positive, or a spatial axis has no unit from that list. **An array
  opened with `grid` reports the grid array's voxel size**, the size of the voxels it returns.
- **`.zarray`.** `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array reports the
  native one), `order` `C` or `F`, no `filters`, `compressor` `null`, `blosc`, `zlib`, `gzip` or `zstd`,
  `dimension_separator` `/` or `.`. Anything else raises at open.
- **Reads.** `open_array` reads `.zarray` and the group's `.zattrs` (of both arrays, with `grid`) and no chunk.
  `read` fetches the chunk objects that hold a stored voxel it returns, each whole, and keeps up to 256 MiB of
  decoded chunks per array. Where one stored plane in k is read, the chunks of the planes between are not
  fetched. A chunk the server answers **404** for was never written and reads as `fill_value`. **A read that
  lies wholly outside a placed array's extent makes no request.**
- **Access.** `plane` when one chunk spans the whole yx plane, and also for an array opened with `grid` whose
  own stored yx plane holds at most 2²⁰ voxels; else `chunk`. The second case is a choice, made for labels: a
  whole plane of the presented array costs only the chunks under the array's own plane (40 small objects for
  the example's 93 × 1250 plane of 64³ chunks), and the harness searches a `plane` label's plane for
  annotations when it aims a crop, where for a `chunk` label it tests only the box it drew.

## Placing an array on a grid

Per spatial axis, with `s` the array's voxel size and `g` the grid's, one of two cases must hold (to 10⁻⁶
relative), and the axes need not agree on which:

| | condition | what a grid voxel reads | in errors |
|---|---|---|---|
| repeated | `s = k·g`, k = 1, 2, 3, … | each stored voxel fills k grid voxels; k = 1 is a plain shift | `*k` |
| reduced | `g = k·s`, k = 2, 3, … | one stored voxel in k, the one holding the grid voxel's centre; the other k − 1 are not read | `/k` |

The rule in both is the same: grid voxel `j` has its centre at `grid translation + j·g`, and the stored voxel
whose extent holds that point is returned; a centre outside the array's extent returns `fill_value`. For a
reduction by an even k with no residual, the centre lies on the edge between the two middle stored voxels and
the upper one is read (k = 2: stored planes 1, 3, 5, …).

**The residual.** With voxel edges that coincide, a stored voxel covers whole grid voxels (or a grid voxel
whole stored voxels). When they do not, the edges lie some part of a voxel apart: measured **in voxels of the
finer of the two grids on that axis**, from 0 to 0.5. Up to 0.001 opens without a param (float noise). Anything
more opens only when `params.residual` is at least that large, and the error states what there is:

```
ValueError: the array's voxels do not lie on the grid's (factors z *4 y *8 x *8): they are z 0.375 y 0.25 x 0.25
of a voxel of the finer grid (its voxel edges lie z 3 y 2 x 2 nanometer from the nearest edges of the grid's
voxels), and 0.001 is accepted; set params.residual to at least 0.375 (with a reason in the binding) to read each
grid voxel from the stored voxel that holds its centre all the same. …/nuc/s0 has scale z 32 y 64 x 64,
translation z 15 y 30 x 30 (nanometer); params.grid …/fibsem-uint16/s0 has scale z 8 y 8 x 8, translation z 0 y 0
x 0 (nanometer)
```

A residual moves no voxel by more than half a voxel of the finer grid; the placement it gives is the one whose
edges are nearest. `params.residual` goes up to 0.49: at half a voxel a centre would lie on an edge between two
stored voxels on every such voxel, and the array is refused on that level.

**When no whole factor fits**, the error lists every level of the grid's image with its scale, its translation
and the factors the array would have on it, and names the levels that fit:

```
ValueError: an array is only placed on a grid whose voxel size is a whole multiple or a whole fraction of its own
on each spatial axis: … The levels of the grid's image are s0: scale z 8 y 8 x 8, translation z 0 y 0 x 0
(nanometer) [z *4 y *8 x *8]; s1: scale z 24 y 24 x 24, translation z 8 y 8 x 8 (nanometer) [no whole factor]; …
The array can be placed on s0, s2
```

## The unknown value

A CellMap annotation group says in its `.zattrs` which stored values are not objects:
`cellmap.annotation.annotation_type.encoding`, here `{"absent": 0, "unknown": 255}`. The harness knows one such
value, 0, and reads every other value of an instance label as an object id. So this snippet returns **a voxel
that holds the `unknown` code as 0**; an `absent` code other than 0 would be returned as 0 too.

- The codes are read from the `.zattrs` of the **image group** (the document that also holds `multiscales`), at
  no extra request. Only whole-number codes that the array's integer dtype can hold are used. A group without
  that encoding (the EM, any other OME-Zarr image) gets its stored values unchanged, 255 included.
- It applies to everything `read` returns: stored voxels, unwritten chunks and the grid outside a placed array.
- What is lost: "unknown" and "not annotated" (outside the array) cannot be told from "absent".
- **The example's array holds no 255** (all 1000 chunks of `nuc/s0` decoded without this snippet): the rule
  changes no voxel of it; it was tested on synthetic stores (below).

## Params

All optional; give a reason in the binding for each one set. None needs anything but the record's URLs and the
errors this snippet raises.

- `grid`: URL of another OME-Zarr v2 level array, in either URL form; for a label, **a level of its raw**. The
  opened array then has the grid array's shape and voxel size on every spatial axis. Required of the two
  arrays, checked at open:
  - the same spatial axes (matched by name; `t` and `c` take no part, a `c` axis keeps its own length);
  - a readable scale and translation on both levels (a rotation, an affine or a transformation given by `path`
    raises; the error shows what the level has);
  - units that can be compared on every spatial axis: the same unit string on both (or none on both) is
    compared as written, two different length units from the list above through nm;
  - a whole factor on each axis (above). **How to choose the level:** bind any level of the raw as `grid` and
    read the error, which gives the factors of every level. Where several fit, the choice is the binding's: the
    raw's full resolution with the label repeated keeps every stored label voxel and the raw's detail; a level
    on which the label is reduced leaves stored label voxels out;
  - voxel edges that coincide, or `residual`;
  - an overlap: an array that lies wholly outside the grid raises, with the grid indices it would fill.
- `residual`: 0 to 0.49, only with `grid`. Chosen from the error above, which names the least value that opens
  the array. Say in the binding what the offset is in the axes' unit and why it is accepted (how small it is
  against the coarser voxel, and what a look at the raw under the label shows).
- `t`: 0-based timepoint; the array then has no `t` axis. Required when the array has more than one timepoint
  (the error gives the range), an error when it has no `t` axis.
- `c`: 0-based channel; the array then has no `c` axis. Without it the `c` axis stays. The error gives the
  range.

## Known limits

- **A repeated label is no finer than it was stored.** On a grid k times finer its outline moves in steps of k
  voxels (8 EM pixels in the example), and may lie up to a stored voxel from the structure the raw shows.
- **A reduced label drops stored voxels**: k − 1 of every k along that axis, so an object thinner than k stored
  voxels along it can vanish. Nothing is voted or merged.
- **Outside the array, "not annotated" reads as background** (`fill_value`, 0), and so do unknown voxels: a crop
  there has an empty label whatever the raw shows.
- The metadata is believed: a residual is accepted, not corrected, and the axes of the two images are assumed
  to point the same way, as their names say.
- `grid` works on any array, a raw included, but values are then repeated or left out in the same way; it is
  meant for labels.
- **Only `.zarray` is in the binding's `urls`.** The groups' `.zattrs`, the chunk objects and the `grid` array's
  metadata are read through `io` (counted, host-checked, validators recorded) but not prefetched by
  `harness fetch`, so an offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error.
- Each chunk object is read whole (a HEAD and a GET), even for one row.
- Zarr v2 only (no `zarr.json`, shards or consolidated metadata), no filters, no `lz4`/`bz2`/`lzma` compressors
  outside blosc, one level per array, no plates or wells, and the group must be the array's parent directory.
  `omero` channel names and the array's own `.zattrs` are not read.

## Example

`examples/figshare-26513200-jrc-hela-h89-2-nuclei-fib-sem.yaml`: jrc_hela-h89-2 on
`janelia-cosem-datasets.s3.amazonaws.com`.

- Raw: `em/fibsem-uint16/s0`, `zyx` 6363 × 750 × 10000 uint16, zstd chunks of 128³, 8 nm, translation 0.
- Label: `labels/inference/segmentations/nuc/s0`, 1590 × 93 × 1250 uint8, zstd chunks of 64³, z 32 y 64 x 64 nm,
  translation z 15 y 30 x 30 nm, CellMap encoding absent 0 / unknown 255; bound with `grid` = the raw level and
  `residual: 0.375`.
- Factors `z *4 y *8 x *8`: grid index (z, y, x) reads stored voxel (z // 4, y // 8, x // 8). The label opens as
  `zyx` 6363 × 750 × 10000 at 8 nm, `plane`. It covers 6360 planes and 744 rows; EM planes 6360–6362 and rows
  744–749 read 0.
- Residual: the label's voxel 0 starts at 15 − 16 = −1 nm in z and 30 − 32 = −2 nm in y and x, the EM's at
  0 − 4 = −4 nm: 3 nm and 2 nm apart, 0.375 and 0.25 of an EM voxel, 0.09 and 0.03 of a label voxel.

The other EM levels fit as well and were read: s2 (32 nm, 1590 × 187 × 2500) as `z *1 y *2 x *2`, s3 (64 nm,
795 × 93 × 1250) as `z /2 y *1 x *1`, both with `residual: 0.094`.

Tested on that data:

- `harness smoke`: ok, both arrays 6363 × 750 × 10000, no warnings, 7.0 MB fetched (also ok with the raw and
  grid at s2 and at s3).
- The stored label, read whole through this snippet without `grid` (157 kB): 0 on 179580461 voxels, 1 on 556782,
  2 on 4700257. Two nuclei, no 255.
- Against that array: on s0 the box z 3000–3039, y 100–749, x 4000–5999 and the whole plane 3183 equal stored
  voxel (z // 4, y // 8, x // 8), and the three planes and six rows beyond the label read 0 and fetch 0 bytes;
  on s2, planes 700–899 equal the stored planes repeated 2× in y and x, with row 186 0; on s3, the whole array
  equals stored planes 0, 2, 4, … (the residual puts each centre in the lower plane of its pair).
- Against the raw: on EM s0 plane 3440 (y 0–749, x 2152–3351) the label's outline follows the nuclear envelope
  in 8-pixel steps, chromatin inside and cytoplasm outside; in the xz section y 46 of EM s3 the reduced label
  outlines the whole nucleus, nucleoli inside, in z as well as in x.
- `harness crop --n 4` (seed `s1`): 4 crops of 256 × 256, 77 MB fetched, two placed on an annotation after 6
  skipped draws (in `harness preview` the outline lies on the nuclear envelope) and two random with empty
  labels; `harness verify` then objects only to the licence, which the issue's copy of the record does not
  carry.

Other cases were checked against stores written by zarr-python over the harness's local range server, each read
compared with the centre rule worked out in exact fractions (whole array and 40 random boxes with single
indices, steps and falling orders): the example's geometry on grids at 8, 32, 64 and 128 nm (`*4 *8 *8`,
`*1 *2 *2`, `/2 *1 *1`, `/4 /2 /2`), exact `*3`, `/3`, `/2` (centre on an edge) and `/2` with a residual either
way, `/5` mixed with `*2`, an array sticking out of the grid at both ends, a plain whole-voxel shift; that every
value returned is a stored one; which chunks a read fetches (none outside the array, only the planes read in a
reduction); the unknown code stored, repeated and as `fill_value`; images in different units and with the
multiscale's own scale, `c` with `grid`; the array without `grid`; and every error above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
