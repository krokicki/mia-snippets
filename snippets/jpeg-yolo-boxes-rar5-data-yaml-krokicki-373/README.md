# jpeg-yolo-boxes-rar5-data-yaml-krokicki-373

Reads the JPEG images inside a **RAR 5 archive** as one array, one image per z plane, and the boxes that the
**YOLO tables in the same archive** give for those images, filled on the same planes, with the class names taken
from the archive's own **class map** (the `names` of a `data.yaml`).

- **Images** (`glob` alone): every member the glob matches is one z plane, sorted by member name. RGB JPEGs read
  as `zcyx` with R, G, B as `c`, grey ones as `zyx`; `uint8`, as stored (no EXIF rotation is applied).
- **Boxes** (`glob` and `tables`): `zyx`, `uint16`, the planes of the image array bound with the same `glob`.
  A table is a text file for one image, one row per box:

  ```
  1 0.731250 0.947656 0.050000 0.048438
  ```

  `class_id x_center y_center width height`, the four numbers as fractions of the image's width and height.

It was written for `zenodo-7657731-cryptosporidium-giardia-yolo`: `Cryptosporidium_dataset.rar`, 147.5 MB, two
YOLO datasets side by side (`optical_microscopy_images/`, `phase_contrast_microscopy_images/`), each with a
`data.yaml` and `train/`, `valid/` and `test/` folders that hold `images/*.jpg` and `labels/*.txt`.

It is `jpeg-yolo-boxes-rar5-krokicki-251` (its RAR 5 reader and box painting, copied: snippets share no code)
with three things that archive did not need:

1. a glob may **span the splits**: a table is paired with the image of its own split, not by stem alone;
2. **tables without an image** (and images without a table) are listed, and left out (or read as background)
   when the binding says so, instead of always refusing the array;
3. the **class names are read from the archive** and the binding's `classes` is checked against them.

## Params

None of them needs `harness describe`: the errors of `harness smoke` give the choices.

- **`glob`** (needed by every array): an `fnmatch` pattern over the full member names (case-sensitive, `*` also
  crosses `/`), e.g. `optical_microscopy_images/*/images/*.jpg`. Bind the array without it, or with a guess that
  matches nothing, and the error lists the archive's folders with the kind and number of their files, as
  patterns to copy: `'optical_microscopy_images/*.yaml' (1 file), 'optical_microscopy_images/test/images/*.jpg'
  (52 files), 'optical_microscopy_images/test/labels/*.txt' (52 files), ...`. The url is the archive's plain url,
  never `<url>::<member>` (a zip member address, which the harness expands through a zip directory).
- **`tables`** (box arrays, and what makes an array one): a pattern, as `glob`, over the member names of the
  YOLO tables, e.g. `optical_microscopy_images/*/labels/*.txt`. Give the box array the `glob` of the image array
  it pairs with: plane k is then the table of image k of that array.
- **`boxes`** (required with `tables`): `instance` fills each box with its 1-based number among the rows of its
  table (blank lines are not counted; ids restart in every plane) and needs no class names. `semantic` fills it
  with its class id + 1. Bind the tables without `boxes` and the error says what they hold:
  `The 521 tables of the images hold 1625 rows, with the class ids 0 (195 rows), 1 (1430 rows); 134 tables have
  no row and are all-background planes (the first '...'); no row is a polygon row (more than 5 fields). 10 tables
  without an image are left out: [...]. The archive names the classes of these tables in
  ['optical_microscopy_images/data.yaml'] (...): ['Giardia', 'C. parvum'], so class id 0 is 'Giardia', 1 is
  'C. parvum'.`
- **`classes`** (required with `boxes: semantic`, refused with `instance`): the class names in class id order
  from 0, as strings; a semantic id is the class id + 1. Where the archive has a class map for the tables (see
  below) the list **must be its names, as written and in its order**; bind `boxes: semantic` without `classes`
  and the error says `set params.classes to ['Giardia', 'C. parvum']`. A list that differs raises and shows the
  archive's. Only an archive without a class map takes the names on the binding's word (from the dataset's
  description), one for every id the tables use.
- **`tables_without_image: skip`**: leaves out the tables that belong to no image of `glob`. Without it such
  tables raise, and the error lists them (up to 12 names) and names this param. Set although every table has an
  image, it raises too, so a binding carries it only where something is left out.
- **`images_without_table: background`**: reads an image that has no table as an all-background plane. Without
  it such images raise and are listed: nothing in an archive says whether an image without a table was looked
  at. Set although every image has a table, it raises.

## How tables, images and planes go together

- A table belongs to the image of `glob` with its **stem** (the file name without its folders and its last
  extension) **in the same folder, or in a folder whose path differs in one name**:
  `<set>/valid/labels/42color.txt` and `<set>/valid/images/42color.jpg`, or `labels/<split>/a.txt` and
  `images/<split>/a.jpg`. A table beside its image wins over one a folder away. So `a.txt` of `train/labels/` is
  never the table of `valid/images/a.jpg`, and a glob may span splits whose file names repeat. Two tables at the
  same distance from one image, or one table for two images, raise: narrow the glob.
