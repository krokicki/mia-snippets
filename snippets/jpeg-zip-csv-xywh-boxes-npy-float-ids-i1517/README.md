# jpeg-zip-csv-xywh-boxes-npy-float-ids-i1517

Reads the two label arrays of `zenodo-10443995-wse2-stm-defects` that no catalog snippet read, and the images
the first of them lies on. The number of urls says which kind of array is opened:

- **two urls, a zip of JPEG images and then a CSV table of boxes**: the images, one per z plane, or the table's
  boxes filled on the same planes (`boxes`);
- **one url, a NumPy `.npy` file of label ids**: a mask stored as floats, presented as unsigned integers.

They share a snippet because one issue asked for both and a pull request adds one snippet; nothing else
connects them, and each is described by itself below.

## The images and the boxes (two urls)

**This reader adds pixels the files do not hold.** The images differ in height and width and an array has one
shape, so every plane is a canvas of `params.canvas` (height, width). An image's pixels sit unchanged in the
centre of its plane, at row `(height - h) // 2` and column `(width - w) // 2`, the rest of the plane is 0, and
the image's boxes are moved by the same offset. Nothing is cropped or resampled. The 0 around an image is not
data, and a label is 0 there because there is nothing to label.

- **URLs.** The zip first, then the table, both plain urls (no `::`). The zip is read by range where the server
  allows it, otherwise staged whole with `io.fetch`; the table is read whole at open.
- **The table.** UTF-8 (a BOM is dropped), comma-separated, parsed with Python's `csv`. Its header names the
  columns `label`, `x`, `y`, `width`, `height`, `filename`, `resX`, `resY`, each once, in any order; other
  columns are ignored and cells are stripped of spaces. Another header raises and shows the one found. One row
  is one box:
  - `filename` is the file name (no folder) of a member the glob matches. A row that names no such member
    raises at open, with examples of both. Two matched members of one file name raise.
  - `x`, `y` is the **top left corner** of the box, `width` and `height` its extent, whole numbers of pixels of
    the decoded JPEG, from 0 at the top left: the box covers columns `x` to `x + width - 1` and rows `y` to
    `y + height - 1`. See *How the geometry was established*.
  - `resX`, `resY` are the JPEG's own width and height. Open compares them with the frame header of every
    image of the array that the table names and raises on a difference, naming the line and the file: a table
    counted on another grid than the JPEG's pixels is not rescaled.
  - A box that is empty, starts at a negative `x` or `y`, or reaches past `resX` or `resY` raises at open,
    naming the line. The tested table has no such row, so one that does may count differently (a centre, a
    1-based pixel), and it is not clipped unseen.
- **`glob`** picks the images inside the zip: an `fnmatch` pattern over member names (`*` also crosses `/`).
  Without it, or when it matches nothing, the error lists the zip's folders with the number of files and a
  first file name of each. It is a param and not a `::<glob>` part of the url so that the url is the zip, one
  download.
- **`planes`** says which of the glob's matches are the z planes, always sorted by member name (as strings):
  - `named`: the images the table has at least one row for. An image array and its box arrays with `named`
    have the same planes, so a box array pairs with its image array plane for plane.
  - `unnamed`: the images the table has no row for. Images only; `boxes` raises with it.
  - `all`: every match. These are the planes of `jpeg-zip-grey-canvas-glob-krokicki-91` for the same glob and
    canvas (without its `skip_*` params), so a box array with `all` pairs with that reader's array. The plane of
    an image without a row is then all 0.

  **A table says which images have boxes, not which were looked at.** In the tested dataset 129 of 236 images
  have no row, and they show defects of the kind the table boxes in the others; a zero plane for them reads as
  "no defect" where there are defects. That is why `planes` has no default: without it the error states how many
  images the glob matches, how many the table names and in how many rows, and the binding's reason says which
  was chosen and what becomes of the rest.
- **`canvas: [height, width]`**, the shape of every plane. Bind without it once: open reads the frame header
  of every image `planes` chooses and fails with the range of their heights and widths, the tallest and the
  widest file, and `canvas: [H, W]`, the smallest canvas that holds them all. An image larger than the canvas
  makes open fail with the same statement.
- **`boxes`**. Absent: the array is the images. `instance` fills each box with its 1-based number among the rows
  of its image, in table order (the rows of one image need not be adjacent; ids restart in every plane).
  `semantic` fills it with the 1-based position of its `label` value in `classes`. Background is 0. Boxes are
  painted largest first, so where two overlap the smaller one is on top (of two of one area, the later row); a
  box that lies whole under smaller ones does not show. In the tested table every box shows.
- **`classes`** (with `boxes: semantic`): every value of the `label` column in class id order, from the record.
  Missing, or lacking a value the table uses, the error lists the table's values with their row counts, so no
  box is dropped unseen; a listed value without rows is allowed.
