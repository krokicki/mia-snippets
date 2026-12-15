# jpeg-png-yolo-boxes-zip-canvas-i489

YOLO box tables in one zip and the 8-bit JPEG or PNG image each was drawn on, one table per z plane, for a set
where a file name stem can have several images that are **different pictures**.

Written for a set of sputum smear photographs (issue 489) in which 212 stems have a `.jpg` and a `.png` of
different fields of view and sizes with one box table between them, the JPEGs have three sizes and the PNGs
nineteen.

## What it reads

- **One url: the zip** (a plain URL, read by range; no `::member`). `params.images` and `params.tables` are
  `fnmatch` patterns over its member names (`*` also crosses `/`).
- **Tables**: text files with one row per box, `class x_center y_center width height`, the four numbers as
  fractions of the width and height of the image the box was drawn on. An empty file is an image without boxes.
  A row with more numbers (a polygon) raises.
- **Images**: 8-bit JPEG (grey or three components) and PNG (grey or RGB, no palette, alpha or 16-bit). A file is
  read as what its first bytes say it is.
- **Planes**: one per table, sorted by member name. An image that no table takes has no plane.
- Without `boxes` the array is the images: `zcyx` uint8 for colour (c = R, G, B), `zyx` for grey. With `boxes` it
  is the tables painted on their image's grid: `zyx` uint16, every box filled, 0 elsewhere.

Give a raw and its labels the same `images`, `tables`, `canvas`, `leave_out` and `count`: plane k of both is then
table k and the image it takes.

## How a table finds its image

By file name stem (the name without folder and extension) and, among the images of that stem, by the pixel grid:

> A table **fits** an image of X x Y pixels when, for every box, both edges along x times X and along y times Y
> are multiples of 0.01 pixel, or, for every box, centre and size are, within the rounding of the table's numbers.

An annotation tool keeps a box in pixels of the picture it shows, whole or with two decimals, as corners or as
centre and size, and divides by the picture's size when it writes the table. Multiplied by the size of that
picture the numbers fall back on hundredths of a pixel; multiplied by another size they do not.

The rounding is read from the table itself. When all its numbers have the same count `d` of decimals (up to 12)
they were rounded to `d` decimals, and each may be 0.5e-d from what was meant (an edge, centre -+ size / 2, 1.5
times that). Otherwise the numbers are doubles written in full and exact (1e-6 px is allowed for arithmetic).

A table must fit **exactly one** image of its stem:

- one fit: that image is the table's plane, the other images of the stem are left out;
- no fit: the picture the table was drawn on is not among `images`. Read raises, naming the table and each image
  with its size and how many times the rounding it is off. This holds for a stem with one image too, so a table
  is never painted on a picture it was not drawn on;
- several fit: the boxes are too few, or the numbers too coarsely rounded, to tell the pictures apart. Read
  raises the same way. (With 6 decimals and images about 1,500 px wide, one edge fits by chance about one time in
  four, one box one time in 300; with 4 decimals everything fits and nothing can be told.)
- no boxes: the table says nothing. It takes the one image of its stem; where the stem has several, **open**
  raises and lists such tables, until `leave_out` names them.

The headers of a plane's candidate images are read when the plane is read, so a misfit is found at read. Every
table is read at open (they are small and usually lie together in the zip), so empty tables with several
images, class ids without a name and a wrong `count` are found there.

## Params

| param | for | how it is chosen |
|---|---|---|
| `images` | every array | Pattern for the images. Leave it out and the error lists the zip's folders and extensions with their file counts. It may, and here must, match all images of a stem. |
| `tables` | every array | Pattern for the box tables, chosen from the same error. Each must be the only table of its stem and have an image of that stem. |
| `boxes` | labels | `instance`: each box filled with its 1-based row number in its table. `semantic`: with its class id + 1. Where boxes overlap the smaller is on top (file order breaks ties). |
| `classes` | labels | Class names in id order, the first is id 0. The tables hold ids only, so the names come from the dataset's description. Leave it out, or name too few, and open lists every id the tables use with its row count, and the tables of an id that is in three tables or fewer. |
| `overhang` | labels | Pixels a box may reach past its image (it is clipped). Default 0: read raises on such a box and says how far it reaches. An edge within the table's rounding of the image edge is on it and needs none. |
| `canvas` | every array | `[Y, X]`: the shape of every plane when images differ in size. Each image and its boxes sit unchanged at the top left, 0 beyond. Without it, the first image that differs from the first plane's raises at read with its shape and the canvas that holds both; a canvas that is too small raises the same way. The largest height and width among the images holds them all. |
| `leave_out` | every array | Member names of tables that get no plane: those open or read raised on (they are named in the error), or one with a class id nobody can name. |
| `count` | every array | Planes the array must have: tables matched less those left out. On another number open says what the patterns matched: tables by how they are written, how many have several images, how many are left out. |

No param needs `harness describe`: each is chosen from the snippet's own errors and from `harness list` of the zip.

## Painting

A box covers every pixel it touches: its edges, in pixels of its image, are moved outwards to pixel boundaries,
an edge within the table's rounding of a boundary being on it (so a 6-decimal table whose box ends at pixel
463.0008 ends at 463, not 464). The rounding counts up to 0.005 px here: a table rounded more coarsely has its
edges moved outwards like any other. A box with nothing on its image raises.

## Cost

Open: the zip's directory, the tables and the header of the first plane's image (2.5 MB for both arrays of the
tested set, whose 1,438 tables lie in the zip's first 384 KB). Read: the first 64 KiB of each candidate image
of the plane and, for an image array, the image whole; by range, in the 1 MiB blocks `io` keeps. `harness fetch`
caches the zip whole, and the reads are then local.

## Limits

- One zip, plain URL. No HTTP directory, no nested zip, no member urls.
- Whether a table fits is a test of its numbers, not of the picture's content. A table whose numbers were
  rewritten (rescaled, rounded to few decimals, augmented) fits nothing or everything and raises; such a set
  needs another reader.
- A grid coarser or finer than 0.01 px is not tried.
- The images of one array must all be grey or all colour.
- A JPEG with an Exif orientation of 2..8 is returned as stored, and a table with boxes on such an image raises:
  boxes are not turned. A PNG's orientation chunk is not read.
- `canvas` pads; it does not crop or resample. A crop across an image's right or bottom edge shows 0 there.
- Pixel size is not reported (JPEG and PNG densities describe print size).

## Tested on

`mendeley-34gymtj5yc-tb-sputum-zn-bounding-boxes`: 1,438 tables and 1,650 images (1,426 JPEG of 1632x1224,
640x640 and 640x480; 224 PNG of 19 shapes). Read in full: each of the 1,397 tables with boxes fits exactly one
image of its stem (1,279 JPEG, 118 PNG; of the 211 stems with two images and boxes, 105 take the JPEG and 106
the PNG), and the nearest miss among the images not taken is 1.9 times the rounding. The binding leaves two
tables out (one empty with two images, one with an unnamed class id), sets `canvas: [1224, 1632]` and
`overhang: 1`; all 1,436 image planes equal a separate decode and all 1,436 label planes were painted and checked.
