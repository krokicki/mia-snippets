# swc-centrelines-tiff-voxel-centres-krokicki-524

A label only. Draws centre lines kept as **SWC files** onto the grid of the **one TIFF stack** they belong to, as
a `zyx` label, where the SWC coordinates are **voxel indices of that stack** (a whole number is the centre of a
voxel) and no file transforms them. Written for Zenodo 15589145 (PointTree, training blocks of the segmentation
network):

```
dataset_for_training.zip    (every member deflated)
  raw_image/<1-18>.tif      512 pages of 512 x 512 uint16, tifffile "shaped" (axes QYX), no calibration
  mask/<1-18>.tif           graded uint8, not read by this snippet
  swc_file/<1-18>.swc       the centre lines of the block of the same number
```

and an SWC file is text, 4,773 to 116,039 lines of `id type x y z radius parent` with CRLF line ends and no `#`
line; type and radius are 0 on every line:

```
1 0 1.24 105.05 120.01 0 -1
2 0 1.805 105.2 120.043 0 1
```

A centre line is a line through points, not a volume: the label says which voxels the centre line of a traced
axon passes through, not how wide the axon is.

## Urls

Told apart by what they hold, so in any order:

- **exactly one TIFF**, the stack the label pairs with (TIFF or BigTIFF magic in its first 4 bytes). It is read
  for its grid only, never a pixel: the grid is tifffile's first series with the axes of size 1 dropped, which
  must be a stack of grey pages (`Z`, `Q` or `I`, then `Y`, `X`), read as `(pages, rows, columns)`: the shape
  `tiff-zip-member-krokicki-17` gives the same file as `zyx`. A TIFF that can be read by range costs its header
  and page directories; a deflated zip member (these blocks) is fetched whole, the same cached file the raw's
  reader uses.
- **one or more SWC files** (any text): plain urls, zip members (`<zip>::swc_file/1.swc`; a deflated member is
  fetched whole) or a glob over a zip's members (`<zip>::swc_file/*.swc`, in name order). Several files are
  drawn into the one label; for these blocks a label has the one file of its block.

The error of a wrong set says how each url was read.

## The mapping

```
column, row, page = floor(x + 0.5), floor(y + 0.5), floor(z + 0.5)        counted from 0, as the array is indexed
```

