# swc-traces-tiff-stack-voxels-krokicki-402

A label only. Draws traces kept as **SWC files** onto the grid of the **one multi-page TIFF stack** they were
made in, as a `zyx` instance label, where the SWC coordinates are **voxels of that stack** and no file transforms
them. Written for Zenodo 5012116 (Gala et al., axonal boutons in two-photon stacks):

```
2PLSM_image_stack.tif       312 pages of 1024 x 1024 uint16, PackBits; no calibration, not ImageJ, not OME
Optimized_traces.zip        Axon1.swc ... Axon4.swc (deflated), one axon segment each
```

and a trace is text, 886 to 1,040 lines of `id type x y z radius parent`, with no `#` line:

```
1 10 406.42 704.17 254.5 2 -1
2 10 406.19 704.07 254.5 2 1
```

A trace is a line through points, not a volume: the label says which voxels a traced axon passes through, not how
wide it is.

## Urls

Told apart by what they hold, so in any order:

- **exactly one TIFF**, the stack the label pairs with (TIFF or BigTIFF magic in its first 4 bytes). It is read
  for its grid only, never a pixel: the chain of page directories is walked from the header, and of each page the
  tag count, the tags and the offset of the next directory are read. The grid is `(pages, rows, columns)`, the
  shape `tiff-zip-member-krokicki-17` gives the same file as `zyx`. No TIFF library is used, so nothing depends
  on how one groups pages into series.
- **one or more SWC files** (any text): plain urls, zip members (`<zip>::Axon1.swc`; a deflated member is
  fetched whole) or a glob over a zip's members (`<zip>::*.swc`, in name order).

The error of a wrong set says how each url was read.

## The mapping

```
column, row, page = floor(x), floor(y), floor(z)        counted from 0, as the array is indexed
```

x is the column, y the row and z the page of the TIFF as stored, in voxels from the corner of the stack: voxel
`i` of an axis spans `[i, i + 1)` and has its centre at `i + 0.5`. No param changes any of this. No source states
it (the SWC has no header, the TIFF no calibration, the deposit no word on the unit); it was **measured** on the
tested stack, see below. Summed up:

- **The unit is the voxel**, not um. Read as um (0.26 x 0.26 x 0.80 um a voxel) every node is outside the stack.
- **Not 1-based, and not centred on whole numbers.** Neither MATLAB's convention (voxel 1 centred on 1.0, which
  would be `floor(x - 0.5)`) nor the 0-based one with centres on whole numbers (`floor(x + 0.5)`) fits: the
  image puts the centre of the first voxel at 0.56 (x), 0.53 (y) and 0.65 (z), so a whole number is a voxel
  corner and `floor` names the voxel. The three readings differ by at most one voxel, less than the width of an
  axon in the image (about 4 voxels across at half its brightness).

Every open checks the one thing it can: **a node outside the grid refuses the file**, which is what a trace of
another stack, coordinates in um or a scaled copy of the stack give.

## The SWC files

- Every line that is not blank and does not start with `#` is a node: `id type x y z radius parent`, separated
  by white space; further fields are ignored. `id` and `parent` are whole numbers, `parent` is -1 at a root (a
  file may have several). `type` (10 in these files) and `radius` (2 or 3, the same along a trace: not a
  measured width) are not used.
- `#` lines are comments. One is looked at: `# OFFSET x y z` with a number other than 0 refuses the file, since
  such nodes are not voxels as they stand (`swc-skeletons-tiff-grid-krokicki-101` reads those, with a transform).
- Blank lines, CRLF line ends (Axon4.swc has them) and a BOM are accepted.

## The array

- **Axes** `zyx`, shape `(pages, rows, columns)` of the TIFF. `uint16` (`uint32` past 65,535 files). Access
  `plane`: everything is read at open and a plane costs no bytes, so the harness can search a whole plane for a
  mark. `read` paints the region it is asked for.
