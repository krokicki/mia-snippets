# swc-traces-image-grid-glob-krokicki-177

A label only. Draws centre line tracings kept as **SWC files, one per image**, on the pixel grid of the image
each was traced on, one image per z plane. Written for a deposit where a folder of images has a folder of
tracings beside it, file for file:

```
dataset.zip
  Images- MAX/01.jpg ... 20.jpg        512 x 512 maximum projections of two-photon stacks
  Labels- tracing/01.swc ... 20.swc    the axons of each projection, traced by hand in Vaa3D
```

and a tracing is text:

```
#/home/cb2114/Documents/Axon_tracking_data/Images/01.swc
#vaa3d_traced_neuron
1 3 142.935 4.259 0.000 1.000 -1
2 3 143.745 4.891 0.000 1.000 1
```

`swc-skeletons-tiff-grid-krokicki-101`, the other SWC snippet, puts tracings in um into one 3D volume through a
MouseLight octree `transform.txt`. Here there is no transform, offset or scale: x and y are pixels of a 2D image,
and each file is a plane of its own.

A tracing is a line through points, not a mask: the label says which pixels a traced path passes through, not
how wide the neurite is.

## Urls

The tracings and their images together, in any order: single files or globs (`fnmatch` syntax, `*` also crosses
`/`), as zip members (`<zip url>::<member or glob>`), plain urls or an HTTP directory (`<dir url>/::<glob>`),
expanded with `io.expand`.

- A file whose name ends `.swc` (any case) is a **tracing**.
- Every other file is an **image**: JPEG, PNG or TIFF, told by its first bytes. Only its header is read, for its
  rows and columns (a JPEG's frame header, a PNG's IHDR, the first page of a TIFF); no pixel is decoded.
- A tracing belongs to the image with the same **file name without folder and extension**: `Labels-
  tracing/07.swc` to `Images- MAX/07.jpg`. Nothing inside an SWC file names its image, so the name is all there is.
- **Plane k is the k-th image**, in the order the urls give the images (a glob's matches sorted by name, urls in
  binding order). Give the image urls as the raw's snippet takes them and the label pairs with it plane for
  plane. One image gives `yx`, several `zyx`.

Every image needs its tracing and every tracing its image, once each; the error lists the images without a
tracing, the tracings without an image and the names on both sides. An image without a tracing is not drawn as an
empty plane, since it is not known to hold nothing: leave it out, and bind the raw without it.

## The mapping

```
column, row = floor(x), floor(y)
```

Pixel `i` spans `[i, i + 1)` on each axis, x is the column and y the row of the image as stored, and nothing is
flipped. No param changes this. The SWC does not state it; it was measured on the tested files (below). What every
read checks is that **no node lies outside the image**, which is what a tracing of another image, in another unit
or at another scale gives.

`z` of a node is not read: the plane is the tracing seen along z, which is what a projection image shows. In the
tested files every z is 0.

## The SWC files

- `#` lines are comments and none is read. Blank lines, CRLF line ends and a BOM are accepted.
- Every other line is a node: `id type x y z radius parent`, separated by white space; further fields are
  ignored. `id` and `parent` are whole numbers, `parent` is -1 at a root, and a parent may come later in the file
  than its child. `type` and `radius` are not used (3, and 0 in part of one file; 1.000 throughout).
- **A node id on two lines is one node with two parents**, when both lines give the same x and y. Vaa3D writes a
  node where two paths join that way (`417 3 31.095 474.403 0.000 1.000 416` followed by `417 3 31.095 474.403
  0.000 1.000 466`; three of the 20 tested files have one). Both edges are drawn. The same id at another place is
  refused.
- **A tree** is a set of nodes joined to one another through their parents (so two paths that share a node are one
  tree). Trees are numbered from 1 in the order the file first names a node of them.

## The array

- **Axes** `zyx` (`yx` for one image), shape `(images, rows, columns)` of the first image. `uint16`.
- **Values.** 0 for background, otherwise the tree's number (or 1, see `ids`). Numbers restart in every plane.
  Where two trees meet in a pixel the lower number keeps it, so a tree that another crosses is cut by one pixel
  there. Background means "not traced", not "no neurite".
- **Access** `plane`, and lazy: `open_array` expands the globs (one listing) and reads the first image's header.
  A plane is made when `read` first asks for it, from that plane's image header and SWC file (`io.fetch`, one
  small file each, kept in the job's cache like any member), and its marked pixels are kept, so further crops of
  it cost nothing. `read` paints the region it is asked for. A host that limits requests is asked for the planes
  that are cropped, not for all of them at open.
- **Voxel size** `None`: an SWC file gives positions and no pixel size.

## Params, and how each is chosen

Neither needs `harness describe`; both are choices about the label, not facts to look up in a file. A value that
is not one of the choices raises an error that lists them.

- `edges` (default `false`). `false`: a node marks its pixel. `true`: every pixel that the straight line from a
  node to its parent passes through is marked too (a segment is cut where it crosses a pixel edge), so the tracing
  is a line connected edge to edge. Choose `true` when the label should be the traced path and the nodes lie more
  than a pixel apart, which the node lines show (here a median 1.3 to 2.0 pixels, up to 5.5); choose `false` for
  exactly the points of the file.
