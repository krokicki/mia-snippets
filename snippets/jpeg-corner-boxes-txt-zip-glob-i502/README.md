# jpeg-corner-boxes-txt-zip-glob-i502

Reads a set of 8-bit JPEG images as one array, one image per z plane, and the **pixel-corner box tables** that
belong to them as label planes on the same grids. A box table is a text file without a header, one per image,
one row per box: a whole class index and the four corners of the box in pixels of its image, separated by blanks:

```
0 213.02 764.11 289.02 856.11
0 197.74 -2.46 261.74 57.54
2 531.5 514.63 590.5 573.63
```

The files are zip members or files of an HTTP directory chosen by glob urls, or plain urls.

It is not a YOLO reader: a YOLO row holds a centre and a size as fractions of the image, and the catalog's YOLO
snippets read these numbers as such (`jpeg-yolo-boxes-2` on this set: a box "766029 px past the edge"). The other
readers of pixel corners take a CSV table, a pickle, XML or JSON, not one text file per image.

## What it returns

- **Images** (urls without a `.txt`): axes `zyx` for grey JPEGs, `zcyx` with c = R, G, B for three-sample ones
  (decided by the first image; a file of the other kind raises at `read`), `uint8`, decoded by libjpeg
  (`imagecodecs`) and returned as stored. z is the images in binding order, each glob url's matches sorted by
  name (as strings). z is a stack of independent images, not depth.
- **Boxes** (urls with `.txt` tables, `boxes` and `order` set): axes `zyx`, `uint16`, 0 where no box is.
  Plane k is the table of image k. A label array's urls are **the image urls of its raw, in the raw's order,
  followed by the tables' urls**: the images give the z order and each plane's grid (read from the JPEG header),
  and a table is paired with the image of the same file name stem (`bounding_boxes/a (2).txt` with
  `images/a (2).jpg`), wherever the two files are. Every image must have exactly one table and every table an
  image, or open raises and names the files; a `.txt` that is not a box table (a list of file names) has to be
  left out by the glob.
- Every image of an array has the first image's shape. One that differs raises at `read` with its name and
  shape: images of another shape are bound as an array of their own, by urls or globs that tell the names apart.
- **Voxel size** `None`: a JPEG's density is a print size and a box table has none. **Access** `plane`.

## Boxes

- **`order` says which of the four numbers is which.** The file does not: a row is a box in one order if its
  minimum is below its maximum on both axes, which leaves at least `y x y x` and `x y x y` for every table.
- A corner between pixels is moved **outwards** to a pixel boundary, minima down and maxima up, so a box covers
  every pixel it touches (as the catalog's other readers of fractional corners do): `213.02 .. 289.02` is rows
  213..289, 77 of them. A whole number is a boundary: `0 .. 1024` is rows 0..1023.
- **Clipping.** The part of a box past the image's edge is dropped and the part on the image is filled. Nothing
  limits how far a box may reach out. A box with nothing on the image (wholly outside, or with a minimum not
  below its maximum) raises: it is what a table drawn on another grid or for another image produces. The error
  gives the box, the ranges of the table's four numbers and the orders in which every row is a box on the image.
- `boxes: instance` fills each box with its 1-based row number in its table (ids restart in every plane; blank
  lines are not counted). `boxes: semantic` fills it with its class index + 1.
- Boxes are painted largest first, by the area left after clipping, so where two overlap the smaller one is on
  top; of two equal ones the later row. An overlapped pixel carries one value, and a box that others cover
  completely is not in the plane. A row that repeats an earlier row keeps its own number and covers the earlier
  one.
- An empty table is an all-background plane. A row that is not five fields, a class index that is not a whole
  number, or a value that is not finite raises with the file and line.
- An image with an Exif orientation of 2..8 whose table has boxes raises: its stored pixels are turned against
  the picture a viewer shows, and this snippet does not decide which of the two the boxes are drawn on.
- **The labels are boxes, not masks.** A plane says where a box was drawn, not where an object's outline is.

## Choosing params

No param needs a look into the files with another tool: each is given by the record or by this snippet's errors.

- **`boxes`** (label arrays, required there): `instance` or `semantic`, from what the labels are to say. One
  raw can have a label array of each.
- **`order`** (label arrays, required there): the names `y_min`, `x_min`, `y_max`, `x_max` in the order the four
  numbers stand in a row after the class index. Leave it out and open raises with the ranges of the first
  table's four numbers and the orders (of the 24) in which every one of its rows is a box on its image. One
  order left: that is it. Several left (square images, or boxes far from the edges): the tables cannot decide,
  and the order is what the deposit documents (a README, the training code, a folder or column name) or what
  puts the boxes on the objects of the image; the binding's reason says which evidence it is. No order left:
  the table was drawn on another grid or belongs to another image, and no `order` reads it.
- **`classes`**: the class names in class index order, the first is index 0, from the record. Required for
  `semantic` (the value is the 1-based position in this list); in `instance` mode it may be left out, and then
  any class index is taken. With it, a row whose index is past the list raises at `read` with the indices its
  table uses. The tables hold indices only: open's errors give the indices and row counts of the first table.
- **`count`**: the number of images the urls name, from a complete listing. Open raises on another number,
  giving the number it found.

## Cost

- `open_array` reads the listings (a zip's directory), the first image whole (for its header: a deflated zip
  member cannot be read in part) and, for a label array, the first table. It reads no other file: the shapes of
  the other images and the other tables are checked at `read`, plane by plane.
- `read` of an image plane fetches and decodes that file whole, whatever the region; the last plane built is
  kept. A label plane fetches its image (for the header, nothing is decoded) and its table, and paints the
  whole plane.
- Every file is taken with `io.fetch`, one request of the file's own length per file, cached. A zip member
  read by range would cost the 1 MiB blocks it lies in, which is more than a small image or a table.

## Known limits

- **A table that fits its image's grid but belongs to another image is not noticed** (the example has one,
  below). Only numbers that are no box on the image raise.