- The planes are the images sorted by member name, and the tables follow their images. An image array of
  `jpeg-rar5-csv-box-rows-krokicki-213` bound with the same glob has the same order, but bind the raw with this
  snippet so that both are listed and sized by the same code.
- All images of an array have one size, the first image's, read from its JPEG frame header at open (nothing is
  decoded then). An image of another size or sample count raises at `read`, naming the member. A box plane
  checks the frame header of its own image the same way, since a row's fractions are of that image's size.
- **A table without rows is an all-background plane**; the survey counts them.
- Background is 0. Where boxes overlap the smaller one is on top (of two with the same area, the later row).
- An edge is rounded to the nearest pixel boundary, an edge halfway between two pixels to the higher one, so
  that a box keeps its width. A box thinner than a pixel keeps the pixel its middle lies in. A box may reach
  past the image's edge (an object the frame cuts): the part on the image is filled.
- A row raises at open, with its table and line, when it is a **polygon row** (a class id and more than four
  numbers), when it is not a whole class id and four numbers, when a number is not finite or a width or height
  is not positive, when no part of the box is on the image (pixel coordinates instead of fractions), and, with
  `semantic`, when its class id has no name.
- The tables that have an image are read at open (they are small); tables left out are not read.

## The class map

A YOLO table holds class ids. Their names are in a YAML file of the dataset, which Ultralytics calls
`data.yaml`:

```yaml
names:
- Giardia
- C. parvum
nc: 2
train: optical_microscopy_images/train/images
val: optical_microscopy_images/valid/images
```

- The class map of a table is the **nearest YAML file with `names`** (`*.yaml`, `*.yml`, up to 1 MiB): one in
  the table's folder, else in the folder above it, and so on to the top of the archive. `names` is a list in
  class id order, or a mapping of every id from 0 to its name. The names are taken as written: `No` or `1` stay
  strings. A YAML file without such an entry, or one that does not parse, is not a class map.
- With `boxes: semantic` all tables of an array must have the same names (two `data.yaml` with the same list
  are one class map); otherwise a class id would mean two things in one array, and open raises with the files
  and their names. `instance` does not mind.
- Two YAML files with different `names` in one folder raise: the archive does not say which one holds.
- An archive whose only class maps are in other folders than those above the tables has them listed by the
  error (`elsewhere in it 'other/data.yaml' has names [...]`) but not applied.
- `nc`, `train`, `val` and the other keys are not read.

## The RAR 5 archive

No RAR decoder is on the harness allowlist or in the standard library, so `snippet.py` reads the container and
unpacks the compression itself, in Python (the reader of `jpeg-yolo-boxes-rar5-krokicki-251`, unchanged):

- **Listing.** The members are listed from the copies of the file headers that RAR keeps at the end of an
  archive (the quick open record the main header points to), and a header that is not in it by walking the
  archive from header to header. Every header is checked against its CRC32.
- **Members.** A member is read by one range read of its packed bytes and unpacked on its own; `read` unpacks
  the members of the planes it is asked for and nothing else (`access` is `plane`: a y/x region costs its
  member, about 85 kB here). Stored members (method 0) and the RAR 5.0 compression (methods 1 to 5: LZ77 with
  Huffman codes, with the delta, x86 and ARM filters undone) are read. **Every member unpacked is checked
  against the CRC32 in its header**, so a stream this reader gets wrong raises instead of returning wrong
  pixels or class names.
- **Refused**, with an error that says which: a member packed *solid*, an encrypted member or encrypted
  headers, a volume of a multi-volume archive, a member without a CRC32, a link, the RAR 7 compression for
  dictionaries over 4 GiB, and RAR 1.5 to 4 archives.
- A host that serves no ranges gets the archive fetched whole (`io.fetch`), once.
- Unpacked members are kept up to 64 MiB for the process, so the image a box plane takes its size from and the
  plane the image array reads from the same member are unpacked once.

## What the dataset holds

Found by reading every member of `Cryptosporidium_dataset.rar` (3,468 members: 1,727 JPEGs, 1,737 tables, two
`data.yaml`, two Ultralytics `labels.cache`; 1,876 stored and 1,592 packed with method 3, none solid):

- All 1,727 JPEGs are baseline JFIF, 640 x 640, three samples, without EXIF. Optical: 521 (test 52, train 365,
  valid 104), named `<n>color.jpg`; phase contrast: 1,206 (test 118, train 846, valid 242), named `<n>.jpg`.
- Both `data.yaml` say `names: [Giardia, C. parvum]`: **class id 0 is Giardia, 1 is C. parvum**
  (*Cryptosporidium parvum*), the reverse of the order in which the record's title names them. Drawn on the
  images, the boxes of class 0 frame the large oval cysts (median box 65 x 63 pixels in the optical images, 72 x
  76 in phase contrast) and those of class 1 the small round oocysts (18 x 17 and 36 x 35), which is what
  Giardia cysts and Cryptosporidium oocysts look like.
