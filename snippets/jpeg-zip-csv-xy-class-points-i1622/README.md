# jpeg-zip-csv-xy-class-points-i1622

Reads **headerless comma-separated point tables with a class, one per JPEG image of the same zip and named by
the image's stem**, as a class label on the planes of those images. Written for the cell annotations of
OCELOT 2023 (Zenodo 8417503), whose one zip holds, per split (`train`, `val`, `test`):

```
ocelot2023_v1.0.1/
  images/test/cell/538.jpg          the cell patch, 1024x1024 RGB        (the raw, read by jpeg-png-zip-rgb-glob)
  annotations/test/cell/538.csv     58,878,1      one cell per line 'x,y,class': three whole numbers with
                                    112,860,1     commas between them. No header line, no image size
                                    235,689,2
  images/test/tissue/538.jpg        another image of the same number: not the one the table annotates
```

The label is a points table, not a mask: it says where each cell is and of which class, not which pixels the
cell covers. The other readers of such tables each read another layout: `jpeg-zip-xy-class-points-i1570` and
`png-zip-xy-class-points-krokicki-85` take `x y class` separated by spaces, `jpeg-zip-numbered-csv-points-i1359`
a table with a header line, `csv-comma-points-png-stem-planes-i1592` two numbers a line beside PNG images, and
`jpeg-zip-glob-points-csv` one shared table with an image column.

## What it reads

- **URL.** One url: the zip that holds the images and the tables. Several urls, a member url (`::`) or a
  directory raise. The files inside it are chosen by `params.images` and `params.points`, globs over the
  zip's member names (`fnmatch` syntax, `*` also crosses `/`).
- **Planes.** The images `params.images` matches, sorted by member name as strings: the order in which
  `jpeg-png-zip-rgb-glob` stacks the same glob, so plane k of the label is plane k of a raw bound to that
  glob. Plane k holds the table whose **stem** (file name without folders and last extension) is the stem of
  image k: `annotations/test/cell/538.csv` goes with `images/test/cell/538.jpg`. The order of the tables in
  the zip or under their glob means nothing.
- **Pairing is one for one.** Every image must have a table and every table an image, and a stem must name
  one table and one image; otherwise `open_array` raises and names the files without a partner. A missing
  table is not read as an image without points.
- **An empty table is an image without points.** A table of 0 bytes, or of blank lines only, gives a plane
  of zeros; it does not raise and its image keeps its plane, as the raw keeps it.
- **Grid.** The height and width in the frame header of the first image (the JPEG segments before its scan;
  the first 64 KiB of the file, all of it where a long Exif or colour profile comes first). No pixel is
  decoded. The other images are not opened: the reader of the raw checks that they have one size, and the
  harness that label and raw have one shape. A first image whose Exif orientation says it is shown rotated
  or mirrored raises: the tables would not say which frame their x and y are in.
- **Table.** UTF-8 text (a byte order mark is skipped), LF or CRLF lines. Every line that is not blank is
  one point `x,y,class`: three whole numbers with commas between them (spaces or tabs around a comma are
  allowed) and nothing else on the line. x is the pixel column, counted from the image's left edge, y the
  pixel row, counted from its top. A header line, another separator, two or four columns, or a fractional
  number raise with the file, the line and its number. At most 4 MiB a file.
- **Array.** `zyx` `uint8`, `(images, height, width)`; z is the image, a stack of independent images and not
  depth. One image is still `zyx`, with one plane, as the raw's reader has it.
- **Values.** The pixel in row `y - origin` and column `x - origin` holds the point's class id as the file
  stores it (1 to 255); every other pixel is 0. 0 is "no point here", not a background class. Several
  points of one class in one pixel are one mark.
- **What raises instead of being changed**, when the plane of the table is read: a class id that
  `params.classes` does not list (0 included), a point outside its image, and two points of different
  classes in one pixel. Nothing is clipped, dropped or chosen. Each error names the file and the line, and
  says what the file holds: its number of points, the range of x and of y, its class ids with the number of
  points of each, and for a point outside which `origin` would fit the file.
