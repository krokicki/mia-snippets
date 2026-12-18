# tiff-rgb-zip-csv-image-class-canvas-i1143

Reads **single-page 8-bit RGB TIFFs of differing height and width that are members of a zip**, one image per z
plane on a canvas the binding gives (`zcyx` `uint8`), and **the class a CSV table gives each image** as a label on
the same planes (`zyx` `uint8`).

It is for a classification set kept as two files:

| file | what it is | array |
|---|---|---|
| a zip of small RGB TIFFs, one object each, of many sizes (`PlanktoShare/<name>.tif`) | the images | the pictures, `zcyx`, each image in the centre of a canvas |
| a CSV with one row per image: a column with the image's file name, columns with its class as text | the annotation: a class per image | the label, `zyx`, the class id on the image's pixels |

One snippet reads both, so that the two arrays get their planes by one rule. `tiff-rgb-zip-sizes-glob-i412` reads
such pictures but knows no table, and `csv-image-class-tiff-zip-canvas-glob-i1071` reads such a table but orders
the planes otherwise, refuses a member without a row and measures every header at open.

## What it reads

- **URLs.** The images as `<zip url>::<pattern>`: an `fnmatch` pattern over the zip's member names (`*` also
  crosses `/`), or one member's name; several such urls are one set. And, optionally, the table: the one url
  whose path ends `.csv` (a query string and Zenodo's trailing `/content` are left out of that test). Any order.
- **Planes.** The chosen members, sorted by member name as plain text (the order of `io.expand`), the zips in the
  order the urls first name them. Then, in this order:
  - *with a table*, a row belongs to the member whose file name without folders, extension included, equals the
    row's cell in `image_column`. The table may hold rows for images the urls do not choose (a test binding of
    two members takes the whole table); those rows are ignored. A chosen member **without a row** is what
    `no_row` says: `leave_out` of the array, or `zero`, kept as a plane that a label leaves 0. Where such
    members exist and `no_row` is not given, open raises with their number and names.
  - *with `duplicates: first`*, a member whose bytes are those of an earlier plane is left out. Equal bytes are
    read from the zip's directory, one CRC-32 and one uncompressed size, with no file read. On a label, two such
    members whose classes differ raise.
- **Canvas.** Every plane is `canvas` `[height, width]`. An image of `h x w` sits unchanged at rows
  `(H - h) // 2` to `+ h` and columns `(W - w) // 2` to `+ w`; the rest is 0. Nothing is cropped or resampled. An
  image **larger than the canvas** is what `larger` says: `error` (default) raises when its plane is read, naming
  the image, its plane and its size; `empty` leaves its plane 0 in the pictures and in the label.
- **Pictures** (no `class_column`): `zcyx` `uint8`, c = red, green, blue, the file's samples unchanged. A file
  must be a single-page TIFF of three 8-bit samples with photometric RGB (chunky or planar, any compression
  `tifffile` decodes); anything else raises when its plane is read, saying what the file holds.
- **Label** (`class_column` and `classes`): `zyx` `uint8`. The rectangle the image occupies holds the 1-based
  position in `classes` of the image's class; **the fill around it is 0: it is no image and has no class**. So a
  nonzero label pixel is where a picture is, which is what the crop job aims a crop at. Planes of a member
  without a row (`no_row: zero`) and of an image larger than the canvas (`larger: empty`) are 0 throughout.
- **Table.** Comma separated with a header line (UTF-8, a BOM accepted, quoted cells as Python's `csv` reads
  them); names and cells lose the blanks around them; empty lines are passed over; a row with another number of
  fields than the header raises with its line; two rows for one image raise with both lines.
- **Voxel size.** What the first image's tags state: `XResolution` = `YResolution` with `ResolutionUnit`
  centimetre or inch give `y` and `x` in nm; no tags, no unit or two that differ give `None`. An image whose tags
  state another size than the first raises when it is read.
- **When, and how much.** A member's height and width are in its own TIFF header, and a deflated member cannot
  be read from the middle, so no open reads them all. `open_array` reads the zip's directory (by range), the
  table (whole) and the first image, which gives the kind of file and the pixel size. Plane `k` costs member `k`,
  one request for its local header and data together (`io.fetch`), the first time either array reads it; the
  label reads only the header of the staged member. `access` is `plane`. Any int, slice, step and direction is
  read; an index outside the array raises `IndexError`.

The opened label also has `classes`, the names in id order, for a test or a debugging round.

## Params

Every param is chosen from this snippet's own errors and the record, with no other tool: leave one out (or get it
wrong) and `harness smoke` reports what the files offer. No param needs `harness describe`'s format parsers.

- A url without `::<pattern>`, or a pattern that matches nothing, raises with the zip's file counts by folder
  and extension: `it holds 53325 files (the first is 'PlanktoShare/pia1.2022-09-25.1742+N00003361.tif'):
  'PlanktoShare/': 53325 .tif`.