x is the column, y the row and z the page of the TIFF as stored, in voxels, and a whole number is the **centre**
of a voxel: voxel `i` of an axis holds `i - 0.5 <= x < i + 0.5`. No param changes any of this. No source states
it (the SWC has no header, the TIFF no calibration, the deposit's ReadMe.MD no word on coordinates); it was
**measured** on the tested blocks, see below. Summed up:

- **The unit is the voxel and the axes are x = column, y = row, z = page**, with no offset and no scale: the
  deposit's own mask and the raw image are brightest under the label and fall off on every side of it.
- **Whole numbers are voxel centres, not corners.** The mask of a block, which the deposit generates from these
  SWC files, has its intensity centred 0.006 voxel from the nodes in array indices; were whole numbers voxel
  corners (`floor(x)`, what `swc-traces-tiff-stack-voxels-krokicki-402` measured for its stack and draws), it
  would be -0.5. The two readings differ by at most one voxel per axis, and here they also differ in what
  fits: read as centres every node of all 18 blocks is inside its block, read as corners four nodes of block 12
  (z -0.0025 to -0.0075) are outside.
- **Not 1-based**: coordinates start at 0 (and just below) and stop near 511.

Every open checks the one thing it can: **a node outside the grid refuses the file** (x below -0.5 or from
`columns - 0.5`, and so for y and z), which is what an SWC of another stack, coordinates in um, 1-based
coordinates at the far face or a scaled copy of the stack give. The error names the first such line and the
ranges of the file and of the grid.

## The SWC files

- Every line that is not blank and does not start with `#` is a node: `id type x y z radius parent`, separated
  by white space; further fields are ignored. `id` and `parent` are whole numbers, `parent` is -1 at a root (a
  file has many: 9 to 250 in these blocks). `type` and `radius` (0 on every line here) are not used.
- `#` lines are comments. One is looked at: `# OFFSET x y z` with a number other than 0 refuses the file, since
  such nodes are not voxels as they stand (`swc-skeletons-tiff-grid-krokicki-101` reads those, with a transform).
- Blank lines, CRLF line ends (every file here) and a BOM are accepted.
- Refused, with the line: a line that is not a node, x, y or z that is not a finite number, a node id given
  twice, a parent that is not a node of the file, a file without a node.

## The array

- **Axes** `zyx`, shape `(pages, rows, columns)` of the TIFF. Access `plane`: everything is read at open and a
  plane costs no bytes, so the harness can search a whole plane for a mark. `read` paints the region it is asked
  for. No voxel size: an SWC states no unit, and the size of a voxel is the raw's to say.
- **Values.** 0 for background; a marked voxel holds what `ids` says. Background means "no centre line here".

## Params

Neither needs anything but the SWC text and what the deposit says about it.

- **`edges`** (default false). false: only the voxel of each node is marked. true: every voxel that the straight
  line from a node to its parent passes through is marked as well. The line is followed from voxel face to voxel
  face, so the voxels of an edge are connected face to face (through a voxel edge or corner it goes by way of a
  voxel that it touches there, taking x before y before z). Choose true where the label should be a connected
  line: nodes closer than a voxel still often sit in voxels that touch only at an edge or corner (block 1: the
  nodes alone are 14,667 face-connected pieces, with edges 140), and some edges are several voxels long (up to
  14 here). Choose false where only the annotated points themselves should count. The parents are the file's, so
  the lines are stated, not guessed; a root has none.
- **`ids`** (default `one`). What a marked voxel holds:
  - `one`: 1, whatever its file or tree. A semantic centre line, `uint8`. The choice for these blocks: no source
    says what a tree is.
  - `tree`: the number of its tree, a root (parent -1) and every node that reaches it through its parents. Trees
    are numbered from 1 in the order of their root lines, through the SWC urls in their order (after a glob is
    expanded); `uint16` (`uint32` past 65,535 trees). Where two trees meet in a voxel the lower number keeps it.
    Choose it only where a source says that a tree is one object (one neuron, one vessel): a line that leaves
    the stack and comes back is several trees, and so is one traced in pieces. A file whose parents run in a
    circle has nodes without a root and is refused under `tree`.

  Any other value is refused with these two choices and what they do.

## Known limits

- One voxel wide. The label does not give an axon's width, and the radius column is not used (0 here).
- The convention is fixed: whole numbers are voxel centres. An SWC whose whole numbers are voxel corners is
  `swc-traces-tiff-stack-voxels-krokicki-402`'s; one in um with a transform file is
  `swc-skeletons-tiff-grid-krokicki-101`'s. Which one a deposit has shows where the nodes end at the far face
  (near `n - 1` here, up to `n` for corners) and, for certain, in the image under the two readings.
- The grid must be a grey stack of at least two pages; a single plane, colour samples or a channel axis is
  refused with the series' axes and shape.
- The SWC files are read whole at open (at most 64 MiB of text each) and every marked voxel is kept in memory
  (71,437 for block 1 with edges).
- Edges are straight lines between nodes, as SWC means them; a long edge (up to 14 voxels here) is the
  annotator's straight stretch, not a measured path.
- A deflated zip member cannot be read by range: opening a label costs the whole TIFF of its block (about 114 MB
  of the zip for a block here) unless the raw's reader has fetched it already.

## Tested on

`zenodo-15589145-pointtree-axon-training-blocks` (`examples/`): 18 raws and 18 labels, `edges: true`.

- **The SWC files, all 18** (7.7 MB of text, read through the harness's `io`): 681,066 nodes in 1,606 trees. Every
  line has 7 fields, ids run 1..n, every parent is a node of its file, type and radius are 0, line ends are CRLF,
  and there is no `#` line. Coordinates span -0.0075 to 511.35 over all axes and blocks: no node reaches 511.5,
  and the only ones below 0 are four of block 12 (lines 32726 to 32729, z -0.0025 to -0.0075), where a centre
  line runs along the first page. Edges are 0.61 to 0.67 voxel long at the median, 14.2 at most.
- **Where a whole number lies in a voxel**, measured on block 1 against the deposit's `mask/1.tif` (graded
  values that fall off around the centre lines; the Seg_Net README has them generated from the SWC files) and
  against the raw image:

  | | mask/1.tif | raw_image/1.tif |
  |---|---|---|
  | intensity centroid of the 7x7x7 voxels about each node, less the node, in array indices (x, y, z; 77,904 nodes) | +0.006, +0.005, +0.006 (standard error 0.001) | -0.007, -0.039, -0.170 |
  | mean at `floor(x + 0.5)`, this snippet | 195.8 | 334.8 |
  | mean at `floor(x)`, whole numbers as voxel corners | 159.3 | 210.9 |
  | mean one voxel below / above `floor(x)` on all three axes | 85.4 / 156.1 | 74.7 / 211.3 |

  Voxel corners would put the centroid at -0.5 on every axis, and would make `floor(x)` the brightest voxel
  with even sides; instead `floor(x)` and the voxel after it are equally bright, which is what a centre on the
  whole number gives. The mask is exact to a hundredth of a voxel; the raw image agrees in x and y and lies
  0.17 voxel lower in z, still nearer the centre than the corner (nodes whose z has a fraction of .5 or more:
  raw 341.8 at the rounded page, 141.8 at the floored one).
- **The label against the image**, drawn with `edges` (mean of the block / under the label / under the label
  moved by one voxel down and up in z, y, x): mask of block 1: 1.3 / 186.2 / 132.7, 131.2; 153.1, 152.7; 159.4,
  159.4, and no voxel under the label is 0 in the mask. Raw of block 1: 32.1 / 313.7 / 117.4, 87.3; 250.1,
  248.4; 271.1, 242.5. Raw of block 18: 35.7 / 1,461.1 / 620.9, 553.2; 1,402.3, 1,325.2; 1,158.6, 1,025.2.
- **The axes**, at the nodes of block 1 (mask / raw): x = column, y = row, z = page 195.8 / 334.8; x and y
  swapped 4.2 / 34.1; x and z swapped 3.2 / 30.2; y and z swapped 3.4 / 33.7; x, y or z mirrored 4.3, 3.3,
  1.8 / 35.6, 33.0, 31.9, which is the mean of the block (1.3 / 32.1). Block 18: 190.3 / 1,540.2 as read, at
  most 1.9 / 54.7 under the six other readings.
- **The issue's check**, block 1, plane z 120 (nodes 1 to 9: x 1.24 to 5.67, y 105.05 to 106.05, z 120.01 to
  120.14): row 105 is marked at columns 1 to 3 and row 106 at columns 3 to 6; rows 0 to 8 hold no mark. Block
  18 was read after block 1 in one process (the read that failed for the snippets tried before), then block 12
  and the other 15.