- **Access** is `plane`. `open_array` reads the zip's directory and the first image's header (a deflated
  member is staged whole with `io.fetch`: the file the raw's reader decodes first as well). A table is read
  whole, once, when a region of its plane is first asked for, by `io.open`, or `io.fetch` for a deflated
  member; `read` then places only the points inside the region. A table that raises does not stop the
  other planes from being read.
- **Voxel size** is `None`: the tables state none, and a JPEG's JFIF density is a print size.

## Choosing the params

`images`, `points`, `classes` and `origin` are required, and each needs a reason in the binding. They are
declared optional in `snippet.yaml` only so that the snippet's own error can answer instead of the loader's:
with one missing or wrong, `open_array` raises naming each, lists the zip's folders with their file counts by
extension, and shows what the first table with points holds. On the example's zip, with only `points` given:

```
params.images must be the glob of the JPEG images the tables annotate, e.g. 'folder/images/*.jpg': it gives
the planes, their order and the grid (fnmatch over the zip's member names; '*' also crosses '/'); got None;
params.classes must list the class ids the tables may hold (...), e.g. [1, 2]; got None. (...); params.origin
must be 0 (...) or 1 (...); got None. (...). The zip has ocelot2023_v1.0.1/ (1 .json);
ocelot2023_v1.0.1/annotations/test/cell/ (126 .csv); ocelot2023_v1.0.1/annotations/test/tissue/ (126 .png);
(...) ocelot2023_v1.0.1/images/val/tissue/ (137 .jpg). Of the 126 tables params.points names,
ocelot2023_v1.0.1/annotations/test/cell/538.csv starts with the lines '58,878,1', '112,860,1', '235,689,2'.
The file has 81 points, x from 7 to 1008, y from 148 to 1018, and the class ids (id: points) 1: 18, 2: 63; the
other tables may hold more
```

No other tool is needed.

- **`images`**: the glob the raw is bound with (`params.glob` of `jpeg-png-zip-rgb-glob`), so that label and
  raw have the same planes in the same order. Where a zip holds several images of one stem (OCELOT's
  `cell/538.jpg` and `tissue/538.jpg`), name the folder of the images the points were marked on: the
  record's alignment notes or the dataset's description say which. A glob over both folders raises naming
  two files of one stem.
- **`points`**: the glob of the tables of those images, one folder's.
- **`classes`**: every class id the tables hold, from the dataset's description (OCELOT's `metadata.json`
  gives `label_info.cell`: 1 = BC, 2 = TC). The error above shows the ids of one table; a table with an id
  that is not listed raises when it is read and states its ids, so an id the description left out is found,
  not written unnamed. With `classes: [1]` on the example: `.../annotations/test/cell/538.csv: 63 of its 81
  points have a class id that is not in params.classes [1]; the first is line 3, '235,689,2'. The file has 81
  points, x from 7 to 1008, y from 148 to 1018, and the class ids (id: points) 1: 18, 2: 63. (...)`
- **`origin`**: `0` when x and y are pixel indices from 0, `1` when the first column and row are 1 (MATLAB).
  A 0 anywhere in the files means 0, an x equal to the width or a y equal to the height means 1; otherwise
  the program that wrote them decides. A point outside its image raises and says which origin fits its file.
- **`count`** (optional): the number of planes, as on the raw, from a complete listing. Open fails on
  another number and says how many members each glob matches.

## Known limits

- **Tables are checked when their plane is read, not at open.** `harness smoke` reads one plane, so a
  malformed line, an unlisted class or a point off the image in another file is met by `crop` or `stage`.
  Reading every table at open would be one request per file before anything is known to be needed. For the
  example every table was read (below).
- **A wrong `origin` is silent where the points still fit**: it moves every point by one pixel, and only a
  point on the image's first or last row or column tells. The binding's reasons carry the evidence.
- **x first, then y.** A table that gives the row first is not this format. On square images nothing in the
  files tells the two apart; the evidence for the example is in *Tested on*.
- **The raw's reader must stack the same images in name order.** A raw bound to another glob, to several
  urls or to a choice of files (`numbers`) has other planes; where the counts differ the harness refuses the
  pair, where they do not nothing does. Bind the raw to the glob `images` names.