- `image_column` (needed with a table): left out, or not a column, the error lists every column, with all its
  values and their rows when they are at most 12, the number of distinct values and three examples otherwise:

  ```
  params.image_column is needed, the name of the column that holds each image's file name (got None); the table
  has 52882 rows and the columns 'Organisation' (2 distinct: 'CEFAS' (x3838), 'WMR' (x49044)), 'Instrument' (2
  distinct: 'Pi10_01' (x3838), 'Pi10_06' (x49044)), 'imageID' (52882 distinct, e.g.
  'pia6.2023-05-30.1203+N00024928.tif', ...), 'group' (3 distinct: 'Non_taxo_particle' (x10140), 'Organism'
  (x39291), 'Taxo_particle' (x3451)), 'aphiaID' (90 distinct, e.g. 'NA', '1080', '148899'), ...
  ```

  The image column is the one with as many distinct values as rows and file names as values.
- `no_row` (needed where chosen members have no row): `443 of the 53325 chosen members have no row in the table
  (pia1.2022-09-25.1800+N00000373.tif, ... and 435 more), and params.no_row says what becomes of them`.
  `leave_out` or `zero`; the same value on the pictures and their label.
- `duplicates`: `keep` (default) or `first`.
- `canvas` (needed): left out, the error states what the zip's directory says of the chosen images, their sizes
  in bytes, and, where the first image is an uncompressed file, the pixel counts those amount to:

  ```
  params.canvas is needed, [height, width] of every plane: the images differ in size and an array has one shape.
  the first image (pia1.2022-09-25.1742+N00003361.tif) is 32x32 (height x width) in 3572 bytes; the 52870 images
  are 2204 to 8550524 bytes (median 17804; the largest is pia7.2024-07-18.0400+N00003691.tif). If every file is
  laid out as the first (uncompressed, 3 bytes a pixel and about 500 bytes of header and tags), their pixel
  counts are: median 5768 (a square of 75), 90% 33016 (a square of 181), 99% 241770 (a square of 491), largest
  2850008 (a square of 1688); and of the canvases ([64, 64], ..., [2048, 2048]) an image with more pixels than
  the canvas cannot fit: 32400 hold more than [64, 64], 10467 hold more than [128, 128], 2775 hold more than
  [256, 256], 461 hold more than [512, 512], 32 hold more than [1024, 1024], 0 hold more than [2048, 2048]. A
  long narrow image of fewer pixels may not fit either: ...
  ```

  These counts are a lower bound on the images that do not fit: here 4,665 of the 52,870 are taller or wider
  than 256, not 2,775 (below). The same value on the pictures and their label.
- `larger`: `error` (default) or `empty`. `empty` where the canvas is meant to hold most images and not all.
- `class_column` (makes the array the label) and `classes` (needed with it): the class names in id order, each
  once, at most 255. `classes` must name every value the column holds on the rows of the array's images; left
  out, or leaving one out, the error lists each such value with its rows (`column 'group' holds 3 distinct values
  on the 52882 rows of this array's images, each with its rows: 'Non_taxo_particle' (x10140), 'Organism'
  (x39291), 'Taxo_particle' (x3451)`; for `customName` all 132). A name no row has is allowed and keeps its id.
  The order is the binding's choice, since a table of text has none: the record's class order.

## PlanktoShare (Zenodo 19119233)

- `PlanktoShare.zip` (2,185,838,234 bytes): the folder entry and 53,325 deflated members
  `PlanktoShare/pia<serial>.<yyyy-mm-dd>.<hhmm>+N<id>.tif`, 3,016,009,452 bytes uncompressed. Every one, read
  from a whole copy of the zip while the snippet was written, is a little-endian single-page TIFF of three 8-bit
  samples, photometric RGB, uncompressed in one strip at byte 392 with its IFD at byte 8, and states
  `XResolution` = `YResolution` = 1000 with `ResolutionUnit` 3 (centimetre): 10 um a pixel. Beside its
  pixels a file holds 476 to 6,116 bytes of header, GPS and other tags.
- Sizes: 3,665 different ones, all multiples of 8. Heights 24 to 2008 (median 80, 99% up to 1216), widths
  24 to 1904 (median 72, 99% up to 480); the tallest is 2008 x 64, the widest 1160 x 1904.
- `PlanktoShare_labels.csv` (7,455,030 bytes): 52,882 rows of 13 columns, `imageID` the member's file name,
  each once, every one a member of the zip. 443 members have no row. `group`: Organism 39,291, Taxo_particle
  3,451, Non_taxo_particle 10,140. `customName` has 132 values, `aphiaName` 90 (with `NA`).
- 12 pairs of members hold the same bytes, `<name>(1).tif` and `<name>.tif`; both of each pair have a row, with
  the same `group` and `customName`.