- **Edges and ids**, per block: with `edges` 4,176 to 107,519 voxels are marked (0.003% to 0.08% of a block),
  on 112 to 511 of the 512 pages. Block 1: nodes alone 55,445 voxels in 14,667 face-connected pieces, with
  edges 71,437 voxels in 140 pieces for its 171 trees (trees touch); block 18: 3,337 voxels in 802 pieces, with
  edges 4,176 in 23 pieces, one per tree; block 12: 39,981 and 52,941 voxels, 114 pieces for 147 trees. `ids:
  tree` marks the same voxels as `one` in every block, with 9 to 250 ids.
- **Harness.** `smoke` on the example binding: ok, no warnings, 18 raws and 18 labels, each zyx (512, 512, 512);
  1,849,770,890 bytes fetched with blocks 1 and 18 already in the cache from an earlier run (228,192,156 bytes),
  about 2.08 GB from an empty one: the 18 deflated raw members, which the raw's reader and this snippet share,
  and 7.7 MB for the SWC members. Zenodo answered many requests with 429, which `io` waits out (about 20
  minutes in all). `crop --n 4` (seed 1) made 4 crops without errors or warnings, all in block 9: two placed on
  an annotation (planes 235 and 301, 9 label pixels each, drawn on a bright spot of the raw in the preview,
  where an axon crosses the plane) and two drawn at random without a mark (the centre lines cover a small part
  of a plane). `verify` reports only `crop.json has no licence`: the Record block of the issue has no licence
  field.
- **Synthetic files** over the harness's local range server (44 tests, not part of this directory since a
  snippet PR adds nothing outside it): nodes on `floor(x + 0.5)`, -0.5 and just below `n - 0.5` inside, `n - 0.5`
  and below -0.5 refused; ids `one` and `tree` over two files, trees numbered by root lines and the lower id in
  a shared voxel; urls in any order, stored and deflated zip members and a glob; the grid equal to
  `tiff-zip-member-krokicki-17`'s shape for shaped, ImageJ, BigTIFF, big-endian and LZW stacks, and no bytes
  fetched by a read; single planes, RGB and channel stacks refused; edges against a dense sampling of every
  segment, a segment-box test of each marked voxel and face-to-face connection, with axis-aligned edges, a
  zero-length edge, nodes on voxel faces and a line through voxel corners; edges following parents, not file
  order; any region (ints, negative ints, slices, steps, reversed, empty, out of range) against the same part
  of the whole array; CRLF, BOM, comments and extra fields; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
