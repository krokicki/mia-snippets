# ome-zarr2-http-grid-i362

Reads one resolution level of an OME-Zarr v2 image (NGFF 0.4 `multiscales`) stored as plain objects under an
HTTP(S) URL (public `s3://` included): the image group's `.zattrs`, the level's `.zarray` and one object per
chunk. It never lists the store. Chunk keys are computed from `.zarray`, so it works on a bucket that has no
directory index. Besides the format it offers `params.grid`: a label that is a small crop of its raw is
presented on the raw's voxel grid, at the place the `scale` and `translation` of both images'
`coordinateTransformations` give it, so the two pair shape for shape.

It was written for the CellMap / OpenOrganelle layout (`<dataset>.zarr/recon-1/em/fibsem-uint8/s0` and
`…/labels/groundtruth/crop<N>/<class>/s<k>`), where each ground-truth crop is a few hundred voxels a side
inside a raw of thousands, annotated at twice the raw's resolution.

- **URL.** Exactly one, either a level array's directory (`…/crop174/mito/s1`, trailing slash or not) or its
  `.zarray` object (`…/crop174/mito/s1/.zarray`). Both open the same array. **Prefer the `.zarray` form in a
  binding:** `harness fetch` and the prefetch of `harness stage` fetch every binding URL whole, and the
  directory URL is not an object (404), while `.zarray` is one with validators. The URL must be a level
  array, one directory inside the image group whose `.zattrs` holds the `multiscales` that name it.
- **A URL that is no array says what is there.** These stores cannot be listed, so the error of a URL without
  a `.zarray` reads the group's `.zattrs` instead and names what it offers: for an image group, its levels
  (`s0, s1, …`); for a missing level, the levels of the image group above it; for a CellMap crop group
  (`…/groundtruth/crop174`), the class arrays its `cellmap.annotation.class_names` lists (`ecs, pm, mito_mem,
  …`), each read as `<crop>/<class>/<level>`. The crop groups themselves (`crop78`, `crop174`, …) are named
  nowhere in the store; they come from the record.
