# swc-skeletons-tiff-grid-krokicki-101

A label only. Draws neuron tracings kept as **SWC files** onto the grid of the **low-resolution overview TIFF** of
the brain they were traced in, as a `zyx` instance label. Written for the MouseLight imagery bucket
(`s3://janelia-mouselight-imagery`), where a brain is

```
images/<date>/default.0.tif, default.1.tif     overview, one channel each: 200 pages of 480 x 480 uint16
images/<date>/transform.txt                    the image octree's origin and voxel size
tracings/tracing_complete/<date>/<colour>-<n>/consensus.swc (axon), dendrite.swc      one folder per neuron
```

and a tracing is text, written by the Janelia Workstation's Large Volume Viewer:

```
# ORIGINAL_SOURCE Janelia Workstation Large Volume Viewer
# OFFSET 73954.828046 46411.998095 20469.723105
# COLOR 1.000000,1.000000,0.000000
1 0 376.975872 1185.171638 -582.662848 1.000000 -1
2 0 369.665777 1177.739176 -582.333265 1.000000 1
```

`transform.txt` is seven `key: value` lines: `ox, oy, oz` (70187544, 39728257, 15550717), `sx, sy, sz`
(19285.985, 19464.035, 64054.95) and `nl: 7`.

A tracing is a line through points, not a volume: the label says which voxels of the overview a traced neurite
passes through, not how wide it is.

## Urls

Told apart by what they hold, so in any order; plain urls or zip members, no globs (the bucket has no directory
index to glob over):

- **exactly one multi-page grey TIFF**, the overview the label pairs with (TIFF magic in its first 4 bytes). It
  is read for its shape only, never a pixel: the label has the shape `tiff-series-glob` gives the same file.
- **exactly one `transform.txt`** (text with a `key: value` line for one of `ox oy oz sx sy sz`).
- **one or more SWC files** (any other text).

The error of a wrong set says how each url was read.

## The mapping

```
position in um    = (x, y, z) of the node's line + the file's # OFFSET x y z
column, row, page = floor((position * 1000 - (ox, oy, oz)) / (sx, sy, sz))
```

`ox, oy, oz` is the corner of the octree in nm and `sx, sy, sz` the voxel size of its coarsest level in nm
(`sx / 2^(nl - 1)` = 301 nm is the full-resolution voxel); the overview TIFF is that coarsest level, so voxel `i`
spans `[o + i * s, o + (i + 1) * s)`. x is the column, y the row and z the page of the TIFF as stored. No param
changes any of this. Neither file states it: the TIFF has no resolution and the transform does not name the
TIFF. It was measured on the tested brain (below), and every open checks the one thing it can: **a node outside
the grid refuses the file**, which is what a tracing of another brain, a finer octree level or a wrong origin
gives.

## The SWC files

- `#` lines are comments. One of them is read: `# OFFSET x y z`, three numbers in um that are added to every
  node of the file (the viewer writes node coordinates relative to it). A file without it has offset 0 0 0,
  which is what plain SWC means. A malformed or second `# OFFSET` line is refused.
- Every other line is a node: `id type x y z radius parent`, separated by white space; further fields are
  ignored. `id` and `parent` are whole numbers, `parent` is -1 at a root (a file may have several). `type` (0, 5
  and 6 in these files) and `radius` (0.5 or 1 um, far below a voxel) are not used.
- Blank lines, CRLF line ends and a BOM are accepted.

## The array

- **Axes** `zyx`, shape `(pages, rows, columns)` of the TIFF. `uint16` (`uint32` past 65,535 ids). Access `plane`:
  everything is read at open and a plane costs no bytes, so the harness can search a whole plane for a mark.
  `read` paints the region it is asked for.
- **Values.** 0 for background, otherwise the id of the tracing (see `ids`). Where two ids meet in a voxel the
  lower keeps it. Background means "no traced neurite here", not "no neuron": a brain holds more labelled neurons
  than traced ones.
- **Voxel size**: `sx, sy, sz` of the transform.txt (19,286 x 19,464 x 64,055 nm for the tested brain), the grid
  the mapping puts the nodes on. The TIFF itself states none, so the raw read by `tiff-series-glob` reports none.

## Params, and how each is chosen

Neither needs `harness describe`; both are choices about the label, not facts to look up in a file. A value that
is not one of the choices raises an error that lists them.

- `edges` (default `false`). `false`: a node marks its voxel. `true`: every voxel that the straight line from a
  node to its parent passes through is marked too, so the tracing is a line connected face to face. Choose `true`
  when the label should be the traced path: nodes are placed by hand some 8 to 36 um apart (medians per file, up
  to 200 um), and where a voxel is smaller than that, nodes alone are separate dots. Choose `false` for exactly
  the annotated points.
- `ids` (default `file`). `file`: each SWC url has its own id, 1 for the first SWC url in the binding, 2 for the
  second, and so on. `folder`: SWC urls of one folder (the url up to its last `/`; inside a zip, the member's
  folder) share an id, folders numbered in the order their first file appears. Choose `folder` when a folder is
  a neuron, as in `tracing_complete/<date>/<colour>-<n>/` with `consensus.swc` (axon) and `dendrite.swc`.

## Refused, at open

Each error names the file and, where there is one, the line.

- **A node outside the grid.** The error gives the grid, how many nodes are outside, the first of them in um and
  in voxels, and the range in um that the grid covers.
- Urls that are not one TIFF, one transform.txt and at least one SWC; a url that is neither TIFF nor text.
- A TIFF that is not one stack of grey pages (a single page, RGB, several series): what `tiff-series-glob`
  would not read as zyx either.