- **10 tables have no image**, all in `optical_microscopy_images/valid/labels/`: `41color(1).txt`,
  `429color(1).txt`, `42color(1).txt`, `432color(1).txt`, `435color(1).txt`, `438color(1).txt`,
  `440color(1).txt`, `448color(1).txt`, `450color(1).txt`, `454color(1).txt`. Each is byte for byte the table
  without `(1)` beside it (`41color.txt`, ...), which has its image: copies made by a file manager. Leaving them
  out (`tables_without_image: skip`) loses no box. Every image has a table.
- The tables that have an image hold 2,605 rows, every one of five fields, no polygon row. Optical: 1,625 rows
  (class 0: 195, class 1: 1,430); phase contrast: 980 (class 0: 267, class 1: 713). 18 rows reach
  past an image edge by 0.0003 pixels (the rounding of six decimals) and are cut to the image. Every one of the
  2,605 boxes has pixels.
- **590 tables are empty** (134 optical, 456 phase contrast) and read as all-background planes. The twelve such
  images looked at (six of each set) show the counting chamber's grid, debris or an empty field and nothing
  that plainly is a cyst, so they look like fields without (oo)cysts, kept as negatives; the archive does not
  say so. A crop job rejects a crop without a label pixel, so none is cropped from them.
- No file name repeats between the folders of this archive, so pairing by folder changes nothing here; it
  matters for an archive whose splits reuse names.
- The pixel size is not in the archive (the images are 640 x 640 exports).

## What was tested

- On the real archive: all 1,727 image planes of the two arrays equal the JPEGs decoded directly from the
  members as `jpeg-yolo-boxes-rar5-krokicki-251` unpacks them, and all 1,727 planes of the box arrays,
  `semantic` and `instance`, equal a second, independent painting of the rows of each image's table (pixels
  whose centre lies in the box, drawn by another routine); 49 s of one core for all of it. Both `data.yaml` are
  packed members and pass their CRC32. y/x and z regions equal the slices of whole planes.
- The errors a binding's author meets on this archive, in order: no `glob` (the folders), `tables` without
  `tables_without_image` (the 10 tables), no `boxes` (the survey and the names), `semantic` without `classes`
  (`set params.classes to ['Giardia', 'C. parvum']`), `classes: [Cryptosporidium, Giardia]` (refused, with the
  archive's names), `tables_without_image: skip` on the phase-contrast tables (refused: nothing to leave out).
- `harness smoke` on the example binding fetches 7.0 MB; `harness crop --n 4` wrote four crops whose boxes
  frame the cysts in the overlays.
- On hand-made archives of stored members over the harness's range server, through the loader: a glob over
  three splits with the same file names and a different table in each; `images/<split>/` beside
  `labels/<split>/`; a table beside its image and another a folder away; tables without an image and images
  without a table, refused, accepted, and both params set without need; no table for any image; two tables for
  one image and one table for two; a class map as a list and as a mapping, in `.yml`, the nearest of two, names
  that YAML would read as a boolean and a number, a YAML file without `names`, one that does not parse, one
  with a gap in its ids, none above the tables, one shorter than the ids used, two in one folder that differ,
  two sets with different names (`semantic` refused, `instance` read); a table with a BOM and CRLF; polygon,
  short and pixel-coordinate rows; a box past the edge; an image of another size; grey JPEGs; a param the
  snippet does not declare; a zip member url; a server without ranges.
- The x86 and ARM filters of the RAR compression have met no real data; the CRC32 check stands behind them.

## Limits

- One archive per array (one url); the tables and the class map are in the archive of their images.
- Boxes only: polygon rows and oriented boxes are refused, not painted.
- A table more than one folder name away from its image, or at another depth, is not that image's table
  (`jpeg-yolo-boxes-rar5-krokicki-251` pairs by stem alone, within one folder of each kind).
- Where the archive has a class map, `classes` cannot differ from it, not even to correct a name: the binding's
  `label_key` and `reasons` are the place to say what a name stands for.
- A class map is looked for only in `.yaml`/`.yml` members (not `obj.names` or `classes.txt`).
- The tables left out are named by the error a binding without `tables_without_image` gets, and by the survey
  in the other errors; an array that opens does not report them.
- `voxel_size_nm` is always `None`: neither a YOLO table nor a JPEG gives a pixel size (JFIF density is a print
  size).
- Filled boxes are detection boxes, not outlines; whether they may be published as a segmentation is the
  binding's and the reviewer's call.
- The snippet cannot check that two arrays were bound with the same `glob`; the binding's `reasons` say so.
- 8-bit grey and three-sample JPEGs only (a CMYK or 12-bit JPEG raises). An EXIF orientation is not applied.
- Unpacking is pure Python, about 6 MB of unpacked bytes per second.