- Clipping has no bound: a table drawn slightly off its image is clipped like an object the frame cuts.
- `order` is checked against the first table at open and against each other table only where a row is no box
  on its image; a wrong order that fits is painted.
- Shapes are not listed: an array learns of an image of another shape only when `read` meets it.
- 8-bit baseline or progressive JPEG with one or three components only: no 12-bit, no CMYK, no PNG named
  `.jpg`. More than 65,535 boxes in one table raise.
- Tables with a header, commas, class names instead of indices, or a score column are not read.
- Colour JPEGs, the HTTP-directory form of the glob, plain urls and an Exif orientation were exercised on
  hand-made files only; the example is grey JPEGs in one zip.

## Example

`examples/figshare-8266484-fecral-stem-defect-boxes.yaml`: figshare 8266484, `DataSetFinal.zip` (42.9 MB):
165 STEM images of irradiated FeCrAl alloys in `DataSetFinal/images/` and 165 tables in
`DataSetFinal/bounding_boxes/`, all deflated members, the JPEGs grey `uint8` (one has an Exif block, without an
orientation). Stems hold spaces, commas and brackets (`BF X500K, 05 (3)`,
`200kV_500kx_p2nm_8cmCL_grain1_0070 - Copy`). What was found by reading every file:

| | images | shape | labels |
|---|---|---|---|
| raw 0 | 155 | 1024x1024 | 155 tables, 11,532 rows |
| raw 1: `g1_*`, `g2_*` | 8 | 2048x2048 | 8 tables, 1,005 rows, in pixels of the 2048 grid |
| raw 2: `grid1_roi1_500kx_0p5nm_haadf1_0003`, `_0027` | 2 | 1024x1024 | none bound: their tables are not theirs |

- **Two shapes.** The record samples two images and gives 1024x1024; eight images are 2048x2048. The names tell
  them apart (`g[12]_*`), so they are an array of their own.
- **Two tables that are not their image's.** `..._0027.txt` has numbers up to 2052 for a 1024x1024 image: 98 of
  its 126 boxes lie wholly outside, the snippet raises on it in every order, and the boxes halved do not lie on
  the defects either. `..._0003.txt` lies inside its image, so the snippet reads it, but its boxes lie beside the
  defects of `_0003.jpg` and on those of `_0005.jpg` (which has a table of its own), and one row is the whole
  image (`1 0.0 0.0 1024.0 1024.0`). Both images are bound without labels and left out of raw 0 by the globs
  `000[!3]` and `002[!7]`.
- **`order: [y_min, x_min, y_max, x_max]`.** The deposit does not say, and the numbers fit `x y x y` as well (all
  images are square). Measured on all 163 bound pairs: for each box, |mean inside - mean of an 8 px ring around
  it| / the image's standard deviation, averaged per table, is higher with y first in all 163 tables, by a
  factor of at least 2.7 (mean 1.07 against 0.23). Overlays of three images show the boxes around the loops and
  dots with y first and on empty background with x first. The same measure found the two tables above (0.23
  and 0.37 with y first; `_0003.txt` gives 1.13 on `_0005.jpg`). The training code's folder name
  `Data3TypesYminXminYmaxXmax10` (record) says the same.
- **Bound as `instance` only**, `manual_gt-defect-instance`. The tables use the class indices 0 (4,082 rows),
  1 (5,665) and 2 (2,790) in the 163 bound tables; the record does not confirm which of the paper's three defect
  types each is, so no semantic label is bound and `classes` is not set.
- **Boxes past the edge.** 232 of the 12,537 bound boxes, in 72 tables, reach past their image, by 5.92 px at
  most; none lies wholly outside.
- **Repeated rows.** 256 rows in 23 tables repeat an earlier row exactly; six tables
  (`0501_300kx_1nm_clhaadf3_0020` .. `_0028`, `200kV_500kx_p2nm_8cmCL_grain1_0074 - Copy`) list every box
  twice. The later copy covers the earlier, so a plane shows one id per distinct box and the hidden copies' ids
  are absent; no other box is hidden. Three blank lines in two tables are passed over.
- **Repeated images.** Four pairs of files hold the same pixels under two names with different tables
  (`K713_300kx_store4_grid1_0017` / `_0019`, `BF X500K, 04` / `dalong1`, `BF X500K, 08 (2)` / `dalong2`,
  `BF X500K, 05 (2)` / `dalong3`): two annotations of one picture, each fitting it. Both are bound as the
  deposit has them.
- **Tested on every plane.** All 165 image planes and the `instance` and `semantic` plane of each of the 163
  tables were read through the snippet (the harness loader, the real `io`, the example binding's urls) and
  compared with a separate reading of the zip downloaded on its own (`imagecodecs`, and a rasteriser written
  apart that tests pixels against the corners instead of rounding them): all equal, and 256x256 region reads
  equal the same cut of the whole plane. The errors and the variants in *Known limits* were run on hand-made
  files.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