- One zip at a plain url, JPEG images (only the first one's header is read) of one size. Tables beside PNG
  or TIFF images, at plain urls, with a header, with other separators or columns, or with fractional
  numbers are other snippets' (see the top). Whole numbers only: which pixel `12.5` is in depends on where
  the writer put the centre of a pixel, which these files do not say.
- A point is one pixel. The files state positions and no size, so the label says nothing of a cell's extent.
- `origin: 1`, CRLF lines, a byte order mark, blank lines, spaces around commas, class ids other than 1 and
  2, several points in one pixel, an Exif block, a frame header beyond 64 KiB, a stored image and every
  error were run on synthetic zips only (through the harness's `IO` and loader over a local range server);
  the example's tables end their lines with LF, its images are deflated JFIF files without Exif, and it
  uses origin 0 and the classes 1 and 2.

## Tested on

`zenodo-8417503-ocelot-cell-tissue-histopathology` (examples/): the cell tables
`annotations/<split>/cell/<nnn>.csv` as three `zyx` `uint8` labels, `(400, 1024, 1024)` (train),
`(137, 1024, 1024)` (val) and `(126, 1024, 1024)` (test), paired with the cell raws
`images/<split>/cell/<nnn>.jpg` (raw 3, 4, 5 of the binding; raw 0 to 2 and their tissue masks are the
issue's draft, unchanged).

- **All 663 tables were parsed** from the downloaded zip: 0 to 6,999 bytes, LF lines, no blank line, no
  header, 0 to 712 cells a file, 113,026 in all (train 23,332 of class 1 and 42,505 of class 2, val 8,400
  and 16,312, test 9,603 and 12,874). No other class id, no x or y outside 0..1023, no two cells in one
  pixel. 650 tables are deflated members, 13 stored (the empty ones and six of one or two lines).
- **Seven tables are 0 bytes**: train 008, 042, 053, 217, 392 and test 558, 570. They read as planes of
  zeros. Their images show bare glass, red blood cells and material without nuclei, so an empty table is a
  patch with no cell to mark; the release notes say the four under-annotated test cases (586, 589, 609, 615)
  were taken out of this version.
- **Pairing.** In each split `images/<split>/cell/` and `annotations/<split>/cell/` hold the same stems
  (train 001 to 400, val 401 to 537, test 538 to 667 without the four above), three digits each, so the
  order by name is the order by number. The tissue images of the same numbers are not named by `images`.
- **`origin: 0`.** x and y each run from 0 to 1023 on images 1024 wide and high (`test/cell/600.csv` holds
  `0,819,1`): only pixel indices from 0 fit.
- **x is the column, y the row** (the record: "Rows x,y,class in pixel coordinates"). The pixels agree: on
  every third table (220 with points, 37,926 cells) the image's mean grey in the 5x5 pixels around (row y,
  column x) is 100.9, on the haematoxylin-dark nuclei, against 160.5 around (row x, column y) and 161.8 at
  random pixels, and it is the darker of the two in all 220 files.
- **Every plane was read** through the harness's loader and `IO` from the cached zip: each of the 663 planes
  equals the plane painted from its table by hand (`plane[y, x] = class`), whole and on a 256x256 region,
  and holds as many marked pixels as its table has lines. `test/cell/538.csv`, the file the two earlier
  readers failed on, was read after `539.csv`.
- **Harness, on the real host.** `smoke` ok with no warning and no error: six raws
  `(400 | 137 | 126, 3, 1024, 1024)` and six labels `(400 | 137 | 126, 1024, 1024)`, 11,145,341 bytes, 2 min
  46 s (nearly all of it Zenodo's rate limit, which `io` waits for). `crop --n 24` (from the cached zip)
  made 24 crops, 8 of them of the cell raws (train 073 and 280, test 652): each crop's
  `labels/manual_gt-cell-points.png` equals its image's table placed by hand, 54 cells in all, and its
  `raw.png` is that image's box. `verify` on the issue's record block reports only `crop.json has no
  licence` for each crop: that block has no `license`. `preview` drew them, the points on the nuclei.
- The synthetic runs (see *Known limits*) covered the variants listed there, regions by slice, step and
  single index against a hand-painted stack, stored and deflated members, names whose text order is not
  their number order, each error, and that open reads no table and a read one table once.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
