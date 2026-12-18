# swc-traces-tiff-stack-voxels-i725

A label only. Draws traces kept as **SWC files** onto the grid of the **one multi-page TIFF stack** they were
made in, as a `zyx` instance label, where the SWC coordinates are **voxels of that stack** and no file transforms
them. It supersedes `swc-traces-tiff-stack-voxels-krokicki-402` and, with no param set, reads as that one does
(the same array on the 143 files of the deposit below that it opens). What is new:

1. `id`, `type` and `parent` may be written as whole-valued decimals (`1.0 0.0 74.88 1.4 86.27 3.4891 -1.0`,
   as `numpy.savetxt` writes them). A fractional id or parent is still refused.
2. `voxel` chooses which voxel a coordinate names: `floor` (whole numbers are voxel corners, the default and the
   only reading of the superseded snippet) or `round` (whole numbers are voxel centres).
3. `max_edge` leaves out an edge longer than so many voxels: a parent that a file states wrongly.

A node outside the grid is **refused, never clipped** onto it, under either convention (see "Refused").

Written for Zenodo 19184697 (mouse brain vasculature, fMOST), `train_data.zip`:

```
images/<stem>.tif    199 blocks, each 192 pages of 192 x 192 uint8 (deflated members)
swc/<stem>.swc       199 vessel centre lines, one file per block: 143 '<cluster>-<block>_0_0-<x>_<y>_<z>'
                     (ids as `1 0 ... -1`), 54 'cut_...' (ids as `1.0 0.0 ... -1.0`), 2 of 0 bytes
mask/<stem>.tif      a grey distance field made from the SWC files; not read here
```

A trace is a line through points, not a volume: the label says which voxels a centre line passes through, not
how wide the vessel is. `radius` is not drawn.

## Urls

Told apart by what they hold, so in any order:

- **exactly one TIFF**, the stack the label pairs with (TIFF or BigTIFF magic in its first 4 bytes). It is read
  for its grid only, never a pixel: the chain of page directories is walked from the header. The grid is
  `(pages, rows, columns)`. No TIFF library is used. A deflated zip member is fetched whole.
- **one or more SWC files** (any text): plain urls, zip members (`<zip>::swc/a.swc`; a deflated member is
  fetched whole) or a glob over a zip's members (`<zip>::swc/*.swc`, in name order).

The error of a wrong set says how each url was read.

## The mapping

x is the column, y the row and z the page of the TIFF as stored, counted from 0 as the array is indexed.

| `voxel` | column, row, page | voxel `i` spans | a whole number is |
|---|---|---|---|
| `floor` (default) | `floor(x, y, z)` | `[i, i + 1)` | a voxel corner; the centre of voxel `i` is at `i + 0.5` |
| `round` | `floor((x, y, z) + 0.5)` | `[i - 0.5, i + 0.5)` | the centre of voxel `i` |

Under `round` a coordinate exactly on `.5` lies on the face of two voxels and goes to the upper one;
`numpy.round` would take the even one. Edges are drawn in the same frame, so a line starts and ends in the voxels
of its nodes.

## Params, and how each is chosen

None needs `harness describe`. All three are choices the binding gives a reason for.

- `edges` (default `false`). `false`: a node marks its voxel. `true`: every voxel that the straight line from a
  node to its parent passes through is marked too, so a trace is a line connected face to face. Choose `true`
  when the label should be the traced path, `false` for exactly the annotated points.
- `voxel` (default `floor`). No file states it. Choose `round` where the software that wrote or reads the traces
  rounds (it indexes an image with `round(x, y, z)`), or where the image under the nodes is brighter with `round`
  than with `floor`; `floor` otherwise. Nodes on whole numbers are in the same voxel under both; coordinates with
  decimals move by up to one voxel per axis. Any other value raises an error naming the two.
- `max_edge` (voxels, above 0, needs `edges: true`; default none, every edge is drawn). An edge longer than this
  is not drawn; its two nodes still are. For a file that gives a node a wrong parent, which draws a straight
  line through the stack where nothing was traced. **`max_edge: 0` raises an error that lists the 5 longest
  edges of each file with the line of the child node**; choose a length between the longest edge that follows
  the image and the wrong ones.

## The SWC files