- **Values.** 0 for background, otherwise the 1-based position of the trace's file among the SWC urls (after a
  glob is expanded): with the example binding Axon1.swc is 1 ... Axon4.swc is 4. Where two traces meet in a
  voxel the lower id keeps it. Background means "no traced axon here", not "no axon": the stack shows many more
  axons than the four traced.
- **Voxel size**: none. An SWC states no unit and this snippet reads no calibration from the TIFF; the size of a
  voxel is the raw's to state (this TIFF states none either; the record gives 260 x 260 x 800 nm).

## Params, and how each is chosen

One, a choice about the label and not a fact to look up in a file; `harness describe` is not needed.

- `edges` (default `false`). `false`: a node marks its voxel. `true`: every voxel that the straight line from a
  node to its parent passes through is marked too, so a trace is a line connected face to face. Choose `true`
  when the label should be the traced path, `false` for exactly the annotated points. In the tested files nodes
  lie at most 0.25 voxel apart on each axis, so nodes alone miss few voxels, but two in a row often lie in
  voxels that touch only at an edge or a corner: the nodes of a trace fall into 20 to 42 face-connected pieces,
  and with `edges` into one. Anything but `true` or `false` raises an error that says so.

## Refused, at open

Each error names the file and, where there is one, the line.

- **A node outside the grid.** The error gives the grid, how many nodes are outside, the first of them, the
  range the grid holds and the range of the file's nodes on each axis.
- Urls that are not one TIFF and at least one SWC; a url that is neither TIFF nor text.
- A TIFF whose pages are not all of the first page's rows and columns (a pyramid, a thumbnail page), or whose
  chain of page directories loops or leaves the file.
- An SWC with no node, a node line with fewer than 7 fields or an id or parent that is not a whole number,
  coordinates that are not finite, a node id used twice, a parent that is not a node of the file, a non-zero
  `# OFFSET`.

## Known limits

- **One page per z plane.** The page count is the z size. A stack whose planes share one page directory (ImageJ
  over 4 GiB) or whose pages are channels or time points gets a grid that is not its raw's, and the harness
  refuses the pair by shape. RGB pages count as one page each.
