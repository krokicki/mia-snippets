# ome-zarr3-http-grid-cellmap-krokicki-502

Reads one resolution level of an **OME-Zarr 0.5** image, that is NGFF `multiscales` on **Zarr v3** (`zarr.json`),
stored as plain objects under an HTTP(S) URL (a public S3 bucket over https included), optionally on the voxel
grid of another image, and knows what a **CellMap per-class annotation array** says about its values. It is
`ome-zarr3-http-grid-krokicki-319` (whose reading of levels, shards and grids it repeats, without the `t` and `c`
params) plus the three things CellMap ground truth needs:

- **`unknown` is not passed on as an object.** A class array (`…/crop1149/cell`, `…/crop1149/ecs`) states in
  `attributes.cellmap.annotation` its `annotation_type` (`semantic_segmentation` with `encoding` absent 0,
  present 1, unknown 255; `instance_segmentation` with absent 0, unknown 255, any other value an object) and, on
  its level array, `complement_counts`: how many voxels are absent, present and unknown. 255 means not
  annotated, neither background nor an object. An array that says it has none reads as stored. One that has some,
  or does not say, opens only with `params.unknown`, which is the binding's decision on what they read as.
- **The instance ids of several crops are kept apart.** Each crop numbers its objects from 1. When several urls
  of an `instance_segmentation` are one array, the ids of the n-th url (from 0) are moved by n × the range of the
  stored type (256 for uint8), and the array has the type of twice the width (uint16 for uint8).
- **A crop says what it offers.** The store has no listing. A url that is a crop group (`…/crop1149/zarr.json`),
  or a class that is not stored (`…/crop1149/mito`, HTTP 404), raises an error that lists the crop's
  `class_names` by what the first level of each says: those with something annotated, with their type and
  `complement_counts`; those with every voxel absent; and those not stored.

An image that states no `cellmap.annotation.annotation_type` (the raw EM, a crop's `all` array) is read as stored.

- **URLs.** Each is an image group (`…/crop1149/cell`) or its metadata object (`…/crop1149/cell/zarr.json`).
  **Prefer the `zarr.json` form in a binding**: it is an object with validators, the directory URL is not (on S3
  it answers 404). One url is one image. Several urls need `grid` and must be alike: the same axes, data type,
  fill value, length along `c`, and the same annotation type, class name and encoding (or none of them an
  annotation). A URL that is a level array (`…/cell/s0`) raises and names the group to bind instead; a Zarr v2
  store has no `zarr.json` and raises `FileNotFoundError`.
- **Axes.** The multiscale's `axes`, in storage order: distinct names from `c z y x` that include `y` and `x`; a
  `c` axis stays. An image with a `t` axis is not read (`ome-zarr3-http-grid-krokicki-319` reads those).
- **Voxel size.** The level's `coordinateTransformations` `scale` (then the multiscale's own), in nm by each
  spatial axis's `unit` (`angstrom` … `meter`); `None` when a scale or a known unit is missing.
- **Level array and codecs.** As `ome-zarr3-http-grid-krokicki-319`: `zarr_format: 3`; `bool`, integer and float
  data types; a `regular` chunk grid; `default` or `v2` chunk keys; a plain chain `[transpose …] bytes [blosc |
  gzip | zstd | crc32c …]` or one `sharding_indexed` around such a chain with `index_codecs` `[bytes]` or
  `[bytes, crc32c]`, index at the `end` or the `start`. Checksums are verified. Anything else raises at open,
  naming what it met.
- **Annotation.** Read from the level array's `attributes.cellmap.annotation`, else the image group's (which has
  the type and encoding but no counts: the coarser levels `s1…` of CellMap crops state none, so they need
  `params.unknown`). The `type` must be `semantic_segmentation` or `instance_segmentation` and the `encoding`
  whole numbers with `absent` 0 (and `present` another value); anything else raises, showing what the file says.
