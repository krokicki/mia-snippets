# ome-zarr2-http-grid-i358

Reads one resolution level of an OME-Zarr v2 image stored as plain objects under an HTTP(S) URL (public `s3://`
included) and, with `params.grid`, **places it by the `translation` of its NGFF `multiscales`**: the array is
presented on the voxel box of another level array, so a raw and a label that is an offset crop of it pair
shape for shape. Axes, voxel size and position all come from the image group's `multiscales`. It never lists
the store.

Written for the CellMap / OpenOrganelle layout (`janelia-cosem-datasets`), where the EM is one multiscale image
and every ground-truth crop is its own small multiscale image that says where it sits only through its
`coordinateTransformations`. `ome-zarr2-http` ignores translations and `zarr2-http` reads the funlib `offset` /
`resolution` attributes, which these arrays do not have.

- **URL.** Exactly one: a level array's directory (`…/fibsem-uint8/s2`) or its `.zarray` object
  (`…/fibsem-uint8/s2/.zarray`). **Prefer the `.zarray` form in a binding**: it is an object with validators,
  the directory URL is not (404 on S3). The image group must be the directory directly above the array, and
  its `.zattrs` `multiscales` must list the array's directory name as a dataset `path`. A URL that is the
  group itself raises with the group's level names, so the level can be chosen from the error.
- **Axes.** From the multiscale's `axes` (NGFF 0.4 objects or 0.3 names), in storage order; names must be
  distinct letters of `t c z y x` and include `y` and `x`. A multiscale without `axes` is read as `tczyx` when
  the array has rank 5. The harness has no time axis: a `t` axis of length 1 is dropped, a longer one needs
  `params.t`.
- **Scale and translation.** Each level's `coordinateTransformations`, then the multiscale's own, applied in
  the order NGFF 0.4 gives: index `i` of a level is at `scale · i + translation`. A missing translation is 0.
  A level with no `scale`, or with a transformation other than `scale`, `translation` or `identity` of one
  number per axis, has no readable placement: it opens without a voxel size and cannot take or be a `grid`.
- **Voxel size.** The level's scale converted to nm by each spatial axis's `unit` (`angstrom`, `nanometer`,
  `micrometer`, `millimeter`, `centimeter`, `meter`); `None` when a spatial axis has no unit from that list.
