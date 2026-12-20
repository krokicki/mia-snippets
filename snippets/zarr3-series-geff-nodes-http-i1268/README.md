# zarr3-series-geff-nodes-http-i1268

Reads a **time series kept as one Zarr v3 array** over plain HTTP(S) as one array with its `t` axis, and marks
the **nodes of a GEFF graph** on that array's grid as a label with the same frames. Written for issue 1268
(`Emulated-Inc/lintrack` on Hugging Face: 3D+t recordings of a developing zebrafish with sparse cell tracks):

```
data/train/t101.zarr/zarr.json            group: attributes.multiscales (not under attributes.ome), datasets[0]
                                          path "0", scale [1.0, 1.625, 0.40625, 0.40625], no axes
data/train/t101.zarr/0/zarr.json          array: (100, 64, 256, 256) uint16, chunks (1, 64, 256, 256),
                                          bytes + blosc (zstd, bitshuffle), no dimension_names
data/train/t101.zarr/0/c/<t>/0/0/0        one chunk a timepoint, 100 objects
data/train/t101.geff/zarr.json            group: attributes.geff (geff_version 1.1, axes t z y x, scale as above)
data/train/t101.geff/nodes/ids            (654,) uint64
data/train/t101.geff/nodes/props/{t,z,y,x}/values   (654,) int64 each: voxel indices into t101.zarr/0
data/train/t101.geff/edges/ids            (626, 2) uint64 source, target: not read
data/test/e201.zarr ...                   the same arrays of another specimen, without graphs
```

`zarr3-array-http-i714` reads such an array one timepoint at a time (`params.t`) and
`ome-zarr3-http-krokicki-36` refuses the group (no `attributes.ome`); neither presents the series, and no snippet
read a GEFF graph. Existing bindings of both stay as they are; this snippet supersedes neither.

## Urls

- **One url is a raw**: the array, as its directory (`.../t101.zarr/0`) or its `zarr.json`
  (`.../t101.zarr/0/zarr.json`). Bind the `zarr.json`: it is an object with validators, and the directory url
  answers 404 on Hugging Face.
- **Two urls are a label**: a GEFF graph (`.../t101.geff` or its `zarr.json`) and the array its raw entry reads,
  in either order. They are told apart by their `zarr.json`: the array has `node_type` array, the graph is a
  group with `attributes.geff`. Of the array a label reads the metadata only, never a chunk.

Any other number of urls, two arrays, two graphs, or a url that is neither raises an error that says what each
url is. An image group (`.../t101.zarr`) is refused with the urls of the arrays its `multiscales` name. No globs.

## The series and its frames

The array is presented whole, in the order `t c z y x` of the axes it has (transposed where the store keeps
another order): the tested arrays are `tzyx`, 100 × 64 × 256 × 256. A region names one frame.

**The order of the frames is the index on the array's t axis**, which is what the store itself says: frame `i`
is the chunk row `c/<i>/...`. No file name is sorted. **Frame `i` of a label is the nodes whose `t` property
equals `i`**: the graph's `t` axis is the same index (its GEFF axis has no unit, no offset and the array's scale
of 1; t101's nodes are at t 0..99 of the array's 100 frames). A frame without nodes is empty, not left out.

## Axes and voxel size, and how the params are chosen

Neither param needs `harness describe`.

- **Axes** come from `params.axes`, else from the `axes` of the image group one directory above the array (its
  `multiscales`, under `attributes.ome` as OME-Zarr 0.5 has them or under `attributes` itself as these stores
  do), else from the array's `dimension_names`. The tested stores state none of these, so open raises
  `... does not say what its 4 axes are: shape [100, 64, 256, 256], dimension_names None; the group above it
  names it in multiscales with axes None and scale [1.0, 1.625, 0.40625, 0.40625]. Set params.axes ...`.
  **`axes: tzyx`** is from the dataset's `data/README.md` ("a single array at path `0/` with shape (T, Z, Y, X)").