- **Reads.** `open_array` reads each image group's and its level's `zarr.json` (and the grid's two). `read`
  decodes the chunks under its region that lie inside an image, each whole, and keeps up to 256 MiB of decoded
  chunks per array. Of a shard, the index is read once and then each inner chunk needed, by range. A chunk or
  shard the server answers **404** for, and an inner chunk the index marks as missing, read as `fill_value`.
  Everything outside the images costs no request and reads as `fill_value`, 0 for an annotation. A
  `semantic_segmentation` read that meets a value its encoding does not name raises, listing the values.
- **Access.** `plane` when one y-x plane of the presented array lies in at most 64 chunks (inner chunks, when
  sharded) that decode to at most 256 MiB and has at most 2²⁸ pixels (the largest plane the harness reads
  whole); otherwise `chunk`. The example's labels are `plane` (a 200×200 crop is 16 inner chunks a plane; the
  rest of the 9038×18005 plane is filled in), its EM level is `chunk`.

## Params

All optional; a binding gives a reason for each one it sets. None needs `harness describe`: a value that does not
fit raises an error that lists what the images have, and `harness smoke` shows it.

- `grid`: URL of another OME-Zarr 0.5 image, normally the raw the label pairs with: its group or the group's
  `zarr.json` (its first level), or one of its level arrays (`…/em/fibsem-uint16/s1`). The opened array then has
  the **grid level's shape on the spatial axes**. Voxel `i` of an axis lies at `scale · i + translation`, so
  voxel 0 of each url sits at grid index `(translation − grid translation) / scale`. Open raises unless each
  url's level has the grid's spatial axes, the same scale (to 1 part in 10⁶) and a whole-voxel shift (to 10⁻⁴
  voxel); when an image lies wholly outside the grid; and when two urls overlap on it.
  **How to choose it:** give the raw's group url, the one the raw entry has. If the scales do not fit, the error
  lists every level of both images by index with its path, scale and translation: set `level` to the url level
  with the grid's scale, or name the grid's level array. Nothing is resampled. Required for several urls.
- `level`: 0-based index into the multiscale's `datasets` of every url; default 0, full resolution. To see the
  levels, bind an index the image cannot have (`level: 99`).
- `unknown`: what the voxels of the encoding's `unknown` value read as.
  - `absent`: 0, like everything outside the annotated block, which is not annotated either.
  - `keep`: as stored (255), a class of its own next to 1. For `semantic_segmentation` only, and the binding's
    `segmentation_type` is then `semantic`, not `binary`; an `instance_segmentation` refuses it, because 255
    would be one more object.

  **How to choose it:** leave it out. If a url has unknown voxels, or does not say how many, open raises and
  lists each url's `complement_counts`; then set it, with the reason. Without it, a read that meets an unknown
  voxel all the same (the counts were wrong) raises instead of returning it. It is an error on an image that is
  no annotation, or whose encoding has no `unknown`.