- **Files.** 8 bit JPEGs, baseline or progressive, with one component (grey) or three. **No colour is read**: a
  three-component file is presented as the one plane its R, G and B samples are identical copies of (a grey
  image saved as colour, as all 236 tested files are), and a file with a pixel whose samples differ raises when
  it is read, with the number of such pixels. Height, width and components come from each file's frame header
  (SOF), read at open by a walk over the segments before it; the decoded image is checked against them.
- **Axes** `zyx` for images and boxes; `z` is a stack of independent images in member name order, not depth.
  **dtype** `uint8` for images, `uint16` for boxes. **Voxel size** `None`: neither the table nor a JPEG gives
  one (a JFIF density is a print size).
- **Access** `plane`. Open reads the zip's directory, the table and the first 4 KiB of every chosen member
  (members that lie within 1 MiB of each other in one request, so a small zip is read once). An image is
  inflated and decoded whole when a region that meets it is read, and the last one is kept; a region that lies
  on the fill decodes nothing. A box plane is painted from the table and the headers: it decodes nothing and
  reads nothing more.

### How the geometry was established

On the tested files, not from the column names:

- **Corner, not centre.** `x + width` never passes `resX` and equals it in 64 of the 2733 rows, `y + height`
  equals `resY` in 48, `x` is 0 in 39 rows and `y` in 61. Read as centres, 107 boxes would start left of their
  image and none would touch its right edge. On the pixels of the 107 named images, the mean grey inside a box
  differs from the 4 pixel ring around it by 14.7 grey levels on average with `x`, `y` as the corner and by 5.0
  as the centre, and boxes drawn as corners enclose the dark and bright spots of the image looked at
  (`WSe2-SL445_211118_-1.4V_100x100_Z_030.jpg`). `annotations.json` beside the table is a VGG Image Annotator
  project whose `rect` regions have `x`, `y` as the top left corner.
- **`resX`, `resY` are the JPEG's size** in every row: 256, 512, 514, 1024, 1026, 2048 and 2050, square. The
  snippet repeats this check at every open.
- **Images without a row.** 129 of the 236. `annotations.json` lists all 236 files, 100 of them with no region,
  so it does not say either which were annotated and found empty.

## The `.npy` label ids (one url)

One `.npy` file as `np.save` writes it (format 1.0, 2.0 or 3.0, C or Fortran order, any byte order), from a plain
url or a zip member. The header is parsed with `numpy.lib.format` and the values are taken from the file's bytes
by range; nothing is unpickled and an object array is refused.

- **A float file is presented as `uint32`.** A label is of an integer type (SPEC §2), and a mask saved from a
  float array (here float64 holding 0, 1 and 2) is ids all the same. Every value a read returns is checked: a
  whole number from 0 to 2**32 - 1 is converted, and anything else (a fraction, a negative value, NaN, an
  infinity, a larger number) raises, saying how many of the values read are not ids and showing up to five.
  **Only what is read is checked**: open reads the header, and a fraction in a part of the file that no read
  touches is never seen. An array of measurements is a raw, and `npy-volume-i633` reads it as stored.
- **An integer or bool file is returned as stored**, in the native byte order, as `npy-volume-i633` does.
- **`axes`**: the file's axes in the order stored, letters of `czyx`, each once, with y and x. Without it a 2-D
  file is `yx` and a 3-D file `zyx`; a 4-D file raises with its shape and the strings that fit. An `.npy` file
  names no axis: the order comes from the record.
- **Access** `chunk` for a plain url or a stored zip member: a read takes the bytes its region covers (the rows
  of the planes asked for; stretches closer than 1 MiB as one). A deflated member, or a server without Range,
  is staged whole and is `file`. **Voxel size** `None`.

`npy-volume-i633` is not superseded: it reads raws, which this reader refuses to turn into ids, and it stays
the reader of the tested dataset's float32 image file.

## Known limits

- The canvas costs fill: in the tested binding the named images are 15% of their array's pixels.
- One table, one zip, one folder of file names; a table whose rows name a path, or several zips, is not read.
- Boxes are filled rectangles, not outlines of the defects.
- A float `.npy` with ids above 2**32 - 1 is refused, not renumbered.
- The frame header is found by a marker walk. A JPEG with bytes between its header segments (some Intel IPP
  files) stops it with an error naming the file; `jpeg-zip-csv-box-rows-krokicki-29` decodes such files instead.

## Tested on

`zenodo-10443995-wse2-stm-defects` (`examples/`): `STM_images.zip` (236 deflated JPEGs, 20 MB) with
`annotations.csv` (2733 rows on 107 images) as images `(107, 2050, 2050)`, their instance and class boxes, and
the 129 images without rows `(129, 1026, 1026)`; `WSe2-Defect-Training-Labels_2023-05-01.npy` (float64,
1.2 GB) as `(2280, 256, 256)` uint32 on the float32 images that `npy-volume-i633` reads.
