# swc-traces-tiff-stack-voxels-i673

A label only. Draws traces kept as **SWC files** onto the grid of the **one multi-page TIFF stack** they were
made in, as a `zyx` instance label, where the SWC coordinates are **voxels of that stack** and no file transforms
them. It is `swc-traces-tiff-stack-voxels-krokicki-402` (which it supersedes: with no new param set it draws what
402 draws) with two things added for **blocks cut out of a larger trace**:

- `whole_numbers`: whether a whole number of the SWC is the corner of its voxel (402's reading, the default) or
  its centre;
- `tolerance`: nodes that lie a rounding error outside the grid are brought to the nearest voxel inside instead
  of refusing the whole file.

Written for Zenodo 15589145 (PointTree training blocks; 18 blocks in one zip, every member deflated):

```
dataset_for_training.zip
  raw_image/<1-18>.tif    512 pages of 512 x 512 uint16, uncompressed; no calibration
  mask/<1-18>.tif         uint8, LZW: a graded image rendered from the skeletons (not read by this snippet)
  swc_file/<1-18>.swc     4,773 to 116,039 lines of `id type x y z radius parent`, no `#` line
```

```
32725 0 356.7 296.81 0.0225 0 32724
32726 0 356.85 297.275 -0.0025 0 32725        <- 0.0025 voxel below z = 0
32727 0 356.95 297.685 -0.0075 0 32726
```

`swc_file/12.swc` has 4 such nodes among its 57,238, at most 0.0075 below z = 0; 402 refuses the file for them.
A trace is a line through points, not a volume: the label says which voxels a traced axon passes through, not how
wide it is.

## Urls

Told apart by what they hold, so in any order:

- **exactly one TIFF**, the stack the label pairs with (TIFF or BigTIFF magic in its first 4 bytes). It is read
  for its grid only, never a pixel: the chain of page directories is walked from the header. The grid is
  `(pages, rows, columns)`. No TIFF library is used, so nothing depends on how one groups pages into series. A
  TIFF that is a deflated zip member (these are) cannot be read by range and is fetched whole; it is the member
  the raw's reader fetches, so a job that binds both pays for it once.
- **one or more SWC files** (any text): plain urls, zip members (`<zip>::swc_file/12.swc`; a deflated member is
  fetched whole) or a glob over a zip's members (`<zip>::*.swc`, in name order).

The error of a wrong set says how each url was read.

## The mapping

x is the column, y the row and z the page of the TIFF as stored, counted from 0 as the array is indexed. No param
changes that. `whole_numbers` says where a whole number lies in its voxel:

| `whole_numbers` | voxel `i` spans | a node marks | the grid of `n` voxels holds |
|---|---|---|---|
| `corner` (default) | `[i, i + 1)`, centre at `i + 0.5` | `floor(x)` | `0` to below `n` |
| `centre` | `[i - 0.5, i + 0.5)`, centre at `i` | `floor(x + 0.5)` | `-0.5` to below `n - 0.5` |

The two differ by half a voxel: half of all nodes land in the neighbouring voxel on each axis. Neither is 1-based
(MATLAB's convention, voxel 1 centred on 1.0, is `floor(x - 0.5)` and is not offered).

**A node outside the grid refuses the file**, which is what a trace of another stack, coordinates in um or a
scaled copy of the stack give. With `tolerance` above 0, a node at most that many voxels outside (on every axis)
is first brought to the nearest point of the grid, which puts it in the voxel on the face it left by; its edges
are drawn from there. A node further out still refuses the file. The tolerance is at most 1 voxel: a node more
than a voxel outside is not a rounding error.

## The SWC files

- Every line that is not blank and does not start with `#` is a node: `id type x y z radius parent`, separated
  by white space; further fields are ignored. `id` and `parent` are whole numbers, `parent` is -1 at a root (a
  file may have several: the tested ones have 9 to 250). `type` and `radius` (both 0 on every line of the tested
  files) are not used.
- `#` lines are comments. One is looked at: `# OFFSET x y z` with a number other than 0 refuses the file, since
  such nodes are not voxels as they stand (`swc-skeletons-tiff-grid-krokicki-101` reads those, with a transform).
- Blank lines, CRLF line ends and a BOM are accepted.

## The array

- **Axes** `zyx`, shape `(pages, rows, columns)` of the TIFF. `uint16` (`uint32` past 65,535 files). Access
  `plane`: everything is read at open and a plane costs no bytes, so the harness can search a whole plane for a
  mark. `read` paints the region it is asked for.
- **Values.** 0 for background, otherwise the 1-based position of the trace's file among the SWC urls (after a
  glob is expanded). One SWC url gives a label of 0 and 1, whatever number of trees the file holds. Where two
  traces meet in a voxel the lower id keeps it. Background means "no traced axon here".
