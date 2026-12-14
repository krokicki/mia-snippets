# ome-zarr2-http-grid-i356

Reads one resolution level of an OME-Zarr v2 image (NGFF `multiscales`) stored as plain objects under an
HTTP(S) URL (public `s3://` included) and, with `params.grid`, presents it on the voxel grid of another
OME-Zarr v2 level. That is for a label whose array does not have its raw's shape although both lie in the
same space: a label a few planes shorter than its raw, or an offset crop of it. Where the label lies on the
raw's grid is read from both image groups' `multiscales` `coordinateTransformations`, not assumed.

It never lists the store. Chunk keys are computed from `.zarray`, so it works on a bucket that has no
directory index.

- **URL.** Exactly one: a level array's directory (`…/em/fibsem-uint8/s4`, trailing slash or not) or its
  `.zarray` object (`…/em/fibsem-uint8/s4/.zarray`). Both open the same array. **Prefer the `.zarray` form
  in a binding:** it is an object with validators, the directory is not (404). The URL is a level, not the
  image group: the group is the directory one up, and its `.zattrs` `multiscales` must name the level's
  directory as a dataset `path`. A level it does not name raises an error that lists the paths it names.
- **Metadata.** `.zarray` must say `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the
  array reports the native one), `order` `C` or `F`, no `filters`, and a `compressor` that is `null`,
  `zlib`, `gzip`, `blosc` or `zstd`. `dimension_separator` `.` (the default) and `/` are both read. Anything
  else raises at open, naming what was found.
- **Axes.** From the multiscale's `axes` (NGFF 0.4 objects or 0.3 names; a rank-5 image without `axes` is
  `tczyx`): distinct names from t, c, z, y, x with y and x among them, in storage order. The harness has no
  time axis: a `t` axis of length 1 is dropped, a longer one needs `params.t`.
- **Voxel size.** The level's `scale` (times the multiscale's own `coordinateTransformations` scale, when it
  has one), in nm through the axes' `unit` (angstrom, nanometer, micrometer, millimeter, centimeter, meter).
  `None` when the level has no readable scale or a spatial axis has no such unit.
- **Access.** `chunk`, or `plane` when one chunk covers a whole yx plane. `open_array` reads `.zarray` and
  the group's `.zattrs` only (and the grid level's two, with `grid`). `read` fetches the chunk objects its
  region intersects, each whole, through `io.open` (`io.fetch` when the server gives no Content-Length or
  ignores Range), and decodes them. Up to 256 MiB of decoded chunks are kept per array.
- **Missing chunks.** A chunk object the server answers **404** for was never written and reads as
  `fill_value` (`null` reads as 0), as in Zarr. Only 404 means that; any other status raises.

## Params

No param needs anything but the urls the record gives and the errors this snippet raises.

- `grid` (optional): URL of another OME-Zarr v2 level array, in either URL form; normally the raw level the
  label pairs with (the same url as the binding's raw entry). The opened array then has the **grid array's
  shape on z, y and x** (its own on `c`). Each level's index → world transformation is its dataset's
  `coordinateTransformations` in the order listed (`scale`, `translation`; `identity` changes nothing), then
  the multiscale's own. Per spatial axis the array's voxel 0 sits at grid index
  `(translation − grid translation) / scale`. Inside its own extent the array returns its stored voxels,
  everywhere else its `fill_value`; a part that sticks out of the grid is not reachable. A read wholly outside
  the array's extent costs no request. Open raises when
  - the two scales differ: the error lists **every level of both groups with its scale and translation**, so
    the level of the raw with the label's voxel size can be chosen from it;
  - the shift is not a whole number of voxels (within 1e-4), or the array lies wholly outside the grid;
  - a level has no `scale`, or a transformation that is not a `scale` or `translation` with one number per
    axis (the error lists what the group gives);
  - the two arrays do not have the same spatial axes, or an axis has units that cannot be compared (equal
    unit strings are compared as written, known length units through nm).

  A missing `translation` is 0 (NGFF 0.4). Set `grid` for a label that does not have its raw's shape, and
  also for one that does, so that the translations are checked. Give the reason in the binding.
- `t` (optional): 0-based timepoint; the array then has no `t` axis. Required when the store has more than
  one timepoint, an error when it has no `t` axis.
- `c` (optional): 0-based channel; the array then has no `c` axis. Without it the `c` axis stays.

`t` and `c` are indices on the stored array and are checked against the axis length at open; the error
names the range.

## Known limits

- **Outside the placed array, "not annotated" reads as background.** With `grid`, the part of the raw grid
  the label does not cover returns `fill_value` (0 here), and a crop drawn there gets an empty label although
  the structure may be present in the raw. In the example that is the last 3 of 1061 z planes. The label's
  own "unknown" value (the cellmap annotation of the example declares 255) is not used for it.
- **Placement is as good as the metadata.** The snippet checks that the two levels' transformations agree to
  a whole voxel; it cannot see a label whose translation is wrong. Two groups that both omit `translation`
  are placed at shift 0.
- **Only whole-voxel shifts on the same voxel size.** No resampling: a label at another scale than every
  level of its raw, or half a voxel off, does not open with `grid`.
- **Only `.zarray` is in the binding's `urls`.** The groups' `.zattrs`, the chunk objects and the `grid`
  level are read through `io` (counted, host-checked, validators recorded) but are not prefetched, so an
  offline re-stage from the cache cannot reach them.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error.
- Each chunk object costs a HEAD and a GET, and is read whole even for one row.
- Zarr v2 only (no `zarr.json`, shards or consolidated metadata), no filters, no `lz4`/`bz2`/`lzma`
  compressors outside blosc, one level per array, no `labels/` group discovery, no plates or wells, the
  group must be the array's parent directory, and no `z` pin or projection (`ome-zarr2-http` has those).
- `omero` channel names are not read; which channel is which is the binder's knowledge.

## Example

`examples/figshare-25352203-jrc-mus-heart-1-nuclei-fib-sem.yaml`: jrc_mus-heart-1 on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw `em/fibsem-uint8/s4` (`zyx` 1061×1185×1275 uint8, zstd,
chunks 64×128×128) and the nucleus label `labels/inference/segmentations/nuc/s0` (`zyx` 1058×1185×1275
uint16, zstd, chunks 128³, values 0/1), both `/` chunk keys. Both groups' `.zattrs` give these levels scale
`[128, 128, 128]` nm and translation `[60, 60, 60]` nm (the label's multiscale also has its own scale
`[1, 1, 1]`), so the shift is 0 on every axis: with `grid` = the raw level the label opens as
1061×1185×1275, label plane z is raw plane z, and raw planes 1058–1060 read as 0.

Tested on that data:

- `harness smoke`: ok, both arrays 1061×1185×1275, no warnings.
- `harness crop --n 4 --seed 1`: 4 crops, none rejected; in `harness preview` the label outlines follow the
  nuclei in every crop.
- Through the snippet, a 128×256×256 block read with `grid` equals the same index of the label read without
  it; of planes 1055–1060 the first three hold label voxels and the last three none.
- z placement by eye: in an xz section of that block (z 384–511) the outlines close at the upper and lower
  ends of the nuclei the EM shows. A numerical test (the EM's contrast inside against outside the mask, for
  the mask shifted by −8…8 voxels, on five blocks) was too flat to add to that: its maxima scatter by a
  few voxels in both z and y without a common direction.

Other stores were written by zarr-python and read over a local range server: `zlib`, `gzip`, `blosc`, `zstd`
and uncompressed chunks, `.` and `/` keys, `F` order, big-endian and multi-byte dtypes, missing chunks,
`tczyx` with `t` and `c`, micrometer units, NGFF 0.3 axis names, a multiscale's own scale, a translation
listed before the scale, placements that are shorter, shifted and clipped on either side, a `tczyx` label on
a `czyx` grid, and every error above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