- **Voxel size** is the group's `scale` for the array (the dataset's `coordinateTransformations`, times the
  multiscale's own where it has one) in the unit its axes name. The tested groups name no unit, so without a
  param `voxel_size_nm` is `None`. **`unit: micrometer`** says what the scale is in, from the same README ("z=1.625,
  y=0.40625, x=0.40625 micrometers per voxel ... also recorded in each store's OME-NGFF attributes"); the voxel
  size is then z 1625, y 406.25, x 406.25 nm, the record's. `unit` is refused where the file names its units
  itself or has no scale, and an unknown unit raises an error that lists the ones read.

A label takes the params of its raw entry: it is on the same grid and reports the same voxel size.

## The label

- **Axes** `tzyx` (the array's without `c`), the array's shape. **Values**: 0, and at each node's voxel the
  node's **id** from `nodes/ids`. One voxel a node: the graph states a centroid and no extent. In this dataset an
  id is `(t + 1) * 1,000,000 + n`, so every (cell, frame) has its own id and the same cell has another id in the
  next frame; the edges that link them are **not read**, a voxel grid has no place for them.
- **dtype** `uint32`, or `uint64` when an id passes 4,294,967,295 (here the largest is 100,002,756).
- **Access** `plane`: the node arrays are read once at open (13 small objects, about 10 kB for one graph, all
  served by huggingface.co itself); painting a region costs no bytes, so a plane can be searched for a node.
  `read` paints the region it is asked for and keeps nothing.
- **Where a node goes**: the voxel `nodes/props/<axis>/values` name, per axis of the array, paired with the
  graph's axes **by name** (t, z, y, x). Integer properties are taken as they are; a float property goes to the
  voxel whose centre is nearest (`floor(v + 0.5)`).
- Annotations are sparse (the dataset's README: "not every cell in every frame is labeled"): 2 to 12 nodes a
  frame in t101, in a volume of 64 planes. Background means "no annotated centroid here", not "no cell".

Refused at open, each with what the files hold:

- a graph with no axis (or, without `axes` metadata, no node property) named as an axis of the array: the error
  lists the graph's axes and node properties;
- a graph axis in a physical unit (anything but null, pixel, voxel, frame), with an offset, or with a scale
  other than 1 that is not the array's: its values would not be indices into this array;
- a node outside the array (the error counts them and gives the span of the nodes beside the array's), an id
  of 0 or below, an id on two nodes, and two nodes in one voxel: one would be lost. None of these occurs in any
  of the 28 graphs of the dataset.

## What a read costs, and the hosts

`access` is from the chunk grid: `frame` where a chunk holds every plane of a timepoint (the tested arrays: any
box of frame `t` costs the object `c/<t>/0/0/0`, 3.1 to 3.4 MB for the three whose size was asked), `file` for
such an array without `t`,
`plane` where a chunk holds one whole plane, else `chunk`. The chunks under a box are asked for in one
`io.read_many` call (one at a time on a harness without it) and the decoded ones are kept, most recently used
first, up to 256 MiB, so the crops of one frame decode it once. A chunk the host answers 404 for was never
written and reads as `fill_value`. Chunk keys come from the metadata; nothing is listed.

**Hosts.** `huggingface.co` serves every `zarr.json` and the graph's arrays itself. The image chunks are
Xet-stored: `huggingface.co` answers each with a redirect to **`us.aws.cdn.hf.co`**, which the job must be
granted as well. Without it a raw opens and its first read raises `HostNotAllowed`.

## Known limits

- A regular chunk grid with a chunk an object; codecs `transpose`, `bytes`, `blosc`, `zstd`, `gzip`. Shards
  (`sharding_indexed`), `crc32c` and Zarr v2 are refused with what was found.
- One array a url. A multiscale group's coarser levels are not offered as `scales` (the tested groups have one
  level).
- A `c` axis stays an axis; there is no param to pick a channel or a timepoint.
- GEFF: `nodes/ids` and the `values` of the axis properties only. A `missing` mask beside an axis property is
  not looked for (GEFF gives a node a value on every axis, as far as I read its specification); other node
  properties, edges and their properties are not read. Tested on `geff_version` 1.1.
- Every node array is read whole at open; a graph of millions of nodes costs that at each open.

## Tested on

`hf-emulated-inc-lintrack-zebrafish-cell-tracking`, from a job granted `huggingface.co` only:

- **Labels, on the real files**: all 28 train graphs open against their arrays through the harness's `io`
  (24,523 nodes, 356 to 1571 a graph, `tzyx` 100 × 64 × 256 × 256 `uint32`); every frame of each was read. For
  t101 and t128 the 100 frames, and planes and boxes of them, equal an array painted from the same node objects
  fetched and decoded outside the snippet (654 and 517 nodes).
- **Raws, metadata on the real files**: t101, t128, e201 and e218 open as `tzyx` (100, 64, 256, 256) `uint16`,
  access `frame`, voxel size z 1625, y 406.25, x 406.25 nm.
- **Raw voxels were not read from the real files.** `harness smoke` on the example binding opens the four
  arrays and then stops at the first chunk: `host 'us.aws.cdn.hf.co' is not allowed`. The chunk reader was
  tested instead on stores written by zarr-python 3.4 and served by the harness's range server: the tested
  layout and codecs (tzyx, a chunk a frame, bytes + blosc zstd bitshuffle, `multiscales` without axes, a chunk
  left out), a store kept x y z t behind a `transpose` with big-endian `bytes` and `zstd` in several chunks a
  box, a `tczyx` store with `gzip`, and an array without a group; regions with steps and negative indices equal
  numpy's. So **that the nodes lie on nuclei of the real image was not looked at**: it rests on the dataset's
  README (integer voxel centroids of the same sample) and on the nodes of all 28 graphs lying inside their arrays.
