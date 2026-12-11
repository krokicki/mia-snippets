# n5-zip-dataset-krokicki-208

Reads one dataset of an **N5 container that is a directory inside a zip**: the container's `attributes.json`,
each dataset's `attributes.json` and every block are zip members. Written for issue 208 (Zenodo 3675220,
`membrane.zip` and `cuticle.zip`), where no snippet read N5: `ome-zarr2-zip-i303` looks for `.zarray`.

- **URL.** Exactly one: the container's `attributes.json`, `<zip url>::<root>.n5/attributes.json`. The
  directory (`<zip url>::<root>.n5`) opens the same container, but **prefer the `attributes.json` form in a
  binding**: it is a file member of the zip, and `harness fetch` fetches every binding URL. No globs.
- **`dataset`.** The dataset's path under that root, e.g. `volumes/raw/s1`. Two arrays of one container (a
  raw and its label) have the same URL and differ in `dataset`. It may be left out only when the URL's
  directory is itself a dataset.
- **Axes.** N5 counts its dimensions x, y, z (`dimensions` `[628, 628, 130]` is 130 planes). The array is
  presented reversed, `zyx` with shape `(130, 628, 628)`, and `yx` for a dataset of two dimensions. Inside a
  block x runs fastest. Any other rank raises at open.
- **dtype.** `dataType` `uint8` … `uint64`, `int8` … `int64`, `float32`, `float64`. Blocks are big-endian; the
  array reports and returns the native byte order.