- **Metadata.** `.zarray` must say `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the
  array reports the native one), `order` `C` or `F`, no `filters`, and a `compressor` that is `null`, `zlib`,
  `gzip`, `blosc` or `zstd`. `dimension_separator` `.` (the default) and `/` are both read. Anything else
  raises at open, naming what was found.
- **Axes.** From the multiscale's `axes`, in storage order, among `t`, `c`, `z`, `y`, `x`. A `t` axis of
  length 1 is dropped; an image with more timepoints raises (this snippet reads no time series).
- **Geometry.** A level's `coordinateTransformations`, then the multiscale's own if it has any, applied in
  the order listed: voxel `i` of an axis is centred at `translation + scale × i`, in the axis's `unit`
  (`angstrom`, `nanometer`, `micrometer`, `millimeter`, `centimeter`, `meter`), converted to nm. A missing
  translation is 0. **Voxel size** is the scale of the spatial axes in nm; `None` when a level has no scale, a
  scale is not positive, a transformation is not a `scale`, `translation` or `identity` with one number per
  axis, or a spatial axis has no unit from that list.
- **Access.** `plane` when one y-x plane of the stored array lies in at most 64 chunk objects, `chunk`
  otherwise. A crop of 200×200 or 300×300 voxels in 64³ chunks is 16 or 25 objects a plane, so it is
  `plane`, also when it is placed on a grid of 2500×9400: a whole plane of the placed array costs the same
  objects, or none where the plane misses the crop, and that is what lets `harness crop` look for an
  annotated plane instead of testing one random box at a time. The raw (128³ chunks, 20×74 a plane) is
  `chunk`. `open_array` reads `.zarray` and the group's `.zattrs` only (and the grid level's two, with
  `grid`). `read` fetches the chunk objects its region intersects, each whole, through `io.open` (`io.fetch`
  when the server gives no Content-Length or ignores Range), and decodes them. Up to 256 MiB of decoded chunks
  are kept per array, so neighbouring planes of the same chunks are not fetched or decoded again.
- **Missing chunks.** A chunk object the server answers **404** for is a chunk that was never written and
  reads as `fill_value` (`null` reads as 0), as in Zarr. Only 404 means that; any other status raises. The
  CellMap class arrays use this a lot: a class that is absent from part of a crop has no chunks there.

## Params

- `grid` (optional): URL of another level array of an OME-Zarr v2 image, in either URL form; normally the
  raw a label pairs with, i.e. the same URL as the binding's raw entry. The opened array then has the **grid
  level's spatial shape** (a `c` axis of its own stays as it is). Its voxel 0 sits at index
  `(translation − grid translation) / scale` per spatial axis; inside its own extent it returns its stored
  voxels, everywhere else its `fill_value`, and a part that sticks out of the grid is not reachable. A read
  wholly outside the array's extent costs no request.

  **Nothing is resampled, and that is the whole rule for levels of another resolution:**
  - Both levels must state a scale in nm for the same spatial axes.
  - Their voxel sizes must be equal (to 1 part in 10⁶). A 2 nm label level is not put on a 4 nm raw.
  - The shift must be a whole number of voxels on every axis (within 0.001 voxel, for floating point).
    It is taken from each level's **own** translation, never derived from level 0's. That matters for
    downsampled levels: the 2× level of a pyramid is written with a translation half a fine voxel further
    (crop174: `s0` 6535 nm at 2 nm, `s1` 6536 nm at 4 nm), and it is this `s1` translation that lies a
    whole number of 4 nm voxels (1634) from the raw's `s0` at 0 nm, where 6535 / 4 would not. When both
    levels have one voxel size, the shift between voxel centres is the same whether a translation is
    read as a centre or as a corner, so no convention has to be assumed.
  - A level that is half a voxel off its grid is refused, not rounded: its voxels straddle two of the
    grid's, and either choice would move the labels.

  **How to choose it, and the level to bind:** set `grid` on every label, to the URL of its raw. If the
  level bound does not fit, `harness smoke` fails with an error that lists **every level of both images
  with its voxel size and the centre of its voxel 0 in nm, and names the pairs that fit** (`These do:
  …/crop174/all/s1 on …/fibsem-uint8/s0`); bind the label level and raw level it names. So to find the level
  of a new crop, bind any of its levels (`s0`) with `grid` and read the error. A label that already has its
  raw's shape may be bound with `grid` too, so that its translation is checked instead of assumed. Give the
  reason in the binding.

## What the CellMap arrays hold

The reader returns stored values; what they mean is for the binding, and the store says it without any
format parser. `harness describe <image group>/.zattrs` shows the JSON as text.

- `…/crop<N>/<class>/.zattrs` has `cellmap.annotation`: `class_name`, and `annotation_type` with `type`
  `semantic_segmentation` (encoding `absent` 0, `present` 1, `unknown` 255) or `instance_segmentation`
  (`absent` 0, `unknown` 255, any other value an object id).
- `…/crop<N>/all` holds one class id per voxel and no names: its `.zattrs` has only `multiscales`, and no
  file read here says that the crop group's `class_names` list, in its order, is the id table. Bind the
  per-class arrays, whose class is stated.
- To measure an array before choosing `segmentation_type`, bind it **without** `grid` and run `harness
  describe --binding`: its planes are then the crop's own (200×200), whereas a placed label is measured on
  the central 1024×1024 window of the raw's plane, which most crops do not touch.

## Known limits

- **Outside a placed crop, "not annotated" reads as background.** A label that covers a block of its raw
  returns `fill_value` (0) for the rest of the raw grid, and a harness crop drawn there gets an empty label
  although the structure may be in the raw. crop174 is 200³ of 2000×2500×9400 voxels. Restricting crops to
  the annotated block is the harness's or the plan's work (`harness crop` aims every other crop at an
  annotated pixel; a stage rule has the `labelled` filter), not this reader's.
- **`unknown` (255) is returned as stored.** In a CellMap class array 255 means the voxel was not decided.
  The reader does not turn it into background, which would state something the annotation does not. None
  occurs on the planes of crop174 that were looked at.
- **One array is one crop.** Two labels of one raw cannot share a `label_key`, so binding several crops of
  one class means listing the raw once per crop, each paired with that crop's arrays.
- **Only `.zarray` (or the directory URL) is in the binding's `urls`.** The harness knows sources from
  `urls`: `crop.json` validators and `harness stage`'s `derived_from` cover the `.zarray` object, while the
  group's `.zattrs`, the chunk objects and the `grid` level are read through `io` (counted, host-checked,
  validators in `io.validators`) but are not prefetched, so an offline re-stage from the cache cannot reach
  them.
- A server that answers 403 instead of 404 for a missing key (an S3 bucket without public `ListBucket`)
  makes an unwritten chunk an error, not `fill_value`.
- Each chunk object costs a HEAD and a GET, and is read whole even for one row.
- A whole plane of a placed label is allocated at the grid's size (23.5 MB for 2500×9400 uint8) although only
  the crop's part is fetched.
- Zarr v2 and NGFF 0.4 only: no `zarr.json` (v3), no shards, no consolidated metadata, no filters, no
  structured, string or object dtypes, no `lz4`/`bz2`/`lzma` compressors; no `t`, `c` or `z` selection
  (`ome-zarr2-http` has those, and no `grid`); no placement by anything but `scale` and `translation` (no
  affine, no rotation, no NGFF 0.5 `ome` key).
- One array is one resolution level: no pyramid.

## Example

`examples/figshare-24944649-jrc-fly-vnc-1-fib-sem.yaml`: jrc_fly-vnc-1 on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw `recon-1/em/fibsem-uint8/s0`, `zyx` 2000×2500×9400 uint8,
4 nm, zstd chunks of 128³. Labels: `cell` (instance), `mito` (instance) and `pm` (0/1) of ground-truth crop
174 at level `s1` (200³ uint8, 4 nm, zstd chunks of 64³), each with `grid` = the raw: shift z 1634, y 1918,
x 1285, shape 2000×2500×9400.

Tested on that data with `harness smoke`, `harness describe --binding` and `harness crop --n 4` (4 crops made;
the two aimed ones lie on crop174 after 22 planes without annotation were skipped), then `harness verify` (its
only finding is that the issue's record block has no licence) and `harness preview`. Beyond the harness's own
checks:

- The placed voxels equal chunk objects fetched and decoded independently (crop174 `all`, crop78 `mito`,
  whose unwritten chunks read as 0), a whole placed plane is nonzero exactly in the crop's box, and the raw
  reads the same as through `ome-zarr2-http`.
- The placement was checked against the EM itself: with the `pm` (plasma membrane) label of crop174 moved by
  up to ±6 voxels on each axis (every voxel in y and x, every second in z; 1183 shifts), the EM under the
  label is darkest at shift 0 and its direct neighbour in x (tied to 0.04 grey levels), and at crop79 within
  one voxel in y and two in z of 0, on a peak that is flat to 0.1 grey levels. Outlines of `pm` drawn on the
  EM follow the membranes. That settles the placement to about a voxel, which is what a membrane a few voxels
  thick in noisy EM can show; that `s1` sits on the raw's voxel centres exactly is what the metadata says,
  not something measured.
- All six crops (78, 79, 173, 174, 176, 185) have an `s1` at 4 nm that lies a whole number of voxels from the
  raw's `s0`; `s0` (2 nm) with `grid` raises the error that names `s1`, and crop174 `s2` on the raw's `s1`
  (both 8 nm) is refused as 642.5 voxels in x.

`zstd` with `/` keys is the only encoding met on real data. `blosc`, `gzip`, `zlib` and uncompressed chunks,
`.` separators, `F` order, big-endian and multi-byte dtypes, missing chunks with a non-zero `fill_value`,
placements that are shifted, clipped at each side of the grid or wholly outside it, units other than
nanometer, a multiscale's own `coordinateTransformations`, a missing translation, a `c` axis, a `t` axis of
length 1, strided and negative-step reads, and each error above were checked against stores written by
zarr-python over a local range server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
