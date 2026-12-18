# neurofly-db-skeletons-tiff-grid-i798

A label only. Draws the **morphology graph that NeuroFly keeps in an SQLite file** (`<stem>.db`) as
one-voxel-thin lines on the grid of the **multi-page TIFF it was traced in** (`<stem>.tif`), as a `zyx` integer
label: 1 on the skeleton (default) or the number of each tree (`ids: component`), 0 elsewhere.

Written for Zenodo 13328867 (NeuroFly Neuron Reconstruction Dataset), whose seven standalone volumes each come
with a database of the same stem:

```
RM009_axons_1.tif   1000 pages of 1000 x 300 uint16     RM009_axons_1.db    6622 nodes,  73 trees
RM009_axons_2.tif   1000 pages of 1000 x 300            RM009_axons_2.db    7377 nodes, 101 trees
RM009_arbor_1.tif    800 pages of  600 x 300            RM009_arbor_1.db    7957 nodes,  91 trees
RM009_noisy_1.tif    320 pages of  320 x 320            RM009_noisy_1.db     723 nodes,  13 trees
RM009_noisy_2.tif    320 pages of  320 x 320            RM009_noisy_2.db    1163 nodes,  17 trees
fmost_test.tif       320 pages of  320 x 320            fmost_test.db       6785 nodes, 127 trees
z002_dendrites.tif   800 pages of  800 x 600            z002_dendrites.db  14507 nodes,  83 trees
```

The TIFFs are plain uncompressed stacks written by tifffile (series `QYX`, description `{"shape": [...]}`), read
as raw by `tiff-zip-member-i566` with no params.

## The database

An SQLite 3 file with three tables. Two are read:

```
nodes(nid INTEGER PRIMARY KEY, coord TEXT, creator TEXT, status INTEGER, type INTEGER, date, checked INTEGER)
edges(src INTEGER, des INTEGER, date, creator TEXT, PRIMARY KEY (src, des))
segs(sid INTEGER PRIMARY KEY, points TEXT, sampled_points TEXT)        not read
```

- `nodes.coord` is the JSON text of three whole numbers, e.g. `[1, 255, 139]` (stored as a blob or as text).
- `edges` holds an edge in both directions (`9 -> 10` and `10 -> 9`). It is drawn once. An edge from a node to
  itself (0 to 11 per file here) draws nothing more than its node.
- `nodes.status` is NULL in the three `RM009_a*` files and 1 in the other four; nodes of either are drawn.
- `creator` (`seger`, `astar`, `tester` or NULL), `type` (0; 1 on 7 nodes of z002_dendrites), `date` and
  `checked` (0 or 1) are not read: every node and every edge of the file is part of the skeleton.
- `segs` is not read. It holds the dense points of the segments the segmenter (`seger`) found, before
  proofreading: 0.8 to 5.6% of its `sampled_points` are no longer nodes, and the nodes and edges that `astar` and
  `tester` added are not in it. The graph is the proofread state; `segs` is where it started.

What the columns mean is taken from the seven files, not from NeuroFly's source, which this job could not reach.

## The mapping

**`coord` is `[page, row, column]` of the TIFF as tifffile reads it, counted from 0: `coord[0]` is z, `coord[1]`
is y, `coord[2]` is x.** No offset, no scale, no mirror.

No file states this; it was measured on all seven volumes as the mean of the image at the nodes, for every
assignment of the three numbers to the three axes that keeps the nodes inside the grid, and for each axis
mirrored:

| volume | image mean | at the nodes, `[page, row, column]` | best other assignment or mirror |
|---|---|---|---|
| RM009_axons_1 | 399 | 11391 | 632 |
| RM009_axons_2 | 424 | 10134 | 609 |
| RM009_arbor_1 | 614 | 7044 | 698 |
| RM009_noisy_1 | 643 | 3336 | 737 |
| RM009_noisy_2 | 667 | 3627 | 744 |
| fmost_test | 179 | 330 | 181 |
| z002_dendrites | 166 | 928 | 194 |

The three cubes (320^3) admit all six assignments, so there the image alone decides; in the others the sizes
already exclude most (RM009_axons_1's nodes span 0-999, 0-859, 0-299 in a 1000 x 1000 x 300 grid).

The array is `zyx` with the shape `(pages, rows, columns)`, the grid `tiff-zip-member-i566` gives the same file.
Whether the page axis is the microscope's z is not stated anywhere in the deposit; the label lies on the raw
either way, because both index the stored array.

## What is drawn

- Every node marks its voxel.
- Every edge marks the voxels of the straight line between its two nodes: one voxel per step along the axis on
  which the nodes lie furthest apart, the other two coordinates rounded (a half goes up), from the node of the
  lower `nid` to the other. The line is one voxel thin and its voxels touch at a face, an edge or a corner
  (26-connected). That is how the deposit's own rasterised skeletons look (`*_labeled.zip::*/skels/mask_N.tif`:
  thin lines of 1 whose voxels mostly have two 26-neighbours and often no face neighbour), and how the dense
  points of `segs` follow one another.