- A transform.txt without `ox oy oz sx sy sz` as numbers (`s` > 0), with a line that is not `key: value`, or
  with a key twice; the error shows what the file has.
- An SWC with no node (the bucket has 0-byte `uni2.swc` files: leave them out), a node line with fewer than 7
  fields or an id or parent that is not a whole number, coordinates that are not finite, a node id used twice,
  a parent that is not a node of the file.

## Known limits

- **One octree level.** The grid is the coarsest level, and only a TIFF gives it. The full-resolution imagery
  (the KTX octree) is not read by anything here, so the label exists at 19 x 19 x 64 um a voxel, where an axon
  (under 1 um) is far thinner than its voxel and dim: channel 0 is 204 grey levels above its surround at the
  axons, 1,696 at the dendrites.
- **Counting the pages reads through the TIFF.** A plain multi-page TIFF keeps each page's directory beside the
  page, and `io` reads in 1 MiB blocks, so learning the 200 pages costs the file (92 MB). In a job that also reads
  the raw from the same url the blocks are already in the cache: the label then costs only its SWC files.
- The mapping is fixed, and measured on one brain (2014-06-24). Other brains of the bucket were not read.
- One id per file or per folder; an SWC holding several trees is one id. `type` is not read, so axon and
  dendrite cannot be separate classes of one label; bind two labels for that.
- Straight edges: the line between two nodes is the tracer's approximation of the neurite.
- All tracings are parsed and kept at open (103,107 nodes in 6 MB of text for the tested brain: 0.2 s).

## Tested on

`examples/aws-janelia-mouselight-neuron-tracings.yaml`: brain 2014-06-24, `default.0.tif` and `default.1.tif` as
raws (`tiff-series-glob`, each zyx 200 x 480 x 480 uint16) and the label paired with channel 0: `consensus.swc`
and `dendrite.swc` of its 14 neurons (G-001 to G-015; there is no G-008), `edges: true`, `ids: folder`.

Both TIFFs and the 28 SWC files were fetched once; each figure compares the label this snippet paints with the
image.

- **Inside.** All 103,107 nodes fall in the grid: x 22 to 446 of 480, y 210 to 447 of 480, z 29 to 148 of 200.
  None of the 63,079 marked voxels is on a voxel where the image is 0 (58% of the volume is, outside the brain).
- **The somas** (the root of each `dendrite.swc`) land on the brightest voxels of channel 0. Mean of channel 0 at
  the 14 soma voxels, where the tissue around them is about 16,000:

  | read as | mean | saturated (65,520) |
  |---|---|---|
  | the mapping above | **56,116** | 8 of 14 |
  | one voxel aside in x (-1 / +1) | 33,294 / 43,928 | |
  | one voxel aside in y | 37,849 / 30,322 | |
  | one voxel aside in z | 19,667 / 31,806 | |
  | two voxels aside, any axis | 15,858 to 24,057 | |
  | `floor(p + 0.5)` instead of `floor(p)` | 38,788 | 3 of 14 |
  | x mirrored | 15,699 | |
  | z mirrored | 14,582 | |
  | y mirrored, x and y swapped | 0 and 2,910 (outside the brain) | |
  | a level finer (voxels x 2) | outside the grid | |

- **The whole label.** Channel 0 minus the mean of its 5 x 5 in-plane surround, averaged over the marked voxels:

  | | all 63,079 | dendrite files (3,512) | axon files (61,023) |
  |---|---|---|---|
  | the label | **245** | **1,696** | **204** |
  | x mirrored | 1 | 1 | 1 |
  | shifted 2 or 3 voxels on an axis | 2 to 27 | 15 to 200 | -6 to 23 |

  The same on channel 1 gives -4 for the label, 23 mirrored and -10 to 59 shifted: channel 1 does not show the
  traced neurons (all are `G-`, green), which is why the binding pairs the label with channel 0 only.
- **Edges and ids.** Nodes alone mark 49,453 voxels; 1,767 edges jump over at least one voxel (up to 9), and
  with `edges` 63,079 voxels are marked, on 120 of the 200 pages. With `ids: folder` the ids are 1 to 14 (17,178
  voxels for G-001 down to 634 for G-011), with `file` 1 to 28.
- **Harness.** `smoke` ok from an empty cache, 190,174,951 bytes fetched (the two raws, 92 MB each, and 5.8 MB of
  SWC; the label's TIFF is raw 0's and comes from the cache); the one warning is the label dtype, which the
  record gives as `unknown`. The label opened alone fetches 97,982,543 bytes. `crop --n 4` made 4 crops with each
  of four seeds, no errors; crops of channel 1 carry no label, by the binding, and a crop of channel 0 placed on
  an annotation (page 132, box y 218 x 204) holds ids 1, 4 and 12 in 24 pixels, drawn in the cortex on the
  preview. `verify` reports only `crop.json has no licence`: the Record block of the issue has no licence field.
- **Synthetic files** over the harness's local range server (48 tests, not part of this directory since a
  snippet PR adds nothing outside it): nodes on `floor` of the mapping with an OFFSET, without one, with CRLF and
  a BOM; the urls in any order; edges against a dense sampling of every segment and a segment-box test of each
  marked voxel, axis-aligned edges and nodes exactly on voxel faces; any region (ints, negative ints, slices,
  steps, reversed, empty, out of range) against the same part of the whole array; ids by file and by folder and
  the lower id in a shared voxel; deflated zip members; a server without Range; ImageJ, BigTIFF and big-endian
  stacks; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
