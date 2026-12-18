# csv-fraction-boxes-png-planes-i1083

Reads the boxes of **one CSV table, stated as fractions of their image's width and height**, as a label stack:
`zyx`, `uint32`, each row's box filled on the z plane of the PNG file that the row's `image` cell names. The
images are kept as one PNG per file, and the label's planes are those files in the order in which the raw
array's snippet takes them.

It was written for the blood cell detection dataset `draaslan/blood-cell-detection` on Hugging Face: 100
brightfield images of peripheral blood smears, `images/image-<N>.png`, 256 x 256 RGBA, and one table of all
their boxes, `annotations.csv` (2,339 rows):

```
image_id,image,xmin,ymin,xmax,ymax,label
100,image-100.png,0.0,0.0,0.09839921236872813,0.1594406359393232,rbc
100,image-100.png,0.05863477246207702,0.0,0.26694227683780625,0.09190398920653442,rbc
```

A row is one box around a blood cell: `image` is the bare file name of its PNG, `xmin`, `ymin`, `xmax`, `ymax`
are the box's edges as fractions of that image's width and height, and `label` is `rbc` (2,236 rows) or `wbc`
(103 rows). An image has 11 to 33 rows; the table starts with `image-100.png` and goes on with `image-101.png`,
`image-102.png`, `image-10.png`, `image-1.png`: its images are in no order a reader could use.

Why the snippets that draw table boxes on image planes did not fit (their errors are in issue 1083):

- `png-csv-boxes-table` wants one row per image with a list of pixel boxes in a cell, and refuses an image named
  in two rows.
- `csv-filename-boxes-plane-files-i891` and `csv-split-boxes-png-planes-i907` find their columns under the
  headers `filename` and `id`, and read the four numbers as pixels.
- `jpeg-corner-boxes-txt-zip-glob-i502` reads JPEGs and per-image text files of `class a b c d` rows.

## What it reads

- **URLs.** First the table: a plain url or a zip member, one file, not a glob (a deflated member is staged
  whole). Then the image files, written **exactly as the raw array's `urls`**: plain urls, a zip member glob
  `<zip url>::<pattern>` or a directory glob `<dir url>/::<pattern>`. This snippet takes globs (`fnmatch`
  syntax, expanded with `io.expand`). A Hugging Face `resolve/` folder has no directory index, so the example
  names its 100 files as plain urls.
- **Planes.** The image files the urls stand for, the urls in binding order and each glob's files sorted by
  name: the order of `image-tiles-glob-i403` (without `exclude`) and of the other one-file-per-plane readers.
  Nothing is left out or reordered, so with the raw's urls plane `z` of the label is plane `z` of the raw. A
  file named twice raises.
- **Table.** UTF-8, comma-separated, with a header (a BOM and CRLF line ends are read; blank lines are
  skipped; every row has the header's number of cells). The columns are found by their headers, in any order,
  other columns (`image_id`) ignored:
  - `image`: the image file the row is on, by its name without folders;
  - `xmin`, `ymin`, `xmax`, `ymax`: the box's edges as fractions, x across (columns) from 0 at the image's left
    edge to 1 at its right edge, y down (rows) from 0 at the top to 1 at the bottom;
  - `label`: the box's class, read for `boxes: semantic` only (a table without it is read with
    `boxes: instance`).
- **Every row is drawn.** A row finds its plane by its file name, whatever the order of the rows. A row whose
  file is not among the image urls raises, with the rows and the files that are not there: no row is dropped,
  so a table is bound with all the images it names.
- **An image without rows** is a plane of background. The example has none.
- **Boxes.** A fraction times the image's width or height is an edge in pixels, not a pixel index: pixel `i`
  spans `i` to `i + 1`, and a box holds every pixel that its inside reaches into, columns `floor(xmin * width)`
  to `ceil(xmax * width) - 1` and rows `floor(ymin * height)` to `ceil(ymax * height) - 1`. On 256 pixels
  `0.0 .. 0.0984` is columns 0 to 25 (25.19 reaches into pixel 25) and `xmax 1.0` ends at the last column,
  255. An edge within a millionth of a pixel of a pixel boundary lies on it, so that `0.7` of 20 pixels is 14
  and not 14.000000000000002. A box thinner than a pixel keeps the pixel it lies in. A cell that is no number,
  or lies outside 0 to 1, raises with its row, and so does a row with `xmin >= xmax` or `ymin >= ymax`.