- Nodes are about 3.6 voxels apart (median edge length; the segmenter keeps every third point of a segment), so
  nodes alone would be a dotted line. With the edges drawn, 96.7 to 99.9% of the dense `segs` points lie on the
  label or touch it, and the image under the label is as bright as at the nodes (RM009_axons_1: 11321 against
  11391).

`access` is `plane`: the graph is read once at open and a read paints the region it is asked for at no further
cost. `voxel_size_nm` is None: the database states no unit.

## Urls

Exactly two, told apart by their first bytes, so in any order:

- the database (`SQLite format 3`): fetched whole (0.2 to 3.6 MB here) and opened read-only;
- the TIFF (TIFF or BigTIFF magic): read for its grid only, through tifffile's first series, never a pixel. For
  these files that is the first page and its description. A deflated zip member is fetched whole.

The error of a wrong set says what each url holds.

## Params, and how each is chosen

Neither `harness describe` nor any other tool is needed.

- `ids` (default `one`).
  - `one`: every voxel of the skeleton is 1, `uint8`. A binary label, as the deposit's `mask_N.tif` blocks are.
  - `component`: a voxel holds the number of its tree, `uint16` (`uint32` above 65535 trees). The trees are the
    connected components of the graph, numbered from 1 in the order of their lowest `nid`; a node without an
    edge is a tree of its own. Where the lines of two trees share a voxel, the lower number keeps it.

  Choose `component` for an instance label of the traced neurites, `one` otherwise. The edges are the file's, so
  the trees are too; whether a tree is a whole neuron or the piece of one that lies in the block is not stated.
  An `ids` that is neither raises an error that describes both.

## Refused

Each with an error that says what the file holds:

- urls that are not one SQLite file and one TIFF;
- an SQLite file without `nodes(nid, coord, status)` and `edges(src, des)`: the error lists its tables, or the
  columns of the table that falls short (an `orbit.db` is such a file);
- a `nodes.status` other than NULL or 1, with the count of each value: what it would mean (a removed or hidden
  node) is not known from these files, so nothing is guessed;
- a `coord` that is not three whole numbers: a coordinate between two voxels is not rounded onto one;
- **a node outside the grid**, never moved onto it: the error gives the first such node, the span of the nodes on
  each axis and the grid. The graph belongs to another TIFF, to a cropped or resampled copy, or to a larger
  volume;
- an edge that names a node the table does not have, or whose `src` or `des` is not a whole number;
- a database without a node;
- a TIFF whose first series is not a stack of single-sample pages (`QYX`, `ZYX` or `IYX` once axes of length 1
  are dropped): a single page, RGB pages, or a stack with a channel axis;
- a TIFF whose Orientation tag is not 1 (top left): the coordinates index the stored array, and a reader of the
  raw may turn the picture round.

## Known limits

- A skeleton is a line, not a volume: the label says which voxels the traced centre line passes through, not how
  wide the neurite is. On one plane it is a few voxels where a neurite crosses it and a short line where one runs
  in the plane: 0.007% (RM009_axons_1) to 0.06% (fmost_test) of a volume is labelled.
- A line between two nodes is straight. Where an annotator placed nodes far apart (`tester` edges in the two
  noisy volumes: 28 edges of RM009_noisy_1 are longer than 12 voxels, the longest 63.8; 58 of RM009_noisy_2, the
  longest 28.0) the neurite between them may leave the line. The image along most of those edges is brighter
  than the volume (median over the edges 1099 and 992, the volumes' means 643 and 667), but along 27 of the 86
  it is less than a quarter above the volume's mean, and along one below it: a faint stretch, or one the
  annotator bridged. They are drawn as the file states them. Every edge of the other five volumes is at most 7.7
  voxels long.
- `z002.db` (300830 nodes, coordinates up to `[7198, 7661, 11993]`) is the graph of the whole brain in
  `z002.zarr.zip`, not of a TIFF; it has the same tables, but this snippet takes its grid from a TIFF only.
- The `mask_N.tif` blocks of the `*_labeled.zip` files are already rasterised and are read by
  `tiff-zip-member-i566`; the z002 blocks' `img_N.json` point lists are not read here.
- Only stores read through `io` over HTTP were tested; a database or TIFF that is a zip member goes through the
  same code (`io.fetch`, and `io.open` with a whole-file fallback) and was tested on local files only.