- The example's planes are the 52,870 members with a row, less the second of each pair. On canvases, of those:

  | canvas | fit | larger | fit, but cover under 5% of the plane |
  |---|---|---|---|
  | [128, 128] | 38,965 | 13,905 (26.3%) | 139 |
  | [256, 256] | 48,205 | 4,665 (8.8%) | 16,809 (31.8%) |
  | [512, 512] | 51,112 | 1,758 (3.3%) | 39,982 |
  | [1024, 1024] | 52,173 | 697 (1.3%) | 49,352 |
  | [2048, 2048] | 52,870 | 0 | 52,200 |

  The last column matters to `harness crop`, whose content test rejects a crop of which one value holds more
  than 95%: a small image in a large plane is such a crop.

## Known limits

- The label says what class an image is, not where the object is in it: every pixel of an image has the same
  id, the bright background around the object too.
- No canvas serves every image of a set like this one. With `larger: empty` the largest and the long narrow
  objects are left out, and which ones is known only when a plane is read: the shape counts them as planes. A
  canvas that holds everything makes most planes nearly all fill.
- One request per plane. Zenodo answered about 23 requests a minute during the tests (the rest with 429, which
  `io` waits out), so a job that reads thousands of planes is slow there, while the whole zip came in 12 minutes
  in about 260 pieces. The snippet does not take the zip whole; where a job has staged it, `io` serves the members
  from that file and the snippet asks the network for nothing.
- Equal bytes are judged by CRC-32 and size as the zip's directory states them, not by reading the files.
- A row is matched by file name without folders, exactly; a chosen file name that occurs in two folders and has
  a row raises. Rows are never chosen by another column (a split).
- One table per array, comma separated with a header, one class per image from one column; at most 255
  classes. An empty cell is a value like any other. The table is read whole at open (refused over 256 MiB).
- A zip inside a zip is not read; encrypted members raise.
- The pixel size is what the tags state, right or not; tags that state a print size (72 per inch) are reported
  the same way.
- The example's files are deflated members holding uncompressed chunky RGB. Stored members, zlib-compressed and
  planar files, files with other or no resolution tags, grey files and non-TIFFs were exercised on synthetic
  zips over a local range server only.

## Example

`examples/zenodo-19119233-planktoshare-pi10.yaml`: the 52,870 images as raw 0 and their `group` as its semantic
label. With `MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

- `harness smoke`: ok; raw `[52870, 3, 256, 256]`, label `[52870, 256, 256]`; no errors; one warning, `label 0:
  dtype uint8 is not the record's ['unknown']`; 14,355,310 bytes fetched from an empty cache in 30 s: the zip's
  directory (6.9 MB), the table (7.5 MB) and the first image.
- A test binding of the two members the issue names, with the whole table: ok, raw `[2, 3, 256, 256]`,
  14,355,573 bytes. Plane 0 is `pia1.2022-09-25.1742+N00003830.tif` (24 x 32) and plane 1
  `pia6.2023-05-30.1203+N00025151.tif` (88 x 112): both equal the file's pixels, decoded with `tifffile` alone,
  on the centred rectangle and 0 around it, and the label is 1 (Organism, each file's row) on that rectangle.
- **422 planes against the files**, with no code of this snippet: from a whole copy of the zip, decoded with
  `tifffile`, and the table read with `csv.DictReader`, the plane list rebuilt from the zip's directory (members
  with a row, sorted, second copies dropped). 400 planes evenly spaced through the array, the first 20 whose image
  is larger than the canvas and the two above: every raw plane, label plane and a sub-region of each equal the
  reference; 58 of them are larger than the canvas and 0 in both arrays; label ids 1, 2, 3 on 274, 26 and 64.
  With `larger: error` the first such plane raises: `...N00006958.tif (plane 628): the image is 144x328 (height
  x width), larger than params.canvas 256x256`.
- `harness crop --n 4 --seed 1`: 4 crops of 4 in 57 s (8 candidates rejected for content, 9 for overlap), each a
  whole plane, two placed on an annotation and two as drawn; `voxel_size_nm` 10000, `extent_um` 2560. `harness
  verify` found one fault per crop, `crop.json has no licence`: the record block of the issue, all this test had
  of the record, carries no licence.
- The errors quoted above (no pattern, no `image_column`, no `no_row`, no `canvas`, no `classes` for `group`
  and for `customName`) were raised on these files.
- On synthetic zips and tables over a local range server (9 tests through the harness loader): both arrays
  equal a reference built without the snippet, whole and on regions (ints, slices, steps, backward slices, numpy
  ints, empty ranges), with `IndexError` outside; the label is nonzero exactly where the raw's image is; open
  reads one image and a plane one member, once for both arrays; `no_row` leave_out and zero, and no table;
  `duplicates: first`, with the refusal of two classes for one picture; `larger` error and empty, at open and at
  read; members by name in any url order; a table with a BOM, two rows for an image, a ragged row; stored
  members, zlib and planar files, a file of another pixel size, a grey file, a file that is no TIFF; every error
  that offers choices.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