- **Counting the pages walks the file.** This TIFF keeps each page's directory after the page's data, about
  2 MB apart, and `io` reads in 1 MiB blocks: the 312 directories cost 313 of the file's 610 blocks (327 MB).
  They are the blocks the raw's reader needs to open the same url, so in a job that binds both the label adds
  only the SWC members (130,430 bytes counted for the four of them and the zip's directory). No pixel data is asked for beyond what shares a block with a directory.
- The mapping is fixed and was measured on one deposit. A file whose whole numbers are voxel centres (0- or
  1-based) is drawn up to one voxel off; that needs another snippet.
- One id per file; an SWC holding several trees is one id. `type` and `radius` are not read: the label is one
  voxel wide.
- Straight edges: the line between two nodes is the tracer's approximation of the axon. A line exactly through
  a voxel edge or corner takes the faces in the order x, y, z, through a voxel it only touches.
- All traces are parsed and kept at open (3,866 nodes for the tested deposit).

## Tested on

`examples/zenodo-5012116-axon-bouton-2plsm-traces.yaml`: the stack as raw (`tiff-zip-member-krokicki-17`, zyx
312 x 1024 x 1024 uint16) and the four traces as one label, `edges: true`.

The TIFF (639 MB) and the four SWC files (3,866 nodes: 976, 1,040, 886 and 964; one root each) were fetched once
and the label this snippet paints was compared with the image. The image has mean 20.7, median 6 and 99th
percentile 249.

- **Inside.** Every node falls in the grid: x 300.79 to 579.33 of 1024, y 523.0 to 729.38 of 1024, z 241.29 to
  283.91 of 312. Read as um, x and y of every node are past the 266 um the stack spans.
- **Axes and unit.** Mean of the image over the 1,319 marked voxels (`edges: true`):

  | read as | mean |
  |---|---|
  | the mapping above | **512** (median 299; 58% of the voxels above the image's 99th percentile) |
  | one voxel aside in x (-1 / +1) | 462 / 449 |
  | one voxel aside in y | 438 / 412 |
  | one voxel aside in z | 455 / 425 |
  | two voxels aside, any axis | 261 to 346 |
  | four voxels aside, any axis | 64 to 187 |
  | x mirrored, y mirrored, z mirrored | 19, 33, 24 |
  | x and y swapped | 18 |

- **Which voxel a whole number is.** Mean of the image at the voxel of each node, per file:

  | voxel index | Axon1 | Axon2 | Axon3 | Axon4 |
  |---|---|---|---|---|
  | `floor(x)`: corners on whole numbers (this snippet) | **936** | **280** | **475** | **382** |
  | `floor(x - 0.5)`: 1-based, centres on whole numbers | 894 | 243 | 475 | 335 |
  | `floor(x + 0.5)`: 0-based, centres on whole numbers | 843 | 222 | 413 | 352 |
  | `floor(x) - 1`: 1-based corners | 674 | 120 | 346 | 224 |

  And below a voxel: the image, interpolated between voxel centres, was averaged over all nodes with the traces
  shifted in steps of 0.25 voxel along one axis. The mean peaks where the centre of voxel 0 is at coordinate
  **0.56 in x** (95% interval 0.44 to 0.71), **0.53 in y** (0.45 to 0.61) and **0.65 in z** (0.60 to 0.70);
  intervals from resampling runs of 40 nodes 2,000 times. 0.5 is this snippet's reading; 0 (0-based centres)
  and 1 (1-based centres) are outside every interval. Per file the peaks are 0.44 to 0.58 in x (1.17 for
  Axon3, which runs along x and so says little about it), 0.50 to 0.63 in y and 0.60 to 0.92 in z.
- **Edges and ids.** Nodes alone mark 1,204 voxels (306, 332, 270, 296 for ids 1 to 4) in 31, 42, 20 and 26
  face-connected pieces; with `edges` 1,319 voxels (336, 373, 289, 321), each trace one piece, except id 2 in
  two: Axon1 crosses Axon2 and the shared voxel keeps id 1. The marks are on pages 241 to 283 (43 of 312).
- **Harness.** `smoke` ok from an empty cache: raw and label both zyx (312, 1024, 1024), 327,365,904 bytes
  fetched in 18 min 46 s (Zenodo answered about a third of the requests with 429, which `io` waits out):
  327,235,474 for the 313 blocks of the TIFF that hold its header and page directories, which the raw's reader
  and this snippet share, and 130,430 for the SWC members. The one warning is the label dtype, which the record
  gives as `unknown`. `crop --n 4` (seed 1) made 4 crops without errors, on
  planes 259 and 250; one holds ids 1 to 4 in 93 pixels, one ids 1 and 3 in 81, drawn on the axons in the
  preview, and two hold none (the traces cover a small part of the plane). `verify` reports only `crop.json has
  no licence`: the Record block of the issue has no licence field.
- **Synthetic files** over the harness's local range server (46 tests, not part of this directory since a
  snippet PR adds nothing outside it): nodes on `floor`, the last voxel of each axis inside and the first
  coordinate past it refused; ids in url order with the urls in any order and the lower id in a shared voxel;
  stored and deflated zip members and a glob; a server without Range; BigTIFF, big-endian, ImageJ, PackBits,
  tiled and RGB stacks, each giving tifffile's page count, and no bytes fetched by a read; pages of differing
  size, a looping and a broken directory chain; edges against a dense sampling of every segment, a
  segment-box test of each marked voxel and face-to-face connection, with axis-aligned edges, nodes on voxel
  faces and a line through voxel corners; edges following parents, not file order; any region (ints, negative
  ints, slices, steps, reversed, empty, out of range) against the same part of the whole array; CRLF, BOM,
  comments and extra fields; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
