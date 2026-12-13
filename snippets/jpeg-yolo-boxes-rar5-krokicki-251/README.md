# jpeg-yolo-boxes-rar5-krokicki-251

Reads the JPEG images inside a **RAR 5 archive** as one array, one image per z plane, and the boxes that the
**YOLO tables in the same archive** give for those images, filled on the same planes.

- **Images** (`glob` alone): every member the glob matches is one z plane, sorted by member name. RGB JPEGs read
  as `zcyx` with R, G, B as `c`, grey ones as `zyx`; `uint8`, as stored (no EXIF rotation is applied).
- **Boxes** (`glob` and `tables`): `zyx`, `uint16`, the planes of the image array bound with the same `glob`.
  A table is a text file for one image, one row per box:

  ```
  3 0.17734375 0.38125 0.03125 0.05625
  ```

  `class_id x_center y_center width height`, the four numbers as fractions of the image's width and height. A
  table names no image and has no size: it belongs to the image with its **stem**, the file name without its
  folders and its last extension only (`train/labels/IMG_0502_jpg.rf.2943.txt` and
  `train/images/IMG_0502_jpg.rf.2943.jpg` have the stem `IMG_0502_jpg.rf.2943`), and is painted on that image's
  grid.

It was written for `figshare-33205137-honey-pollen-acacia-sidr-trifolium`: `Honey pollen Dataset.rar`, 53.8 MB,
a Roboflow export with 811 JPEGs of 640 x 640 in `train/images/` (652), `valid/images/` (105) and `test/images/`
(54), and a table for each in `<split>/labels/`, 14,046 boxes of pollen grains in all.

## Params

None of them needs `harness describe`: the errors of `harness smoke` give the choices.

- **`glob`** (needed by every array): an `fnmatch` pattern over the full member names (case-sensitive, `*` also
  crosses `/`), e.g. `train/images/*.jpg`. Bind the array without it, or with a guess that matches nothing, and
  the error lists the archive's folders with the kind and number of their files, as patterns to copy:
  `'test/images/*.jpg' (54 files), 'test/labels/*.txt' (54 files), 'train/images/*.jpg' (652 files), ...`. The
  url is the archive's plain url, never `<url>::<member>` (a zip member address, which the harness expands
  through a zip directory).
- **`tables`** (box arrays, and what makes an array one): a pattern, as `glob`, over the member names of the
  YOLO tables, e.g. `train/labels/*.txt`. Give the box array the `glob` of the image array it pairs with: plane
  k is then the table of image k of that array. All matching tables are read at open (they are small: 134 kB
  packed for the 652 of `train/labels/`).
- **`boxes`** (required with `tables`): `instance` fills each box with its 1-based number among the rows of its
  table (blank lines are not counted; ids restart in every plane). It needs no class names. `semantic` fills it
  with its class id + 1. Bind the tables without `boxes` and the error says what they hold:
  `The 652 tables of params.tables hold 11461 rows, with the class ids 0 (5 rows), 1 (8 rows), 3 (11184 rows),
  4 (261 rows), 5 (3 rows); 9 tables have no row and are all-background planes (the first 'train/labels/IMG_0542_...txt');
  no row is a polygon row (more than 5 fields).`
- **`classes`** (required with `boxes: semantic`, refused with `instance`): the class names in class id order
  from 0, as strings, one for every id up to the largest the tables use (a `data.yaml`, `obj.names` or the
  dataset's description gives them; the tables do not). Missing, or shorter than an id a table uses, the error
  lists the class ids with their row counts as above. A semantic id is the class id + 1.

## How tables, images and planes go together

- The tables of `tables` and the images of `glob` must **pair one to one by stem**. Otherwise open raises and
  lists the tables without an image and the images without a table, with examples of both names. A table without
  an image has no grid to be painted on; an image without a table is not read as an empty plane, because
  nothing in the archive says it was annotated. A stem that two tables or two images of a glob have (the same
  file name in two folders) raises too: narrow the glob to one folder.
- The planes are the images sorted by member name, and the tables follow their images.
- All images of an array have one size, the first image's, read from its JPEG frame header at open (nothing is
  decoded then). An image of another size or sample count raises at `read`, naming the member: bind images of
  another size as an array of their own. A box plane checks the frame header of its own image the same way,
  since a row's fractions are of that image's size; it does not decode the image.
- **A table without rows is an all-background plane.** See "What the dataset holds" for the 14 of this archive.
- Background is 0. Where boxes overlap the smaller one is on top (of two with the same area, the later row).
- An edge is rounded to the nearest pixel boundary, an edge halfway between two pixels to the higher one, so
  that a box keeps its width (here most edges are at half pixels: centre 113.5, width 20 fills columns 104 to
  123). A box thinner than a pixel keeps the pixel its middle lies in.
- A box may reach past the image's edge (an object the frame cuts): the part on the image is filled.
- A row raises at open, with its table and line, when it is a **polygon row** (a class id and more than four
  numbers: `class_id x1 y1 x2 y2 ...`, which this snippet does not paint; the error says so and counts them),
  when it is not a whole class id and four numbers, when a number is not finite or a width or height is not
  positive, and when no part of the box is on the image (which is what pixel coordinates instead of fractions
  look like).

## The RAR 5 archive

No RAR decoder is on the harness allowlist or in the standard library, so `snippet.py` reads the container and
unpacks the compression itself, in Python (the reader of `tiff-yolo-boxes-rar5-krokicki-149` and
`jpeg-rar5-csv-box-rows-krokicki-213`, copied: snippets share no code):