- Every line that is not blank and does not start with `#` is a node: `id type x y z radius parent`, separated
  by white space; further fields are ignored. `id` and `parent` are whole numbers, written `7` or as a decimal of
  that value (`7.0`, `7.000e+00`); `7.5` is refused. `parent` is -1 at a root (a file may have several trees).
  `type` and `radius` are not used.
- `#` lines are comments. `# OFFSET x y z` with a number other than 0 refuses the file.
- Blank lines, CRLF line ends and a BOM are accepted.

## The array

- **Axes** `zyx`, shape `(pages, rows, columns)` of the TIFF. `uint16` (`uint32` past 65,535 files). Access
  `plane`: everything is read at open and a plane costs no bytes. `read` paints the region it is asked for.
- **Values.** 0 for background, otherwise the 1-based position of the trace's file among the SWC urls (after a
  glob is expanded). Where two traces meet in a voxel the lower id keeps it. One id per file, however many trees.
- **Voxel size**: none. An SWC states no unit; the size of a voxel is the raw's to state.

## Refused, at open

Each error names the file and, where there is one, the line.

- **A node outside the grid**, under the chosen convention: `floor` holds x from 0 to below the column count,
  `round` from -0.5 to below the column count - 0.5, and so for y and z. Nothing is clipped: a node that rounds
  to just outside the grid refuses the file, as one far outside does. The error gives the grid, how many nodes are
  outside, the first of them, the range each axis holds, the range of the file's nodes, and whether the file would
  fit under the other convention. (The deposit's own `SwcToDF` clips such voxels onto the border; no file of the
  deposit has one, see below.)
- Urls that are not one TIFF and at least one SWC; a url that is neither TIFF nor text.
- A TIFF whose pages are not all of the first page's rows and columns, or whose page directories loop or leave
  the file.
- An SWC with no node (**leave an empty trace out of the urls**), a node line with fewer than 7 fields or an id
  or parent that is not a whole number, coordinates that are not finite, a node id used twice, a parent that is
  not a node of the file, a non-zero `# OFFSET`.
- `voxel` other than `floor` or `round`; `max_edge` that is not a number, is 0 or below (the error lists the
  longest edges), or is set without `edges: true`.

## Known limits

- **One page per z plane.** The page count is the z size.
- **A line exactly through a voxel edge or corner** takes the faces in the order x, y, z, through a voxel it only
  touches. Nodes on whole numbers one diagonal step apart meet this on every such step, under both conventions,
  and the touched voxel differs between them: 0002-6_0_0-1_1_1 (whole numbers only) has the same node voxels
  under `floor` and `round`, and on planes 19 / 57 / 96 / 134 / 172 its edges give 0.060 / 0.157 / 0.182 / 0.084
  / 0.155% under `floor` and 0.054 / 0.160 / 0.182 / 0.090 / 0.152% under `round`.
- `max_edge` is a length, not a judgement: it also leaves out a long edge that is right.
- One id per file; `type` and `radius` are not read: the label is one voxel wide.
- All traces are parsed and kept at open (up to 19,489 nodes a file here; 0.05 s a file).

## Tested on

`examples/zenodo-19184697-mouse-brain-vasculature-fmost.yaml`: five blocks, raw by `tiff-zip-member-i566`
(`axes: zyx`), label with `edges: true`, `voxel: round`, `max_edge: 100`.

**All 199 blocks**, from `train_data.zip` fetched whole (643,118,383 bytes, md5 as Zenodo states), this snippet
run on every image and SWC pair and compared with the image and with the deposit's `mask/`:

- **What the files hold.** 197 SWC files with 1,698,552 nodes (4 to 19,489 a file, 1 to 143 trees), 7 fields
  on every line, CRLF, no `#` line, ids 1..n in order, every parent a node of the file. The 54 `cut_` files write
  id, type and parent as `1.0`, all whole-valued; the superseded snippet refuses each at line 1 and this one
  opens all 54. Two files, `0007-57_0_0-0_0_0.swc` and `0007-57_0_0-1_0_0.swc`, are 0 bytes and are refused;
  their images are all but empty (mean 0.004 and 0.05) and their masks 0 everywhere.
- **Unchanged default.** With `edges: true` and nothing else, the array equals the superseded snippet's on all
  143 files that one opens.