- `ids` (default `tree`). `tree`: each tree of a file has its own id, an instance label. `file`: everything in a
  file is 1, a binary centre line label; choose it when the trees are pieces of a tracing and not objects (one
  neurite traced in several parts).

## Refused

Each error names the file and, where there is one, the line. At open: urls without a tracing or without an image,
a file named twice, two tracings or two images of one name, an image without a tracing or a tracing without an
image, a first image that is no JPEG, PNG or TIFF. At `read`, for the plane asked for:

- **a node outside the image**: the error gives the grid, how many nodes are outside, the first of them and the
  range of x and y in the file;
- an image whose rows and columns differ from the first image's (bind images of another size as another array);
- an SWC with no node, a node line with fewer than 7 fields, an id or parent that is not a whole number, x or y
  that is not a finite number, a parent that is not a node of the file, an id at two places;
- more than 65,535 trees in a file with `ids: tree`.

## Known limits

- The checks of a plane happen when it is read, not at open: a binding passes smoke on the plane smoke reads.
- Pairing is by name only. Images of one array share a name only once, so two folders with the same file names
  are two arrays.
- One image size per array; z is not read, so a 3D tracing is drawn as its projection and not into a stack.
- `type` and `radius` are not read: no semantic classes (axon, dendrite) and no width. Lines are one pixel wide.
- Straight edges: the line between two nodes is the tracer's approximation of the neurite.
- An image's header is fetched for every plane read (`io.open`, or the whole file where it is a deflated member);
  a crop job reads that image for the raw anyway.
- Half a pixel is the limit of what the mapping was measured to (below).

## Tested on

`examples/zenodo-1182487-mouse-cortex-axons-2p.yaml`: the 20 maximum projections as raw 0 (`jpeg-zip-glob`, zyx
20 x 512 x 512), the 20 binary masks as one label and the 20 tracings as the other (`edges: true`), both paired
with raw 0; the 3D stacks are further raws without labels.

The 20 SWC files, the 20 JPEGs and 9 of the masks were fetched and compared with what this snippet draws.

- **The files.** 11,409 node lines in 20 files (270 to 1,017 each), x and y from 0.00 to 511.00, every z 0.000. 41
  trees, 1 to 5 a file. `06.swc`, `08.swc` and `16.swc` each have one node id on two lines.
- **Orientation.** Mean of the projection (0 to 255) at the pixels of the nodes, all 20 images; a whole image
  averages 6 to 21:

  | read as | mean |
  |---|---|
  | `floor(x), floor(y)` | **46.6** |
  | `floor(x + 0.5), floor(y + 0.5)` | 46.1 |
  | one pixel more in x / in y | 44.7 / 44.7 |
  | y mirrored | 14.7 |
  | x mirrored | 15.1 |
  | x and y swapped | 14.8 |

  On the masks, 73% of the nodes of the first two files lie inside the mask (which covers 2 to 4% of the image)
  against 5% or less mirrored or swapped.
- **Half a pixel.** With the image read as samples at whole numbers and interpolated, the brightness under the
  nodes moved by d along one axis is centred on d = -0.44 (x) and -0.46 (y) over the 20 projections, and the mask
  under them on -0.73 and -0.68 over 9 masks. A node at x is thus at x - 0.5 in pixel centres, i.e. in the pixel
  `floor(x)`; rounding would sit half a pixel off.
- **The label.** Nodes alone mark 11,263 pixels in dots (up to 282 separate pieces a tree); with `edges` 24,447
  pixels, every tree one 8-connected piece except where a tree with a lower number crosses it (7 trees are cut in
  two). The projection under the drawn lines is 26 to 77, a file, against 6 to 21 for its whole image; 64% of the
  line pixels lie inside the 9 masks.
- **Harness.** `smoke` on the example binding: ok, raw 0 and both labels 20 x 512 x 512, the stacks 18 to 48
  planes; 252,019,931 bytes fetched (the zip, which the mask snippet stages whole, and the 20 stacks; the SWC and
  JPEG members were in the cache from the comparison above). The two warnings are dtypes: raw 0 (the JPEGs are
  uint8, the record's uint16 is the stacks') and this label (the record says `unknown`). `crop --n 4` on the
  binding: 4 crops, no errors. `crop --n 4` of raw 0 alone with both labels: 4 crops, each with 1 to 3 ids in 367
  to 889 line pixels, 79 to 83% of them inside the same crop of the binary mask and on raw pixels 2 to 8 times as
  bright as the crop's mean; on the preview the line runs along the axon. `verify` reports only `crop.json has no
  licence`: the Record block of the issue has no licence field.
- **Synthetic files** over the harness's local range server (21 tests, not part of this directory since a snippet
  PR adds nothing outside it): nodes on `floor`, planes in image order whatever the url order; edges against a
  dense sampling of every segment and a segment-box test of each marked pixel, axis-aligned edges and nodes on
  pixel edges; a node with two parents; ids by tree and by file and the lower id in a shared pixel; any region
  (ints, negative ints, slices, steps, reversed, empty, out of range) against the same part of the whole array;
  that a read fetches only its plane; JPEG (grey, RGB, long APP segments), PNG, TIFF (stack, BigTIFF, big-endian)
  grids; stored and deflated members, plain urls, a server without Range; CRLF and a BOM; and every error above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