- **Listing.** The members are listed from the copies of the file headers that RAR keeps at the end of an
  archive (the quick open record the main header points to), and a header that is not in it by walking the
  archive from header to header. Every header is checked against its CRC32. For this archive the record holds
  the headers of the images but not of the small tables, so the listing reads the archive's two ends and the
  three `labels/` folders: 3.5 MB of the 53.8 MB, which is also every table.
- **Members.** A member is read by one range read of its packed bytes and unpacked on its own; `read` unpacks
  the members of the planes it is asked for and nothing else (`access` is `plane`: a y/x region costs its
  member, about 60 kB here). Stored members (method 0) and the RAR 5.0 compression (methods 1 to 5: LZ77 with
  Huffman codes, with the delta, x86 and ARM filters undone) are read. **Every member unpacked is checked
  against the CRC32 in its header**, so a stream this reader gets wrong raises instead of returning wrong
  pixels.
- **Refused**, with an error that says which: a member packed *solid*, an encrypted member or encrypted
  headers, a volume of a multi-volume archive, a member without a CRC32 (archives made with BLAKE2 checksums
  only), a link, the RAR 7 compression for dictionaries over 4 GiB, and RAR 1.5 to 4 archives.
- A host that serves no ranges gets the archive fetched whole (`io.fetch`), once.
- Unpacked members are kept up to 64 MiB for the process, so the image a box plane takes its size from and the
  plane the image array reads from the same member are unpacked once.

## What the dataset holds

Found by reading every member of `Honey pollen Dataset.rar` (1,622 members: 811 JPEGs, 811 tables; no
`data.yaml` or other file that names the classes):

- All 811 JPEGs are baseline, 640 x 640, three samples, without EXIF.
- All 14,046 rows are box rows of five fields; **no table holds a polygon row**. No box reaches past an edge.
- **Class ids** and their rows: 0 (5), 1 (11), 2 (1), 3 (13,605), 4 (418), 5 (6). By split: train 0 (5), 1 (8),
  3 (11,184), 4 (261), 5 (3); valid 2 (1), 3 (1,560), 4 (139); test 1 (3), 3 (861), 4 (18), 5 (3). The archive
  does not name them, and the record names three floral sources for six ids, so `semantic` cannot be bound
  from the archive alone; `instance` can.
- **14 tables are empty** (0 bytes): 9 in train, 3 in valid, 2 in test. They belong to the augmented copies of
  four source photos (`IMG_0542`, `IMG_1486`, `IMG_1487`, `IMG_1488`), and those images do show pollen grains,
  larger ones of another kind than the boxed grains elsewhere: the photos were left unannotated, not found
  empty. Their planes are all background. A crop job rejects a crop without a label pixel, so none is cropped
  from them, but a use that takes background as "no pollen here" would be wrong on these 14 planes.
- In the other images the boxes frame the grains in focus (checked by drawing them on the images); blurred
  grains out of the focal plane and debris are mostly not boxed.
- 5 boxes are hidden entirely by a smaller or later box drawn over them, so 14,041 of the 14,046 boxes have
  pixels.

## What was tested

- On the real archive (485 JPEGs and 789 tables packed with method 3, 326 JPEGs and 22 tables stored, none
  solid): all 1,622 members unpack and pass their CRC32. All 811 image planes of the three arrays equal the
  JPEGs decoded directly, and all 811 planes of the box arrays, `instance` and `semantic`, equal a second,
  independent painting of the 14,046 rows (pixels whose centre lies in the box, drawn by another routine).
  `train/labels/IMG_0502_jpg.rf.29433aac5997d4627d591b9623a3ab94.txt` (plane 0 of train, 35 boxes) was read
  after plane 7 and has the ids 1 to 35. `harness smoke` on the example binding fetches 3.5 MB.
- On hand-made archives of stored members over a local range server: grey JPEGs, a box past the edge, a box
  thinner than a pixel, nested and equal boxes, a table with a BOM and CRLF, a last row without a newline, an
  empty table, an image of another size, a server without ranges, and every error above (no or wrong `glob`,
  `tables` without `boxes`, `semantic` without or with too few `classes`, a polygon row, a short row, pixel
  coordinates, tables and images that do not pair, a stem held twice, a glob that chooses the other kind of
  file, a CMYK JPEG, a zip member url).
- The x86 and ARM filters of the RAR compression have met no real data here either; the CRC32 check is what
  stands behind them.

## Limits

- One archive per array (one url); the tables are in the archive of their images.
- Boxes only: polygon rows and oriented boxes are refused, not painted.
- `voxel_size_nm` is always `None`: neither a YOLO table nor a JPEG gives a pixel size (JFIF density is a print
  size).
- Filled boxes are detection boxes, not outlines: an `instance` array of them is one id per box, and whether
  that may be published as instance segmentation is the binding's and the reviewer's call.
- The snippet cannot check that two arrays were bound with the same `glob`; the binding's `reasons` say so.
- 8-bit grey and three-sample JPEGs only (a CMYK or 12-bit JPEG raises). The pixels are returned as stored: an
  EXIF orientation is not applied (these files have none).
- No way to leave single images out of an array other than the glob.
- Unpacking is pure Python, about 6 MB of unpacked bytes per second: a crop job reads a handful of planes;
  reading all 811 image planes of this dataset and both paintings of their tables once took 42 s of one core.