- **Blocks.** Member `<dataset>/<x>/<y>/<z>` is one block: a header (mode, rank, the block's own size) and the
  values, compressed as a whole by `compression.type`: `raw`, `gzip` (a gzip member or, with `useZlib`, a zlib
  stream), `bzip2`, `xz`, `zstd` or `blosc`. A block is read at the size its header gives: one at the array's
  far edge is usually cut there (the example's files hold `[256, 256, 15]` blocks in a `[256, 256, 25]`
  grid for the last 15 of 40 planes), one written at full size is cut by the snippet. Only default-mode blocks are
  read; a varlength or object block raises, as does a block whose decoded length is not its header's.
- **Missing blocks.** A block the zip has no member for was never written and reads as 0. N5 has no fill
  value, and a writer may leave out a block that is all zero, so this is ordinary: in the example,
  `cuticle/train_data_01.n5/volumes/raw` has 124 of its 128 blocks. Whether a member exists is read from the
  zip's directory and costs no request.
- **Voxel size.** `pixelResolution` (`{"dimensions": [x, y, z], "unit": "nm" | "um" | "mm" | …}`, the
  attribute the N5 viewers write) converted to nm, else `None`. N5 itself defines no resolution attribute, and
  a bare `resolution` list has no stated unit or order, so it is not read. The example's datasets have
  neither and report `None`.
- **Offsets are reported, not applied.** `offset`, `global_offset` and any other attribute are not part of
  N5 and do not move the array: it is presented on its own voxel grid from index 0. The error that lists a
  container's datasets shows each dataset's `offset` and `global_offset` as stored, and the opened array
  carries the whole `attributes.json` as `.attributes`. Whether two datasets of equal shape are also the same
  voxels is the binder's check; see the example for how it was made here and what these offsets turned out
  to mean.
- **Access.** `chunk`, or `plane` when one block spans the whole yx plane. `open_array` reads the zip's
  directory (`io.list`, cached by the harness) and the dataset's `attributes.json`; no block. `read` gets the
  block members its region intersects, each whole: by range when the zip stores the member, staged through
  `io.fetch` when it is deflated (the example's zips hold both kinds). Up to 128 MiB of decoded blocks are
  kept per array, and always the last one.

## Params

- `dataset` (see above). How to choose it: bind the container's URL with no `dataset`, or any wrong one, and
  run `harness smoke`. The error names what the container offers, as the array would be presented:

  ```
  KeyError: "params.dataset is missing: no dataset of https://zenodo.org/records/3675220/files/membrane.zip::membrane/train_data_membrane_01.n5;
  datasets (data type, shape as presented, attributes as stored):
  volumes/labels/segmentation/s1 (uint64, zyx [130, 628, 628], offset [2750, 6500, 9500], global_offset [2750, 6500, 9500]);
  volumes/raw/s0 (uint8, zyx [130, 1256, 1256], offset [2734, 12871, 18871], global_offset [2734, 12871, 18871]);
  volumes/raw/s1 (uint8, zyx [130, 628, 628], offset [2734, 6435, 9435], global_offset [2734, 6435, 9435]);
  volumes/raw/s2 (uint8, zyx [193, 826, 826], offset [64, 256, 256], global_offset [1303, 2962, 4462]);
  volumes/raw/s3 (uint8, zyx [97, 413, 413], offset [32, 128, 128], global_offset [651, 1481, 2231])"
  ```

  A label pairs with the raw of its own shape (here `raw/s1`, not `raw/s0`). The list costs one small request
  per `attributes.json` under the root (the first 40). When the URL names no container, the error lists the
  zip's N5 roots instead (the topmost directories holding an `attributes.json`), from the zip's directory.
- `background` (optional, for labels): the stored values that mean "no object", each returned as 0, as a
  list, e.g. `[-1, 0]`. Each is a whole number the dataset's `dataType` can hold, or the word `max` for its
  largest value; a single value may be given without the brackets. It has the meaning it has in
  `hdf5-zip-member-krokicki-103`.

  How to choose it. Bind the label without it and run `harness describe --binding`. A label with a negative
  `id_min`, or one that should be sparse and measures `fraction_nonzero` 1.0 with the same extreme id on
  every plane, stores a value other than 0 for "nothing here": name it. The example's cuticle labels are
  int8 with -1 on a 64-pixel margin that was not annotated, 0 for no cuticle and 1 for cuticle; read as
  stored the margin is an object, with `background: [-1, 0]` it is 0.

  What is refused: a value the `dataType` cannot hold, or any background on a float dataset, at open, with
  the range it takes; and at read, a region that holds 0 as well as a named nonzero background, unless 0 is
  named too (`[-1, 0]`). The snippet cannot tell from the file whether that 0 is a second way of saying "no
  object" (it is, in the example, and for every block the zip does not hold) or an object's id. Naming only
  `0` changes nothing.

## Known limits

- **A block is fetched and decoded whole**, so a patch costs the blocks it touches: up to four
  `[256, 256, 25]` blocks for a 256×256 patch of the example's membrane and cuticle volumes (0.2 to 0.8 MB
  each in the zip for raw), 25 of the `[64, 64, 58]` blocks of `cuticle/train_data_05.n5`. Each block is at
  least one request, and Zenodo limits requests per minute; `io` waits when the limit is near.
- **Only the URL's member is in the binding's `urls`.** The dataset's `attributes.json` and the block members
  are read through `io` (counted, host-checked, the zip's validators recorded) but are not prefetched by
  `harness fetch`, so an offline re-stage from the cache cannot reach them.
- **Offsets and scales are not applied.** A label at one scale is not resampled onto a raw at another, and an
  array is not shifted by its `offset`. The scales of a multiscale group (`s0`, `s1`, …) are separate
  datasets, each bound by name.
- **No lz4** (N5's lz4 is lz4-java's framed block stream, which nothing on the allowlist decodes), no
  varlength or object blocks (label multisets), no datasets of four or more dimensions (N5 does not say
  which is the channel), no N5 inside a zip inside a zip, and no N5 on a plain HTTP directory or bucket (the
  blocks that exist are found in the zip's directory).
- `background` is the binding's claim; the snippet checks only that the `dataType` can hold it and that it
  merges no stored 0 unasked.

## Example

`examples/zenodo-3675220-platynereis-em-training-data.yaml`: Zenodo 3675220, four zips of training blocks cut
from one SBF-SEM volume of a *Platynereis* larva. The nuclei and cilia blocks are HDF5 members and stay with
`hdf5-zip-member-krokicki-103`, as the issue's draft bound them. This snippet reads the other two zips:

| zip | containers | datasets bound | as presented |
|---|---|---|---|
| `membrane.zip` | `membrane/train_data_membrane_0{1..9}.n5` | `volumes/raw/s1` (uint8) and `volumes/labels/segmentation/s1` (uint64, cell ids) | zyx 130×628×628 (03: 130×878×628, 09: 120×1280×1280), blocks `[256, 256, 25]` |
| `cuticle.zip` | `cuticle/train_data_0{1..5}.n5` | `volumes/raw` (uint8) and `volumes/labels/segmentation` (int8 -1/0/1; 05: uint32 0/1) | zyx 40×2048×2048, 100×1024×1024, 75×1024×1024 (twice), 58×1056×1056 (blocks `[64, 64, 58]`) |

All are gzip (level 5); file members are deflated or stored, both in one dataset. `harness smoke` of
the whole binding (31 raws, 29 labels, 14 of each through this snippet) is `ok` with no errors; its warnings
are label dtypes the record did not sample (int32 nuclei, the uint32 cuticle block).

What was checked on the data, beyond smoke and `harness describe --binding` of the 28 N5 arrays:

- **Membrane labels lie on raw/s1, index for index.** In block 01, planes 50–74, the mean of the raw on the
  borders between label ids is 131.3 with no shift, against 170.6 over the labelled part: the borders are on
  the dark membranes. One pixel along the diagonal gives 133.6 and 134.6, one plane up or down 134.1 and
  135.0, and y and x swapped 173.1. So zyx is the right order and the two arrays share a grid.
- **What the offsets mean.** They are stored z, y, x (z is equal in `raw/s0` and `raw/s1`, y and x halve),
  although N5's own `dimensions` are x, y, z. The label's offset is 16, 65, 65 further in than `raw/s1`'s,
  yet both arrays have one shape, and the label is nonzero in y and x 64..563 exactly, on planes 39, 65 and
  91 and not on 13 or 117. Its offset is the corner of the 500×500 labelled interior, to within one voxel,
  not of the array. An array shifted by it would be wrong, which is why the snippet reports offsets and
  applies none. Blocks 07–09 have none; 09 is labelled throughout.
- **Cuticle labels.** On the middle plane of blocks 01–04, -1 fills exactly the 64-pixel margin, 0 the rest
  that is not cuticle, and 1 the cuticle (1–5 %); with `background: [-1, 0]` each plane measures one id.
  Drawn over the raw of block 01, plane 20, the outline of 1 follows the scalloped band at the animal's
  surface.
- **Crops.** `harness crop --n 8` over the 14 N5 raws made 8 crops (6 membrane, 2 cuticle; 5 more draws fell
  on the unlabelled margins and were rejected as unlabelled), 67.5 MB fetched. In their previews the borders
  of the cell ids run along the membranes and the outline of the cuticle label along the cuticle.
- **Missing blocks are zeros.** `cuticle/train_data_01.n5/volumes/raw` lacks blocks `0/0/0`, `0/0/1`, `1/0/0`
  and `1/0/1`; that corner reads as 0, as do the rows stored beside it. The label datasets of blocks 02–04
  lack one to three blocks each.

Everything else (the other data types and compressions, blocks written at full size at the edge, two
dimensions, stored members, steps and negative indices in `read`, which members a read asks for, `background`,
`pixelResolution`, and every error) was checked against containers written block by block from the N5
specification, zipped, over a local range server: 34 cases.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
