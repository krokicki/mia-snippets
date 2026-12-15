# jpeg-yolo-boxes-canvas-i457

Reads a set of 8-bit JPEG images as one array, one image per z plane, and the YOLO box tables that belong to
them (one `.txt` per image, rows `class x_center y_center width height`, the four numbers as fractions of the
image's width and height) as label planes on the same grids. The files are zip members or files of an HTTP
directory chosen by glob urls, or plain urls.

It is `jpeg-yolo-boxes-2` with two differences, both needed by a set of synthetic composites (cells pasted on
backgrounds, the boxes written by the program that pasted them):

- **A box that the frame cuts is clipped to its image**, however far it reaches past the edge. `jpeg-yolo-boxes-2`
  raises unless its `overhang` is at least the largest overhang of the set, which is meant for tables that are a
  pixel off and has to be measured over every table. Here only a box that keeps **no** pixel of its image raises
  (see *Boxes*).
- **`canvas` places images of differing height and width on planes of one shape**, where
  `jpeg-yolo-boxes-2` needs every image of an array to have one shape and the file names do not tell the shapes
  apart. See *What the fill means* before using it.

It does not read PNG content and does not turn boxes by an Exif orientation; `jpeg-yolo-boxes-2` does both.

## What it returns

- **Images** (urls without a `.txt`): axes `zcyx` with c = R, G, B for three-sample JPEGs, `zyx` for grey ones
  (decided by the first image; a file of the other kind raises at `read`), `uint8`, decoded by libjpeg
  (`imagecodecs`) and returned as stored. z is the images in binding order, each glob url's matches sorted by
  name (as strings: `10.jpg` before `2.jpg`). z is a stack of independent images, not depth.
- **Boxes** (urls with `.txt` tables, `boxes` and `classes` set): axes `zyx`, `uint16`, 0 where no box is.
  Plane k is the table of image k. A label array's urls are **the image urls of its raw, in the raw's order,
  followed by the tables' urls**: the images give the z order and each plane's grid, and a table is paired with
  the image of the same file name stem (`Train/7.txt` with `Train/7.jpg`), wherever the two files are. Every
  image must have exactly one table and every table an image, or open raises and names the files; a `.txt` that
  is not a box table (`classes.txt`) has to be left out by the glob (`[0-9]*.txt`).
- **Voxel size** `None`: a JPEG's density is a print size and a box table has none. **Access** `plane`.

## Boxes

- A box's edges, in pixels of **its own image** (`x_center * width` and so on, the image's width and height read
  from its JPEG header), are moved outwards to pixel boundaries: a box covers every pixel it touches. An edge
  within 1e-6 px of a boundary is on it, since the fractions are rounded decimals.
- **Clipping.** The part of a box that lies past the image's edge is dropped; the part on the image is filled.
  Nothing limits how far a box may reach out, so this snippet does not tell a cut object from a table that is
  drawn a little off its grid. What it does refuse is a box with nothing on the image at all (wholly outside,
  or of zero or negative width or height): that is not a box of this image, and it is what a table in pixel
  units or belonging to another image produces. The error gives the box, its pixels and its fractions.
- `boxes: instance` fills each box with its 1-based row number in its table (ids restart in every plane; blank
  lines are not counted). `boxes: semantic` fills it with its class id + 1, so the value is the 1-based position
  of the class in `classes`.
- Boxes are painted largest first, by the area left after clipping, so where two overlap the smaller one is on
  top; of two equal ones the later row. An overlapped pixel carries one value, and a box that others cover
  completely is not in the plane.
- An empty table is an all-background plane. A row that is not five fields (a polygon row has more), a class id
  that is not a whole number, or a value that is not finite raises with the file and line.
- An image with an Exif orientation of 2..8 whose table has boxes raises: its stored pixels are turned against
  the picture a viewer shows, and this snippet does not decide which of the two the boxes are drawn on
  (`jpeg-yolo-boxes-2` has `drawn_on` for that). No tag, 0 and 1 turn nothing.
- **The labels are boxes, not masks.** A plane says where a box was drawn, not where a cell's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.

## Choosing params

No param needs a look into the files with another tool: each is given by the record or by this snippet's errors.

- **`boxes`** (label arrays, required there): `instance` or `semantic`, from what the labels are to say. One
  raw can have a label array of each.