- **`.zarray`.** `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array reports the
  native one), `order` `C` or `F`, no `filters`, `compressor` `null`, `blosc`, `zlib`, `gzip` or `zstd`,
  `dimension_separator` `/` or `.`. Anything else raises at open.
- **Access.** `chunk`; `plane` only for an unplaced array whose chunks span the whole yx plane. `open_array`
  reads `.zarray` and the group's `.zattrs` (and the same two of the `grid` level). `read` fetches the chunk
  objects under its region, each whole, and keeps up to 128 MiB of decoded chunks per array. A chunk the server
  answers **404** for was never written and reads as `fill_value`.

## Params

All optional; give a reason in the binding for each one set.

- `grid`: URL of another OME-Zarr v2 level array, in either URL form. The opened array then has **that array's
  spatial shape**, and its voxel 0 is the stored voxel at index `(grid translation − own translation) / scale`
  on each spatial axis (axes are matched by name, units converted). Inside its own extent the array returns its
  stored voxels; where the box reaches outside it, `fill_value`, without a request. The two levels must have
  the same spatial axes and the same scale, their translations must be a whole number of voxels apart (to
  1e-4 voxel), and the box must overlap the array; otherwise open raises. `t` and `c` axes are not placed: the
  array keeps its own.

  It is one operation used in two directions:
  - **on a raw, `grid` = the label crop it pairs with** (the label entry's own URL; the label has no params).
    The raw is the block of the image under the crop, and every crop the harness draws is annotated space.
    This is the direction to use when the label is a small annotated block of a large image, because outside
    the block the image is unannotated, not background. One raw entry per crop.
  - **on a label, `grid` = its raw.** The label covers the whole raw and reads `fill_value` wherever it has no
    voxels. Right when the rest of the raw really is background, or to check a label that already has the
    raw's shape against the translations.

  **Choosing the levels.** Both URLs must be levels with the same scale. Nothing has to be looked up first:
  bind any level of each image, and the error of a pair whose scales differ lists every level of both images
  with its scale and translation, e.g. `…/em/fibsem-uint8 (z/y/x, unit nanometer) has the levels s0: scale
  8/8/8 translation 0/0/0; s1: scale 16/16/16 translation 4/4/4; s2: scale 32/32/32 translation 12/12/12; …`
  and `…/crop380/mito … has the levels s0: scale 32/32/32 translation 172812/83212/51212; …`. Take the pair
  with equal scale at the label's finest level (here EM `s2` with the crop's `s0`).
- `t`: 0-based timepoint. Required when the store has more than one (the error gives the range); a `t` axis of
  length 1 is dropped without it; an error when the store has no `t` axis.
- `c`: 0-based channel; the array then has no `c` axis. For a label's single channel, or the one channel of a
  raw that a label belongs to. An index out of range raises with the range.

## Known limits

- **No resampling.** A crop annotated on a finer or coarser grid than every level of the image, or shifted by
  a fraction of a voxel against it, cannot be placed; the error says by how much. Downsampled levels carry
  their own translation (the centre of the first block of full-resolution voxels: 12 nm for the 32 nm level of
  an 8 nm image), which is why the shift is computed from the two levels bound and not from the level-0
  translations.
- **A label spread over its raw reads "not annotated" as background.** Use the other direction for that.
- **A raw cut to a crop has the crop's index, not the image's.** `crop.json` boxes are positions inside the
  block; the block's position in the image is the shift above, from the two `.zattrs`.
- **Class and encoding attributes are not read.** The CellMap crops state `cellmap.annotation` in `.zattrs`
  (a class name, the type `instance_segmentation`, and an `unknown` value, 255 or 65535, beside `absent` 0).
  Values are returned as stored, so an `unknown` voxel would read as an id; the binder checks the level
  array's `complement_counts.unknown` or the values.
- **Only `.zarray` is in the binding's `urls`.** The groups' `.zattrs`, the chunk objects and the `grid` level
  are read through `io` (counted, host-checked, validators recorded) but not prefetched by `harness fetch`.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error.
- Each chunk object is read whole (a HEAD and a GET), even for one row.
- Zarr v2 only (no `zarr.json`, shards or consolidated metadata), no filters, no `lz4`/`bz2`/`lzma` compressors
  outside blosc, one level per array, no z plane selection or projection (`ome-zarr2-http` has those), no
  plates or wells, and the group must be the array's parent directory.

## Example

`examples/figshare-22630519-jrc-zf-cardiac-1-fib-sem.yaml`: jrc_zf-cardiac-1 on
`janelia-cosem-datasets.s3.amazonaws.com`. The EM (`recon-1/em/fibsem-uint8`, 15 levels, s0 40152×19814×20629
uint8 at 8 nm, zstd chunks of 64×128×128) is bound four times at `s2` (10038×4953×5157, 32 nm, translation
12 nm), each time with `grid` = one ground-truth crop's `s0` (32 nm): `crop378/nuc` and `crop379/nuc`
(500×500×500 uint8), `crop380/mito` (500×200×200 uint16) and `crop381/mito` (500×200×200 uint8). The four raws
open with their crop's shape, at EM s2 index z/y/x 7850/1500/2100, 3970/4100/2650, 5400/2600/1600 and
9400/1600/3150.

That the translations put the labels on the right voxels was checked on the pixels:

- With the EM read at whole-voxel shifts of −3…+3 around this placement, the contrast between the EM inside
  and outside the mitochondria labels (64 planes × 200 × 200, two blocks in each of crop380 and crop381) is
  highest with no shift on z, y and x in all four blocks (crop380 z 100–164: 1.339 in place; 1.330 / 1.313 at
  z ∓1, 1.318 / 1.325 at y ∓1, 1.327 / 1.306 at x ∓1; 1.20–1.24 at ±3), except x −1 in one block of crop381
  (1.436 against 1.432).
- The EM under the nucleus outlines of crop378 and crop379 (24 planes each) is darkest, where the nuclear
  envelope is, within one voxel of this placement on every axis (at z +1 in both crops and y −1 in crop378,
  otherwise in place) and brighter beyond it (crop379 y: 64.5 in place, 65.3 / 68.9 at ∓1, 75.9 / 80.2 at
  ∓3). The mitochondria, measured over whole objects, show no such z shift.
- In `harness preview` overlays and in overlays drawn from full planes, the outlines follow the nuclear
  envelopes and the mitochondria.

Read whole, the four label arrays hold 20, 12, 271 and 46 ids numbered from 1 without gaps, and no `unknown`
voxel. The other direction was checked on `crop380/mito` with `grid` = EM s2: it opens as 10038×4953×5157, a
read outside the crop costs no request, and its voxels are found at z 5650, y 2600…, x 1600….

**The harness draws crops in proportion to a raw's crop positions**, so a `harness crop` of this binding
practically always shows nuclei: each 500×500×500 raw has 500 × 245 × 245 = 30 million positions of a 256×256
crop, each 500×200×200 raw 500 (one whole-plane crop per z). In 24 crops of the binding none came from the
mitochondria pairs. Those two pairs were therefore also run as a binding of their own (`harness smoke`,
`crop --n 6`, `verify`, `preview`): 200×200 crops from both, the uint16 label included, outlines on the
mitochondria.

Tested on that data with `harness smoke`, `harness describe --binding`, `harness crop --n 4` and `--n 24`,
`harness verify` and `harness preview`. `verify` passes with a record that has a licence; the record block of
the issue has none, and `verify` then reports `crop.json has no licence` for every crop. Other cases
(`.` keys, `F` order, big-endian and multi-byte dtypes, zlib, gzip, blosc, uncompressed, missing chunks, a box
that reaches outside the array, micrometer against nanometer with a multiscale-level scale, a missing
translation, an `identity` transformation, `t` and `c` axes, a zyx label on a tczyx raw, and the url, param
and placement errors) were checked against arrays written by zarr-python over a local range server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
