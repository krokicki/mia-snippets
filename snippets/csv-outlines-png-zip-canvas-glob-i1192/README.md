# csv-outlines-png-zip-canvas-glob-i1192

The label that goes with a raw array of `png-zip-canvas-glob-i323`: cutout PNGs of differing size in a zip, one
per z plane in the centre of a canvas, and beside them in the same zip a CSV table with one row and one outline
per cutout. Each outline is filled with 1 on its cutout's plane; the array is `zyx` uint8.

Written for `zenodo-10410655-ude-diatoms-in-the-wild` (83,570 cutouts of diatoms from slide scans, annotated in
BIIGLE).

## What it reads

- **The zip** (the one url, the raw array's): its directory gives the files that `glob` matches, sorted by
  member name as the raw array sorts them.
- **The table** (`params.table`, a member of the zip): comma separated with a header, strings quoted. The
  columns are found by name:
  - `cutout_filename`: the PNG's name without folders. One row per file; a second row for a file raises.
  - `image_filename`: the slide the cutout was taken from.
  - `bbox_x0`, `bbox_y0`, `bbox_x1`, `bbox_y1`: the cutout's box in the slide, whole numbers.
  - `shape` and `points`: `Polygon` `[x0, y0, x1, y1, ...]`, `Rectangle` (four corners, 8 numbers, rotated) or
    `Circle` `[x, y, r]`, in slide coordinates.
- **PNG headers** (IHDR, 24 bytes of a member): of the plane that `read` is asked for, and at open of the few
  files whose size the table leaves open (below). No pixel of an image is read.

## The outline in the cutout

A cutout is the pixels `max(bbox_x0, 0) .. bbox_x1` by `max(bbox_y0, 0) .. bbox_y1` of its slide, both ends
included, as far as the slide reaches. So its PNG is `bbox_y1 - bbox_y0 + 1` by `bbox_x1 - bbox_x0 + 1` (not
the difference, as a box with an open end would be), and smaller where the box crosses an edge of the slide.
In the dataset the box is the outline's extent rounded to whole numbers; 371 boxes start below 0 and their
files are named `...x_0...` or `...y_0...`.

The outline in the cutout is `points` minus the cutout's corner `(max(bbox_x0, 0), max(bbox_y0, 0))`. Pixel
`(row, column)` is 1 when its centre `(column + 0.5, row + 0.5)` is inside the outline (for a polygon: a
nonzero winding number, so a loop of an outline that crosses itself is filled too). What lies outside the cutout
is cut off. On the plane the outline is moved with its image, by `((H - h) // 2, (W - w) // 2)` for a canvas
`H x W` and a PNG `h x w`.

Whether a whole-numbered coordinate is a pixel's corner or its centre is not in the files; the corner is
taken (BIIGLE's image coordinates start at the corner of the first pixel). The other reading moves an outline
by half a pixel.

Checked at open, each raising with the row: the outline lies within its box (to 1 pixel); a file name ending
`.x_<n>.y_<n>.png` states the corner the row gives; every file of the glob has a row and every row's file is in
the zip.

## Which files are planes, without reading every header

The raw array divides the files by the sizes in their PNG headers (`larger_than`, `oversize`), which means
reading all of them: here 2 GB. This snippet takes the same decisions from the table where the table settles
them:

- a cutout is **no larger** than its box from `max(bbox, 0)` on;
- it is **no smaller** than the part of that box which its slide is known to hold: the slide reaches at least
  as far as the corner of every cutout taken from it (the largest `bbox_x0` and `bbox_y0` among the rows with
  the same `image_filename`).

If both sizes fit a `canvas` or `larger_than`, or neither does, the table decides. Otherwise the file's PNG
header is read, and its size must lie between the two. In the dataset that is 81, 93 and 14 headers for the
three arrays of the example, instead of 83,570; the planes counted are the raw's 71,984, 10,398 and 1,188.
Sizing by the box alone gives 71,982, 10,400 and 1,188: two cutouts at the far edge of their slides are
smaller than their boxes by enough to change arrays.

`read` reads the header of each plane's PNG (its size places the outline) and raises when the size is not one
its row allows. A file larger than its box, or smaller than the slide's known extent allows, is therefore
reported when it is read, not before: `count` is the check at open that the array has the raw's number of
planes.

## Params

All but `table` are the raw array's, copied.

- `table`: the member name of the CSV. Without it the error lists the members that the glob does not match.
- `glob`: the raw's glob.
- `canvas`: the raw's canvas. Without it the error gives the spread of the heights and widths of the table's
  boxes; the canvas to give is the raw's.
- `larger_than`, `oversize`: the raw's, when the raw has them.
- `count`: the raw's. Give it.

## Known limits

- One zip, which holds both images and table; one outline per cutout.
- Every plane has value 1 for its object: the table's `annotation_id`, taxon (`type`, `genus`, `species`,
  `subspecies`) and `annotator` are not in the label.
- `Rectangle` and `Circle` outlines are "roughly manually defined borders" (the dataset's description): the
  label is the annotated shape, not a segmentation of the valve. In the dataset 74,626 rows are rectangles,
  7,256 circles and 1,688 polygons.
- A table that states the slides' sizes would make the header reads at open unnecessary; this one does not.
- Reading a plane costs one 1 MiB block of the zip for the header unless the raw array has read that file in
  the same job.