- **Grid.** The table states no image size, and a row's fractions are of its own image. The planes' height and
  width are read from the IHDR chunk of the **first image file** at open; when a plane is read, the header of
  **its** image is read (once) and must state the same size, otherwise the read raises and names both files.
  A file that is no PNG raises with its first bytes. Nothing is decoded.
- **`boxes: instance`** fills a box with its 1-based number among the rows of its image, in table order; the
  numbers start again in every plane. **`boxes: semantic`** fills it with the 1-based position of its `label`
  in `classes`. 0 is background.
- **Overlap.** Where boxes of one plane overlap, the smaller one is on top (of two that cover the same number
  of pixels, the later row).
- **A box stated twice under two classes.** `annotations.csv` states three boxes in two rows each, the same
  image and the same four edges, first as `rbc` and then as `wbc` (rows 22 and 23 on `image-100.png`, 144 and
  145 on `image-104.png`, 374 and 375 on `image-114.png`; a row's number is its line in the file). A pixel has
  one class, and the table does not say which: a semantic array then needs **`same_box`**, `first` or `last`,
  the row that gives such a box its class; the other rows of the box are left out. Without it open raises and
  lists these boxes. An instance array draws every row: the two rows have two numbers, the later one is on top
  and the earlier one has no pixel.
- **Array.** `zyx` also for one file, `uint32`, access `plane`: a plane costs the header of its image and
  nothing per region. `voxel_size_nm` is `None`: a table of fractions states no pixel size.

## Choosing params

- **`boxes`** is needed by every array: `instance` for one id per box, `semantic` for class ids. Without it (or
  with another value) the error names the two and lists the values of the table's `label` column with their
  box counts (`'rbc' (2236 boxes), 'wbc' (103 boxes)`).
- **`classes`** (with `boxes: semantic`, required then): every value of `label`, in class id order, taken from
  the record's classes. Missing, or lacking a value the table uses, the error lists the table's values with
  their box counts; a listed value without boxes is allowed.
- **`same_box`** (with `boxes: semantic`, and only for a table that states a box under two classes): bind
  without it first. The error lists each such box with its image, its edges and its rows with their labels;
  look at those boxes on their images and say `first` or `last`. Given for a table without such a box, it
  raises.

The urls are the table and then the raw array's image urls, copied unchanged. Nothing has to be known about
the files beforehand, and `harness describe`'s format parsers are not needed. What does not fit is said by
the error that `harness smoke` shows:

- a table without the columns lists the table's columns, each with its first row's cell;
- rows whose file is not among the image urls are listed (the first eight), with the first and last file the
  urls stand for and the files the table names beyond them;
- a first image file that is not a PNG is named with its first bytes.

## What open and read cost

- **Open:** the table (211 kB in the example) and the start of the first image file, which the harness reads
  as that file's first 1 MiB block (the whole file here, 134 kB) and which the raw's snippet reads too.
- **Read:** for each plane asked for, once, the start of its image file: the same block that the raw's snippet
  reads for that plane, so in a job that reads both nothing is fetched twice. The boxes are painted from
  memory, only those that the region touches.

## Known limits

- The labels are filled rectangles around cells, not outlines, and blood cells lie close: in the example 77.5%
  of all pixels lie in a box, and a large `wbc` box is partly covered by the smaller `rbc` boxes that overlap
  it.
- An instance id is a box's number on its plane and nothing more: value 3 on two planes is two cells.
- A plane without rows is background whether or not anybody looked at the image.
- The header names are fixed (`image`, `xmin`, `ymin`, `xmax`, `ymax`, `label`); a table that names them
  otherwise needs another snippet. So does a table of pixel edges, or one whose boxes leave their image
  (a value outside 0 to 1 raises).
- `same_box` takes the first or the last row for every such box of a table; a table in which the right row
  differs from box to box cannot be read as semantic.
- The plane order is the raw's only while the image urls are the raw's and the raw's snippet orders its files
  as described above. A raw bound with a snippet's own choice of files (`exclude`, a suffix, a key) is not
  followed. The harness compares shapes, not names; the `image` cell of each row ties it to a file, so a row
  cannot land on a plane of another file.
- A row's file is found by its name without folders, so two image files of one name (in two folders) raise.
  A url's file name is compared as the url spells it (no percent-decoding; a query after `?` is dropped).
- That the edges are taken outward (every pixel a box reaches into) is this snippet's choice: the edges are
  fractional (25.19 pixels), and the other reading, rounding to the nearest boundary, moves an edge by at most
  one pixel.
- The dataset's `labels/image-<N>.txt` (KITTI-style rows in pixels) hold the same boxes and are not read.

## Example

`examples/hf-draaslan-wbc-rbc-peripheral-blood-boxes.yaml`: the 100 PNGs as one raw (`image-tiles-glob-i403`,
`zcyx` `(100, 4, 256, 256)`), and the table twice as labels on the same urls: `boxes: instance` and
`boxes: semantic` with `classes: [rbc, wbc]` and `same_box: first`, both `(100, 256, 256)`.

The draft binding in the issue named `images/image-1.png` to `image-100.png`. The folder holds 100 files
`image-<N>.png` with N from 1 to 120 and 20 numbers absent (3, 5, 6, 9, 13, 15, 16, 26, 27, 29, 40, 41, 42,
47, 56, 57, 58, 63, 67, 98): the Hugging Face tree listing of `images/` and the table's `image` column name
the same 100 files. This snippet's check that every row lies on an image file of the urls refused the draft's
urls (484 rows on `image-101.png` to `image-120.png`); the example names the 100 files that exist, in the
order of N.

What was checked, through the harness's `io` and loader unless said otherwise:

- `harness smoke`: ok, raw `[100, 4, 256, 256]`, labels `[100, 256, 256]` twice, 344,698 bytes fetched; the
  warnings are that the record gives a table's dtype as float64 (`label 0: dtype uint32 is not the record's
  ['float64']`, and the same for label 1).
- `harness describe --binding --planes 100`: every plane of both labels read, so the header of each of the
  100 image files was read and states 256 x 256; 12,840,437 bytes (the 100 PNGs and the table). The instance
  label has 2,336 ids over the 100 planes (the 2,339 rows less the three without a pixel), up to 33 on a
  plane, each of one or two 4-connected components (two on 16 planes, where a smaller box cuts a larger one);
  the semantic label has both ids on 97 planes and id 1 alone on 3.
- That the absent numbers are absent: a HEAD of `image-3.png`, `image-5.png`, `image-98.png` and
  `image-121.png` answers 404, of `image-100.png` and `image-120.png` 302.
- The table, with a stand-in `io` on the real `annotations.csv`: for `instance`, `semantic` with
  `same_box: first` and with `last`, the whole label equals an independent rasterisation (pixel by pixel, the
  smallest box on top), and 80 random regions each (single indices, negative indices, steps, reversed runs,
  missing axes) equal the same part of it. All 100 planes hold boxes; instance values run from 1 to 33; three
  numbers have no pixel, the first rows of the three boxes stated twice. Semantic with `first`: 4,304,974
  pixels of class 1 and 774,795 of class 2; `last` turns 5,107 of them to class 2.
- Pixels: the boxes drawn on `image-1.png`, `image-100.png`, `image-104.png` and `image-114.png` frame the
  cells, x across and y down, and the `wbc` boxes lie on the white cells (large, with a dark nucleus). The
  three boxes stated twice are each around a red cell at the image's edge, so `first` (`rbc`) is their class.
  `labels/image-1.txt` and `labels/image-100.txt` state the same boxes in pixels: the table's fractions times
  256, to three decimals (`image-1.txt` has one row more, its `wbc` box again as `rbc`).
- Variants and refusals with a stand-in `io`: another column order with a BOM, CRLF, blank lines, an extra
  column and a Windows path in `image`; the planes in reversed url order; an image without rows; a class
  without boxes; a table without `label` read as instance; a grid of 30 x 20 with edges that are whole only
  in decimal; a zip with a deflated table member and an image glob; and every error named above, among them
  an image of another size and a url that names no file, both at `read`.
- `harness crop --n 4`, `preview`: four whole-image crops (planes 5, 89, 17 and 28), two of them placed on
  annotation, with 20 to 26 instance ids each; three hold both classes. `harness verify` found the PNGs and
  boxes in order; its one complaint, `crop.json has no licence`, comes from the record excerpt of the issue,
  which carries no licence field.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