- **Voxel size**: none. An SWC states no unit and this snippet reads no calibration from the TIFF.

## Params, and how each is chosen

None is a fact to look up with `harness describe`. Anything that is not one of the values named raises an error
that names them.

- `edges` (default `false`). `false`: a node marks its voxel. `true`: every voxel that the straight line from a
  node to its parent passes through is marked too, so a trace is a line connected face to face. Choose `true`
  when the label should be the traced path, `false` for exactly the annotated points.
- `whole_numbers` (default `corner`). No file states it, so it is chosen from evidence, strongest first:
  1. **Where the image is.** Fetch one stack and its SWC and average the raw at `floor(x)` and at
     `floor(x + 0.5)` of every node: the right reading is clearly brighter (here 762 against 467). A deposit that
     ships an image rendered from the traces (a mask, a probability image) says it more sharply still.
  2. **Nodes at the edge.** The error for a node outside counts the nodes outside under each reading and how far
     the farthest is. Nodes a little below 0 that `centre` holds (as here), or nodes between `n - 0.5` and `n`
     that only `corner` holds, point to that reading. It is a hint, not a measurement: a trace that stops short
     of the edges fits both.
  3. What the tracing tool documents.
- `tolerance` (default 0, a number of voxels up to 1). Set it when the error for a node outside reports a few
  nodes a small fraction of a voxel outside and `whole_numbers` (try it first) does not hold them: the error's
  "the farthest ... voxel outside" is the smallest value that admits the file, and can be used as printed. Leave
  it at 0 otherwise, so that a trace that does not belong to the stack is refused. It never changes a node that
  is inside.

## Refused, at open

Each error names the file and, where there is one, the line.

- **A node outside the grid** (further than `tolerance`). The error gives the grid, how many nodes are outside
  and how many of them beyond the tolerance, the first of those, how far the farthest is, the range the grid
  holds under the chosen `whole_numbers`, the range of the file's nodes on each axis, how many nodes are outside
  under each `whole_numbers` and the tolerance that would admit them (or that none may).
- `edges`, `whole_numbers` or `tolerance` of a value that is not one of theirs.
- Urls that are not one TIFF and at least one SWC; a url that is neither TIFF nor text.
- A TIFF whose pages are not all of the first page's rows and columns (a pyramid, a thumbnail page), or whose
  chain of page directories loops or leaves the file.
- An SWC with no node, a node line with fewer than 7 fields or an id or parent that is not a whole number,
  coordinates that are not finite, a node id used twice, a parent that is not a node of the file, a non-zero
  `# OFFSET`.

## Known limits

- **One page per z plane.** The page count is the z size. A stack whose planes share one page directory (ImageJ
  over 4 GiB) or whose pages are channels or time points gets a grid that is not its raw's, and the harness
  refuses the pair by shape.
- **Counting the pages needs the file's page directories**: by range where the server and the container allow
  it, otherwise the whole file (a deflated zip member: 115 MB for one of these raws, 269 MB inflated).
- **A tolerated node is moved, not left out**: it stays on the trace, in the voxel at the face. Its distance
  from where the file put it is at most `tolerance` on each axis.
- `whole_numbers` is one choice for all three axes and all SWC urls of a label.
- One id per file; an SWC holding several trees is one id. `type` and `radius` are not read: the label is one
  voxel wide.
- Straight edges: the line between two nodes is the tracer's approximation of the axon. A line exactly through
  a voxel edge or corner takes the faces in the order x, y, z, through a voxel it only touches.
- All traces are parsed and kept at open (116,039 nodes for the largest tested file, 0.3 s with its edges).
- Not re-read on 402's deposit (Zenodo 5012116): the default path is 402's code, and a synthetic test compares
  the two snippets' arrays on the same files, with and without `edges`.

## Tested on

`examples/zenodo-15589145-pointtree-axon-training-blocks.yaml`: the 18 blocks as 18 raws
(`tiff-zip-member-i566`, zyx 512 x 512 x 512 uint16) and 18 labels, each the block's TIFF and its SWC with
`edges: true, whole_numbers: centre`. The label of block 12 (index 11) follows that of the ordinary blocks 1 to
11 and is followed by block 13.

Blocks 12 and 13 (raw, mask and SWC) and the SWC files of all 18 blocks were fetched and measured.