**Which class to bind:** bind the crop group itself (`…/crop1149/zarr.json`) once; the error lists the classes
with something annotated, e.g. `ecs (semantic_segmentation, complement_counts {"absent": 6291001, "present":
1708999, "unknown": 0} of 8000000 voxels); cell (instance_segmentation, complement_counts {"absent": 1708999,
"unknown": 0} of 8000000 voxels)`. A `semantic_segmentation` holds 0 and 1 and is bound `binary` (or `semantic`
with `unknown: keep`); an `instance_segmentation` is bound `instance`. The listing asks for two small objects per
class name (about 80 requests for the example's crops).

## Known limits

- **Outside a placed crop, "not annotated" reads as background.** With `grid`, the label is 0 on the rest of the
  raw's grid, and a crop drawn there has an empty label although the structures are in the raw. The label is
  valid only inside its blocks. `harness crop` aims every other crop at an annotation and finds them because the
  label is `plane` access; a box that straddles a block's edge is labelled on the block's side only.
- **Moved instance ids are not the stored ones.** With several urls of an instance class, id `i` of the n-th url
  is `i + n · 256` (for uint8), so the array's dtype is wider than the record's. One url keeps ids and dtype.
  Ids of 64-bit arrays cannot be moved: several such urls raise, bind them in separate entries. The same object
  cut by two adjoining crops has two ids, as in the files.
- **`complement_counts` are trusted at open**, and checked only where a read goes: an unknown voxel or a value
  outside a semantic encoding raises at that read (a crop job loses that crop and reports it).
- **`all` is not interpreted.** A crop's `all` array states no encoding and no names for its ids; it reads as
  stored, 255 included if it holds it.
- **Voxel centre or corner.** The placement compares two levels of the same scale, so it holds under either
  reading of `translation` as long as both images use the same one (CellMap's do).
- **Only the `zarr.json` objects are in the binding's `urls`.** The levels' `zarr.json`, the chunk and shard
  objects and the `grid` image are read through `io` (counted, host-checked) but not prefetched, so an offline
  re-stage from the cache cannot reach them.
- **Ranges are fetched in `io`'s 1 MiB blocks**, so a small inner chunk costs up to 1 MiB of its shard.
- A server that answers 403 instead of 404 for a missing key makes an unwritten chunk an error.
- CRC-32C is computed in Python (no allowed dependency has it): about 0.1 s per MiB on chunks whose chain ends
  in `crc32c`, as the example's EM.
- No `t` axis, no `c` or z plane param; one level per array; the first multiscale only; no plates or wells; only
  `scale` and `translation` transformations; OME-Zarr 0.4 and earlier (Zarr v2) are not read.

## Example

`examples/jrc-mus-heart-4-cellmap-fib-sem-organelles.yaml`: CellMap `jrc_mus-heart-4` on
`janelia-cosem-datasets.s3.amazonaws.com`. Raw `em/fibsem-uint16`, level `s0`: `zyx` 6705×9038×18005 uint16,
8 nm, 1024³ shards of 64³ inner chunks (bytes, zstd, crc32c). Labels: the classes `cell` (instance) and `ecs`
(semantic, bound binary) of the four ground-truth crops `crop1149`, `crop1150`, `crop1152` (200³) and `crop1151`
(500×100×300), uint8 in 64³ inner chunks, each class one array with `grid` = the raw's group. They open as
6705×9038×18005, `plane` access, with the crops at raw index (5500, 2550, 15350), (3500, 2800, 9700),
(4730, 4820, 9700) and (2950, 3700, 4650). The crops name 35 to 46 classes each; only `cell` and `ecs` hold
anything, and every bound array states `unknown: 0`, so the binding sets no `unknown`.

Tested on that data:

- `harness smoke`: ok, 0.3 MB; its one warning is the `cell` label's uint16 against the record's uint8 (the
  moved ids).
- `harness crop --n 4`: 4 crops, none rejected for content, 67 MB; the two aimed at an annotation landed in
  crop1151 (z 5130) and crop1152 (z 2987), and in their `harness preview` overlays the outlines follow the cell
  borders of the EM, inside the block. `harness verify` found the PNGs and boxes in order; its only complaint,
  `crop.json has no licence`, is the issue's record, which states none.
- Read through the label arrays, each crop's whole block has exactly the `absent` count its `complement_counts`
  state (cell: 1,708,999, 3,082,541, 684,488 and 1,616,537 zeros; ecs: 6,291,001, 4,917,459, 14,315,512 and
  6,383,463, with `present` the rest), equals `ome-zarr3-http-grid-krokicki-319`'s read of the same crop voxel
  for voxel (cell after the ids are moved back), and a shell of 8 voxels around it is 0. The cell ids are 1–31,
  257–289, 513–517 and 769–771. A plane outside the crops is 0 at no request. The raw's 64³ block at crop1149's
  origin has the record's range 37647–38425 and median 38007.
- The errors on this store: the crop group and `crop1149/mito` (404) list the classes as above; `unknown` on
  `cell` with `keep`, on `all`, and with a value that is no choice; `cell` with `ecs` as one array; two urls
  without `grid`; `level: 1` on the grid's `s0` (the scales differ, both images' levels are listed) and on the
  grid's `s1` (the crop's `s1` states no counts, so open asks for `unknown`; with `absent` it opens as
  3352×4519×9002 at 16 nm and holds 0 and 1).

No file of this dataset holds an unknown voxel, so that path was tested on stores written by zarr-python 3.4 and
served by a local range server: semantic crops with 255 (open refused without `unknown`; `absent` reads 0, `keep`
255, voxel for voxel against the written arrays); counts that say 0 over data that holds 255, and a value
outside the encoding (both raise at the read, not elsewhere); missing counts; an unwritten array with
`fill_value` 255; instance crops of uint8 and uint16 with 255 (ids moved by 256 and 65536, `keep` refused),
uint64 (several urls refused, one read); an encoding without `unknown`, with `absent` not 0, and an unknown
type; unlike urls; overlapping crops; a crop group's listing with held, empty and missing classes (a class name
that is not a plain word is not asked for); a `c` axis and a `t` axis; sharded and unsharded arrays.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
