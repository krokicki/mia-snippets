# jpeg-png-yolo-zip-canvas-krokicki-379

Reads a set of colour pictures that **differ in height and width** and are **JPEG or PNG**, and the **YOLO box
tables** of the same file name stems, all members of one zip (`images/<split>/<stem>.jpg|png`,
`labels/<split>/<stem>.txt`): one stem per z plane. It is `jpeg-yolo-boxes-2` (YOLO boxes on the grid of the
picture with the table's stem, `overhang`) for a set whose pictures have many sizes that the file names do not
show, read the way `jpeg-png-zip-canvas-glob-krokicki-65` reads such pictures: on a canvas.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A picture's pixels sit unchanged in the centre of its plane, its boxes are
filled on the picture's own grid at the same offset, and the rest of the plane is 0. See *What the fill means*.

- **URL.** One: the zip, a plain URL without `::`. The members are chosen by the patterns `images` and `tables`,
  not by `::<glob>` urls, so the url is one download for `harness fetch` and `stage`, where a member glob is one
  request per file, and so a label array can find each table's picture without the binding listing files.
- **Pictures** (no `boxes`): `zcyx`, `uint8`, c = red, green, blue. A file is a JPEG or a PNG by its first bytes,
  whatever its name. JPEG: 8-bit, three components or one. PNG: 8-bit RGB, RGBA, grey or grey+alpha; an alpha
  sample is dropped only when it is 255 everywhere, otherwise the file raises; palette and 16-bit PNGs raise. A
  grey picture is given as R = G = B. Pixels are as stored: an Exif orientation is not applied.
- **Box tables** (`boxes` set): `zyx`, `uint16`. A table is a text file with one row per box, `class x_center
  y_center width height`, the four numbers as fractions of its picture's width and height. The picture is the one
  with the table's file name stem; its height and width are read from its header (the picture is fetched, not
  decoded), so a plane of boxes always lies on its own picture's grid, whatever size that picture has. A box
  covers every pixel it touches. `instance` fills it with its 1-based row number in its table, `semantic` with
  its class id + 1; 0 is background, and where boxes overlap the smaller one is on top. An empty table is an
  all-background plane. A row that is not five fields (a polygon) raises.
- **z** is one stem per plane, the pictures sorted by member name as strings. The planes are independent
  photographs, not depth. A raw and its label array take the same `images`, `twins` and `canvas`, which gives
  them the same planes.
- **Voxel size:** `None`. **Access:** `plane`: a picture is decoded whole whatever the region; the last plane
  made is kept, so the three c planes of one picture cost one decode. Each file is one zip member, fetched whole
  with `io.fetch` (one request, inflated and CRC-checked by `io`, cached).

## Params, and how each is chosen

Nothing here needs `harness describe`: bind the zip with no params, run `harness smoke`, and each error says what
the zip offers for the next param.

1. **`images`**: fnmatch pattern over the member names that picks the pictures (`*` also crosses `/`), e.g.
   `images/*/*`. Without it, or when it matches nothing, open raises and lists the zip's folders with the number
   of files of each extension: `images/train/ (1141 .jpg, 178 .png); labels/train/ (1149 .txt); ...`. Anchor it
   at the folder. Folder entries and macOS `._name` sidecars are never matched.
2. **`twins`**: only when a stem has several pictures in one folder (`a.jpg` and `a.png`) for its one table.
   Open then raises with their number and extensions (`212 of the 1438 stems have several pictures in one folder
   (212 with .jpg and .png), e.g. [...]`). `skip` leaves those stems out, pictures and tables; an extension
   (`jpg`, `png`) reads each of them from its picture of that extension. **The snippet cannot tell which picture
   a table was drawn on.** An extension is right only when that is known, or when the pictures of a stem show the
   same field; look at a few stems with their boxes drawn on both pictures before choosing one. In the example
   the two pictures of a stem are different photographs and the table fits the JPEG of some stems and the PNG of
   others, so the binding skips them. A stem whose pictures lie in different folders raises: narrow `images`.