- **`classes`** (label arrays, required there): the class names in class id order, the first is id 0, from the
  record (or the set's `classes.txt`). The tables hold ids only, so the names cannot come from them. Leave
  `boxes` or `classes` out and open raises with the class ids the first table uses and their row counts; a row
  whose id is past the list raises at `read` with the ids its table uses. In `instance` mode the names are not
  painted, but the list still bounds the ids.
- **`canvas: [Y, X]`**: leave it out first. Every image must then have the first image's shape, and one that
  differs raises at `read`, naming the file, its shape, and the smallest canvas that holds it and the first
  image. Where the names tell the shapes apart, bind each shape as its own array by glob instead (no fill).
  Where they do not, set `canvas` to the largest height and the largest width, on the raw and on its labels
  alike (the harness refuses a label whose shape is not its raw's). An image larger than the canvas raises at
  `read` with its shape and the canvas that would hold it, so a canvas that is too small is never silently
  wrong; it is known to be large enough only once every plane has been read (`harness describe --binding
  --planes <count>` reads every label plane through this snippet, and a label plane checks its image's header).
- **`count`**: the number of images the urls name, from a complete listing. Open raises on another number,
  giving the number it found.

## What the fill means

With `canvas`, the snippet **adds pixels the files do not hold**. An image sits unchanged at the top left of its
plane (file pixel (y, x) is plane pixel (y, x), so a box's pixels are plane pixels) and the rest of the plane is
0, in the images and in the boxes. Nothing is cropped or resampled.

- The 0 beyond an image is not data, and an image may hold real 0 pixels too. The plane does not carry its
  image's extent; the image's JPEG header does.
- The harness draws crops anywhere on the canvas. A crop can show the right or bottom edge of a smaller image
  with black beyond it, and its intensity stretch includes the fill. A crop wholly in the fill is constant and
  the harness's content filter drops it.
- One large image sets the canvas for all. It suits a set where nearly all images have the canvas's shape; a
  very mixed set is mostly fill.

## Cost

- `open_array` reads the listings (a zip's directory), the first image whole (for its header: a deflated zip
  member cannot be read in part) and, for a label array, the first table. It reads no other file: the shapes of
  the other images are checked at `read`, plane by plane. Measuring a canvas or listing the shapes at open would
  mean fetching every image (one request each, 0.7 GB for the example's larger folder).
- `read` of an image plane fetches and decodes that file whole, whatever the region; the last plane built is
  kept, so the c planes of one image cost one decode. A label plane fetches its image (for the header, nothing
  is decoded) and its table, and paints the whole plane.
- Every file is taken with `io.fetch`, one request of the file's own length per file, cached. A zip member
  read by range would cost the 1 MiB blocks it lies in, which is more than a small image or a table.

## Known limits

- The fill, above. Shapes are not listed: an array without `canvas` learns of a second shape only when `read`
  meets it.
- Clipping has no bound, above: a table drawn slightly off its image is clipped like a cut object.
- Each plane is a whole canvas in memory (24 MB for 3 x 2464 x 3280); reading a z range stacks that many.
- 8-bit baseline or progressive JPEG with one or three components only: no 12-bit, no CMYK, no PNG named
  `.jpg`. More than 65,535 boxes in one table raise.
- YOLO polygon rows, and a class list other than `classes`, are not read.
- Grey JPEGs, the HTTP-directory form of the glob and plain urls were exercised on hand-made files only; the
  example is colour JPEGs in one zip.

## Example

`examples/figshare-14818080-trypan-blue-cells-yolo.yaml`: figshare 14818080, one 1.06 GB zip. `Real World
Images/` holds 39 photographs of trypan-blue-stained cells with hand-made tables, `Synthetic Image
Dataset/Train/` 2,192 and `/Validation/` 250 composites with generated tables; all JPEGs are deflated members,
three-sample `uint8`, without an Exif orientation other than 1. Classes: 0 Live Cell, 1 Dead Cell.

The shapes below are the JPEG headers of all 2,481 images, read through `io` for this binding:

| folder | images | shapes (Y x X: files) |
|---|---|---|
| `Real World Images/` | 39 | 1936x2592: 1-21; 660x880: 22, 28; 330x440: 23-26, 29-32; 500x666: 27; 399x532: 33-38; 480x640: 39 |
| `Train/` | 2,192 | 2464x3280: 1-2000; 1936x2592: 2001-2068, 2097-2164 (136); 330x440: 2069-2072, 2081-2096, 2165-2168, 2177-2192 (40); 500x666: 2073-2076, 2169-2172 (8); 660x880: 2077-2080, 2173-2176 (8) |
| `Validation/` | 250 | 2464x3280: all |

- **Bound as eight raws with an `instance` and a `semantic` label each.** The real images are six raws, one per
  shape, by numbered globs and without `canvas` (the numbers tell the shapes apart). Validation is one raw
  without `canvas`. Train is one raw with `canvas: [2464, 3280]`, shape `(2192, 3, 2464, 3280)`: its 192 smaller
  images lie at the top left of their planes and 4.8% of the array is fill. The table above would also let
  Train be bound as five arrays without fill.
- **Clipped boxes.** 1,489 of Train's 102,361 boxes (in 762 tables) and 200 of Validation's 13,239 (in 100
  tables) reach past their image, by up to 37 and 32 px: pasted cells that the frame cuts. Six real boxes are
  one pixel over. No box lies wholly outside its image, and none is hidden under others.
- **Empty tables.** Train 1001-2000, 2017-2020 and 2097-2192 (1,100), Validation 126-250 (125) and real `5.txt`
  are empty; the images looked at (`Train/1500.jpg`, `Train/2110.jpg`, real `5.jpg`) hold background, debris and
  clumps but no single cell.
- **Tested on every plane.** All 2,481 image planes and both label planes of each were read through the snippet
  (the harness loader, the example binding) and compared with a separate reading of the same members
  (`imagecodecs` and a separately written rasteriser): each image plane holds its file at the top left and 0
  elsewhere, each label plane equals the separate rasterisation, each `semantic` plane is its `instance` plane
  with every id replaced by its row's class, and a 256x256 region read of an image plane equals the same cut of
  the whole plane.
  The planes the issue names are among them: `Validation/61.txt` (z 208, box 9 clipped at the bottom edge),
  `Train/481.txt` (z 1617) and `Train/2079.jpg` (660x880, z 1200) and `Train/2172.jpg` (500x666, z 1304) on the
  canvas, each read after plane 0 of its array (`1.jpg`).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