- **Axes and unit.** The image under the nodes is 59.0 (block mean 12.6) for the 143 files and 30.0 (7.9) for
  `cut_`; with two axes swapped or one mirrored it is 14.3 to 16.3 and 8.2 to 8.5.
- **`voxel: round`.** The deposit's `Unet3D/PreMakeData.py` names a voxel with `np.round` and indexes
  `[z, y, x]`. In the `cut_` files (two decimals) 479,628 of 558,414 nodes change voxel between the conventions:

  | `cut_`, 54 files | image | deposit's mask |
  |---|---|---|
  | nodes, `round` | **30.0** | **204.9** |
  | nodes, `floor` | 27.3 | 177.9 |
  | nodes and edges, `round` | **29.9** | **196.9** |
  | nodes and edges, `floor` | 27.4 | 175.5 |

  With the image interpolated and the traces shifted in steps of 0.25 voxel, the mean peaks with the centre of
  voxel 0 at 0.0 in x, 0.25 in y and -0.5 in z; `round` is 0, `floor` is 0.5, and 0 is above 0.5 on x and z and
  within 0.1 of it on y. In the 143 other files 99.4% of the nodes are on whole numbers (67 files have nothing
  else) and 6,174 nodes change voxel: the mask there is 228.7 under `round` and 200.0 under `floor`, and the mask
  is 255, its value at distance 0, at the `round` voxel of 99.4% of all their nodes. 27,690 coordinates are
  exactly on `.5`.
- **Outside the grid.** No node of the 197 files: x, y and z span 0.02 to 191.0, inside the 192 voxels under both
  conventions. Nothing is refused for it and nothing would have been clipped.
- **`max_edge`.** Edges are under 2 voxels for 95.4%, under 10 for 99.97%; 21 are 20 to 50 voxels and follow the
  image (20.0 along them, block mean 6.1). `0046-21_0_0-0_0_0.swc` gives the nodes on lines 2969, 2971 and 2973
  (x 183 to 187, y 190) the parent 2964, a node at x 11, y 56 in another tree: three edges of 222 to 225 voxels.
  The image along them is 8.3 (block mean 7.5) and the mask 7.9 of 255: no vessel, and 713 false voxels without
  `max_edge`. The next longest edge of the deposit is 65.6 voxels (`0004-8_0_0-1_1_1.swc` line 7184; the mask
  has it), so `max_edge: 100` changes that one file only.
- **The label.** With the example's params: 0.20% of a block for the 143 files (2,037,379 voxels; nodes alone
  1,140,133) and 0.30% for `cut_` (1,160,839; 551,033), on 180 and 192 of 192 planes on average, id 1 only.
- **`mask/` is not this label** and is not read: grey, 255 on the nodes and falling off around the segments, with
  a fall-off that is not the same in every block (in 43 of the 143 blocks more than 1% of the voxels at 228 or
  above are off the SWC's lines).

**Harness**, on the example binding, from an empty cache: `smoke` ok in 30 s, 5 raws and 5 labels of
`[192, 192, 192]`, 8,899,205 bytes fetched, the one warning per label being its dtype (`uint16`; the record gives
the SWC's as `unknown`). `describe --binding`: label 0 (0002-6_0_0-1_1_1) has the single id 1 on 0.054 to 0.182%
of planes 19, 57, 96, 134, 172; label 1 (`cut_0_5_7_0_0_10_0001_02_02`) id 1 on 0.17 to 0.50%. `crop --n 4`
(seed 1) made 4 crops with no rejection, the centre lines drawn on the vessels in the preview; `verify` reports
only `crop.json has no licence` (the Record block of the issue has no licence field).

**Synthetic files** over the harness's local range server (35 tests, not part of this directory since a snippet
PR adds nothing outside it): the default against the superseded snippet with and without edges; decimals for id,
type and parent, `numpy.savetxt`'s format, and each fractional or malformed id and parent refused; `round`
against `floor` of the same coordinates plus 0.5, `.5` going up, the first and last voxel of each axis and the
first coordinate past them under both conventions, and what the error says of the other one; edges against a
dense sampling of every segment, their distance to it and face-to-face connection, under both; `max_edge` at,
above and below an edge's length, its listing at 0 and its other errors; stored and deflated members, a glob, an
empty file; any region against the same part of the whole array, with no request made by a read.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