3. **`canvas: [height, width]`**: the largest height and the largest width among the array's pictures. Without
   it open reads the header of every picture and raises with what it found: `the 1226 pictures have 10 different
   sizes (height x width: 1105 of 1224x1632, 91 of 640x640, ...), so the canvas that holds them all is [1224,
   1632]`. Each header costs its whole zip member (275 MB and 3 minutes for the example's 1,226 pictures); with
   `canvas` given, open reads the zip's directory only. A picture of `h x w` occupies rows `(height - h) // 2` to
   `+ h` and columns `(width - w) // 2` to `+ w`. A picture larger than the canvas raises at read, naming the
   file; nothing is cropped.
4. **`boxes`** (`instance` or `semantic`) makes the array a label array; it then needs `tables` and `classes`.
5. **`tables`**: fnmatch pattern that picks the box tables, e.g. `labels/*/*.txt`; without it open lists the
   folders as for `images`. Every plane must have exactly one table of its stem, and every table a plane or a
   stem that `twins: skip` left out; otherwise open raises with examples, so a missing file is not passed over.
6. **`classes`**: the class names in class id order, the first is id 0. A table that uses an id past the list
   raises with the ids it has and the number of boxes of each (`... it names ids 0..0, in id order, and the table
   has id 1: 1 boxes`): at open for the first table, at read for the others. Only reading every plane shows
   every id, and the names themselves come from the dataset's description.
7. **`overhang`**: how many pixels a box may reach past its picture, where it is cut. Default 0: such a box
   raises at read, naming the table, the box and the distance (`box 2 (class 0) reaches outside its 1632x1224
   picture ...: pixels x -1..202, y 442..631; that is 1 px past the edge and params.overhang allows 0`). Fractions
   rounded to six places put a box at the border a pixel out; a box far out says the table is not that picture's.

## What the fill means

- The 0 around a picture is not data, and a picture may hold real 0 pixels, so the fill cannot be told from data
  by its value; a picture's extent follows from its height and width only. In a label plane the fill is
  background like any other 0.
- The harness draws crops anywhere on the canvas: a crop of a small picture can show it with black around it,
  and its intensity stretch includes the fill. A crop that holds no picture pixel is constant and the content
  filter drops it.
- Keep the canvas tight. In the example 1,105 of 1,226 pictures fill the canvas; the 109 small JPEGs (640x640,
  480x640) and the 12 PNGs (about 1079x1440) have a frame, 7% of the array in all.

## Known limits

- With `canvas` given nothing but the zip's directory (and a label array's first table) is checked at open: a
  picture larger than the canvas, a file that is neither JPEG nor PNG, a class id not named, a box past
  `overhang` raise when `read` reaches them.
- A picture without a table, or a table without a picture, raises at open of the label array; the raw alone does
  not look at the tables. There is no reading of "no table means no boxes".
- Boxes of a picture with an Exif orientation of 2..8 raise (the fractions could be of the displayed or of the
  stored picture); the example has no such picture, so the choice `jpeg-yolo-boxes-2` offers was left out.
- Row numbers and class ids must fit `uint16`. Polygon rows are not read.
- One zip per array, a plain URL; a zip nested in another is not read.
- Each picture is decoded whole, each plane is a full canvas in memory, and a z range stacks that many planes.
- A label plane costs its picture's bytes as well as its table's (the height and width are in the picture).
- Grey and RGBA files, Exif orientations and files that are neither JPEG nor PNG were not met in the example
  (1,426 baseline three-component JPEGs and 224 8-bit RGB PNGs, none with Exif); that code follows the merged
  snippets named above.

## Example

`examples/mendeley-34gymtj5yc-tb-sputum-zn-bounding-boxes.yaml`: Ziehl-Neelsen sputum smears with boxes around
bacilli, one zip of 565,551,183 bytes: 1,426 JPEGs and 224 PNGs under `images/{train,val,test}/`, 1,438 tables
under `labels/`. 1,226 stems have one picture (1,214 JPEG, 12 PNG) and 212 have a JPEG and a PNG.

**The 212 twin stems are left out (`twins: skip`), and a person should look at this.** The JPEG and the PNG of
such a stem are different photographs: of 13 pairs compared after scaling both to one size, none shows one
field (r from -0.21 to 0.35, 7 of them within 0.1 of zero), and `train_0521` is 640x640 as JPEG and 1079x1435 as PNG. Drawn on both
pictures, the boxes of `test_0005`, `test_0032` and `val_0137` sit on rods in the JPEG and on nothing in the PNG,
and those of `train_0012` and `train_0136` the other way round. So neither extension is right for all 212, the
table of a twin stem belongs to one of two photographs, and the zip does not say which. The binding reads the
1,226 stems whose table has one picture. `twins: jpg` or `png` reads all 1,438, with wrong boxes on part of
the 212. `metadata.csv` of the deposit, which may say more, could not be read: `data.mendeley.com` answers 403.

What was tested, with this snippet through the harness's loader and `io`:

- From the S3 host: `harness smoke` on the example (shapes `[1226, 3, 1224, 1632]` and `[1226, 1224, 1632]`),
  the three choosing errors quoted above, the measuring open (1,226 headers, 274.9 MB, 2 min 59 s),
  `harness describe --binding --planes 60` (ok; 58 of the 60 label planes have boxes, up to 16) and
  `harness crop --n 4` (4 made, 2 placed on a box); `verify` passed every check but `crop.json has no
  licence`, which the issue's record block does not carry.
- From a copy of the zip in the harness cache, every plane against a separate reading (members decoded with
  `imagecodecs` straight from the zip, boxes rasterised by another rule: a pixel is in a box when the box
  overlaps its square): all 1,226 pictures and both box modes of all 1,226 tables (9,551 boxes) with `twins: skip`, and with
  `twins: jpg` and `twins: png` all 1,438 label planes, every picture smaller than the canvas and every 40th of
  the others. No difference. Among them are the files the issue names: `train_0001.jpg` (1224x1632),
  `train_0347.jpg` (640x640, rows 292..931, columns 496..1135 of its plane), `train_0442.jpg` (480x640),
  `test_0080.png` (1079x1443, PNG only) and the table `train_0584.txt`, whose box 2 is 1 px out.
- Regions (a c index, y/x slices, z ranges, an empty z range) and the errors: `overhang` 0, one class name where
  a table uses id 1, a canvas too small, a `twins` extension no stem has, `tables` or `images` narrowed to one
  split, table params on a raw.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