- **Which voxel a whole number is.** Mean of the image at the voxel of each node (5,061 nodes in block 13,
  57,238 in block 12):

  | voxel index | raw 13 | raw 12 | mask 13 | mask 12 |
  |---|---|---|---|---|
  | `floor(x + 0.5)`: `centre` | **762** | **317** | **195** | **196** |
  | `floor(x)`: `corner` | 467 | 200 | 156 | 155 |
  | `floor(x - 0.5)`: 1-based centres | 222 | 101 | 111 | 110 |
  | `floor(x) - 1`: 1-based corners | 122 | 70 | 79 | 80 |

  The raws have mean 28.5 and 30.4 (99th percentile 62 and 66). The mask is the deposit's own rendering of the
  skeletons, so it shows how its authors place a coordinate: with the mask interpolated between voxel centres
  and the traces shifted in steps of 0.125 voxel along one axis, the mean peaks where the centre of voxel 0 is
  at coordinate **0.0** on x, y and z, in both blocks. The raws of both blocks peak at 0.125 (x), 0.0 (y) and
  0.0 (z); `corner` would be 0.5.
- **Axes and directions** (mask mean at `floor(x)` of each node, 155 or 156 with x the column, y the row and z
  the page): x, y, z exchanged in any of the 5 ways 0.0 to 3.8; x, y or z mirrored 0.1 to 3.7; two voxels
  aside on any axis 63 to 130, four 4 to 83.
- **Inside.** With `centre`, all 681,066 nodes of the 18 files are inside the grid (-0.5 to below 511.5): over
  the files x spans 0.14 to 510.99, y 0.0 to 511.35 and z -0.0075 to 511.26. Nothing needs `tolerance`. With
  `corner`, the 4 nodes of block 12 are outside and the other 17 files are inside.
- **What is drawn** (`centre`):

  | | nodes only | with `edges` | roots in the file |
  |---|---|---|---|
  | block 13: marked voxels / face-connected pieces | 3,454 / 893 | 4,392 / 12 | 12 |
  | block 12 | 39,981 / 11,606 | 52,941 / 114 | 147 |

  With `edges`, 99.1% (block 13) and 96.3% (block 12) of the marked voxels are above the 99th percentile of
  their raw (mean 723 and 295), and 100% and 99.99% lie where the mask is above 0. Block 12's label has 35
  voxels in page 0.
- **`tolerance` on the real file.** Block 12 with `whole_numbers: corner, tolerance: 0.0075` (the value the
  error names) opens: 4 nodes moved into page 0, 53,539 voxels in 115 pieces with `edges`. It is half a voxel
  off like every `corner` reading of this deposit (raw mean under the label 194 instead of 295), which is why
  the binding uses `centre` and no tolerance. With `tolerance: 0.004` the error says that 2 of the 4 are still
  beyond it.
- **Harness.** `smoke` of the example binding: ok, no errors; 18 raws and 18 labels, each zyx (512, 512, 512).
  The 18 raw members and 18 SWC members are fetched whole (the zip deflates them): 1,840,754,167 bytes in 32 min
  for 16 raws, with blocks 12 and 13 and the SWC files already in the cache from the measurements above (2.1 GB
  from an empty cache; the labels add nothing to what the raws fetch but the 25.7 MB of SWC). The 18 warnings
  are the label dtype, which the record gives as `uint8` (the mask) or `unknown` (the SWC). `crop --n 4`
  (seed 1) made 4 crops without errors, all from block 9: two placed on annotation (planes 235 and 301, 9
  marked pixels each) and two at random that hold none (planes 81 and 506; the block's 16 trees cover a small
  part of it and none of its pages above 345). `verify` reports only `crop.json has no licence`: the Record
  block of the issue has no licence field.
- **Synthetic files** over the harness's local range server (27 tests, not part of this directory since a
  snippet PR adds nothing outside it): `corner` on `floor` and `centre` on `floor(x + 0.5)` with the first and
  last position of each axis; the default equal to 402's array on the same files, with and without `edges`, and
  refusing where 402 refuses; a node outside on each of the six faces refused by default, with the count under
  each `whole_numbers` and the tolerance to use in the error; the four nodes of block 12 refused, refused in
  part under a smaller tolerance, and drawn in page 0 under the tolerance the error printed; tolerated nodes on
  every face and at a corner going to the voxel at that face, under `corner` and `centre`; edges from a moved
  node staying in the grid, connected face to face and equal to a dense sampling of the clamped segments;
  `centre` edges equal to `corner` edges of the same trace shifted by 0.5; a node 1.5 voxel outside refused
  under the largest tolerance; every bad value of the three params; an undeclared param refused by the loader;
  stored and deflated zip members, a glob, ids in url order with the lower id in a shared voxel; any region
  (ints, negative ints, slices, steps, reversed, empty) against the same part of the whole array; CRLF, BOM,
  comments and extra fields; wrong url sets, a missing parent and a non-zero `# OFFSET`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
