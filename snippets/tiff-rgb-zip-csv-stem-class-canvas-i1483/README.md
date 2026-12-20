# tiff-rgb-zip-csv-stem-class-canvas-i1483

Reads **single-page 8-bit RGB TIFFs of differing height and width that are members of one or several zips**, one
image per z plane on a canvas the binding gives (`zcyx` `uint8`), and **the class a CSV table gives each image**
as a label on the same planes (`zyx` `uint8`), where **the table names an image by its file name without the
extension**.

It is for a classification set kept as zips of pictures and a table beside them:

| file | what it is | array |
|---|---|---|
| zips of RGB TIFFs of many sizes (`PRD_P025_D1_351.tiff`, one depth level of a biopsy each) | the images | the pictures, `zcyx`, each image in the centre of a canvas |
| a CSV with one row per labelled image: a column with the image's name without extension (`PRD_P025_D1_351`), a column with its class as text | the annotation: a class per image | the label, `zyx`, the class id on the image's pixels |

One snippet reads both, so that the two arrays get their planes by one rule. It is
`tiff-rgb-zip-csv-image-class-canvas-i1143` with another rule for finding a row: that one matches the cell to the
file name with its extension and finds no row here.

## What it reads

- **URLs.** The images as `<zip url>::<pattern>`: an `fnmatch` pattern over the zip's member names (`*` also
  crosses `/`), or one member's name. Several such urls, of one zip or of many, are one set. And, optionally,
  the table: the one url whose path ends `.csv` (a query string and Zenodo's trailing `/content` are left out of
  that test). Any order.
- **Planes.** The chosen members, sorted by member name as plain text within their zip, the zips in the order the
  urls first name them. Then, in this order:
  - *with a table*, a row belongs to the member whose file name without folders and without its extension (what
    follows the last dot) equals the row's cell in `image_column`. The table may hold rows for images the urls
    do not choose (the members of another zip of the set); those rows are ignored. A chosen member **without a
    row** is what `no_row` says: `leave_out` of the array, or `zero`, kept as a plane that a label leaves 0.
    Where such members exist and `no_row` is not given, open raises with their number and names.
  - *with `duplicates: first`*, a member whose bytes are those of an earlier plane is left out. Equal bytes are
    read from the zips' directories, one CRC-32 and one uncompressed size, with no file read. On a label, two
    such members whose classes differ raise.
- **Canvas.** Every plane is `canvas` `[height, width]`. An image of `h x w` sits unchanged at rows
  `(H - h) // 2` to `+ h` and columns `(W - w) // 2` to `+ w`; the rest is 0. Nothing is cropped or resampled. An
  image **larger than the canvas** is what `larger` says: `error` (default) raises when its plane is read, naming
  the image, its plane and its size; `empty` leaves its plane 0 in the pictures and in the label.
- **Pictures** (no `class_column`): `zcyx` `uint8`, c = red, green, blue, the file's samples unchanged. A file
  must be a single-page TIFF of three 8-bit samples with photometric RGB (any compression `tifffile` decodes);
  anything else raises when its plane is read, saying what the file holds.
- **Label** (`class_column` and `classes`): `zyx` `uint8`. The rectangle the image occupies holds the 1-based
  position in `classes` of the image's class; **the fill around it is 0: it is no image and has no class**.
  Planes of a member without a row (`no_row: zero`) and of an image larger than the canvas (`larger: empty`) are
  0 throughout.
- **Table.** Comma separated with a header line (UTF-8, a BOM accepted, quoted cells as Python's `csv` reads
  them); names and cells lose the blanks around them; empty lines are passed over; a row with another number of
  fields than the header raises with its line; two rows for one chosen image raise with both lines.
- **Voxel size.** What the first image's tags state: `XResolution` = `YResolution` with `ResolutionUnit`
  centimetre or inch give `y` and `x` in nm; no tags, no unit or two that differ give `None`. An image whose tags
  state another size than the first raises when it is read.
- **When, and how much.** A member's height and width are in its own TIFF directory, which in these files lies
  at the end of the file, and a deflated member cannot be read from the middle. So `open_array` with a canvas
  reads the zips' directories (by range), the table (whole) and the first image, which gives the kind of file
  and the pixel size. Plane `k` costs member `k`, staged whole (`io.fetch`) the first time either array reads
  it; the label reads only its header. Of a chunky page kept in strips, **only the strips under the rows asked
  for are decoded** (two rows a strip in the example's files: a 256-row box decodes 128 of an image's 4,434
  strips); a tiled or planar page is decoded whole. `access` is `plane`. Any int, slice, step and direction is
  read; an index outside the array raises `IndexError`.

The opened label also has `classes`, the names in id order, for a test or a debugging round.

## Params

Every param is chosen from this snippet's own errors and the record, with no other tool: leave one out (or get it
wrong) and `harness smoke` reports what the files offer. No param needs `harness describe`'s format parsers.

- A url without `::<pattern>`, or a pattern that matches nothing, raises with the zip's file counts by folder
  and extension (`it holds 400 files (the first is 'PRD_P025_D1_351.tiff'): '(top level)': 400 .tiff`).
- `image_column` (needed with a table): left out, or not a column, the error lists every column, with all its
  values and their rows when they are at most 12, the number of distinct values and three examples otherwise:

  ```
  params.image_column is needed, the name of the column that holds each image's file name without its extension
  (got None); the table has 121 rows and the columns 'case_id' (54 distinct, e.g. 'Patient_0', 'Patient_1',
  'Patient_2'), 'slide_id' (121 distinct, e.g. 'PRD_P000_A_335', 'PRD_P000_B_335', 'PRD_P000_C1_373'), 'label'
  (2 distinct: 'normal_tissue' (x53), 'tumor_tissue' (x68)). ...
  ```

  The image column is the one with as many distinct values as rows, whose values are member names without the
  extension. A column that names no chosen member raises `none of the 400 chosen members has a row: a row is
  found by the member's file name without folders and without its extension (the first is 'PRD_P025_D1_351', of
  'PRD_P025_D1_351.tiff')`, with the same list.
- `no_row` (needed where chosen members have no row): `387 of the 400 chosen members have no row in the table
  (PRD_P025_D1_356.tiff, ... and 379 more; 13 have one), and params.no_row says what becomes of them`.
  `leave_out` or `zero`; the same value on the pictures and their label.
- `duplicates`: `keep` (default) or `first`.
- `canvas` (needed): no directory states an image's height and width, so bind without it once, with the urls,
  `image_column`, `no_row` and `duplicates` already chosen. Open then **measures the array's images**, each
  member taken whole, and raises with them:

  ```
  params.canvas is needed, [height, width] of every plane: the images differ in size and an array has one shape.
  all 12 images of the array were measured (height x width; each member is taken whole for it, 164026111 bytes):
  heights 7034 to 16691 (median 10163), widths 1025 to 1046 (median 1045); the tallest is PRD_P028_E_360.tiff
  (16691x1045), the widest PRD_P026_B1_340.tiff (10343x1046); the smallest canvas that holds every measured
  image is [16691, 1046]. In plane order: PRD_P025_D1_351.tiff 8868x1025, PRD_P025_E_351.tiff 7034x1025, ...
  ```

  Where the array's members hold more than 512 MiB (the zip directories state their bytes), only the first and
  the largest members by bytes are measured, as many as 512 MiB hold, and the error says how many were not and
  how large those members are: they may be larger images, so the canvas is then a choice for most images, with
  `larger: empty`, or `larger: error` names the first that does not fit when its plane is read. The measured
  members stay in the job's cache. The same value on the pictures and their label.
- `larger`: `error` (default) or `empty`.
- `class_column` (makes the array the label) and `classes` (needed with it): the class names in id order, each
  once, at most 255. `classes` must name every value the column holds on the rows of the array's images; left
  out, or leaving one out, the error lists each such value with its rows (`column 'label' holds 2 distinct values
  on the 13 rows of this array's images, each with its rows: 'normal_tissue' (x9), 'tumor_tissue' (x4)`). A name
  no row has is allowed and keeps its id. The order is the binding's choice: the record's class order.

## TriCare OTLS prostate and esophagus (Zenodo 20052262)

Read from the zips' directories and the two tables while the snippet was written:

- `prostate_development_cohort_part_001..010.zip`: 3,993 deflated members at the top level, `<slide>_<level>.tiff`,
  33 depth levels of each of 121 biopsies, 67.2 GB. `prostate_development_cohort.csv` (4,929 bytes, CRLF):
  `case_id`, `slide_id`, `label`; 121 rows, one level of each biopsy, every one a member of a zip; 53
  `normal_tissue`, 68 `tumor_tissue`. The 121 labelled members are 2.06 GB (5.3 to 30.7 MB each).
- **Seven biopsies are in the zips twice**, under two slide names (`PRD_P025_D1` and `PRD_P025_D2`, and
  `P028_B`, `P030_C`, `P036_E`, `P037_C`, `P043_D`, `P044_B` 1 and 2): 197 pairs of members with one CRC-32 and
  size, some across two zips. Five pairs are labelled in both members, with the same class; `duplicates: first`
  leaves the second out (116 planes of the whole cohort).
- The members read (the 12 planes of the example): little-endian TIFF, one page, chunky RGB, LZW with horizontal
  predictor, two rows a strip, the directory at the end of the file, no resolution tags; white (255) around the
  tissue. Heights 7034 to 16691, widths 1025 to 1046.
- `esophagus_development_cohort_part_001_1, 001_2, 002..010, 011_1.zip`: 4,200 deflated `ESD_P001_B1-a_0224.tiff`
  of 56 slides, 110.8 GB (members up to 266 MB). `esophagus_development_cohort.csv` has the same columns and
  334 rows (270 normal, 64 tumor), up to 9 levels of a slide; 202 name a member of these zips (5.1 GB) and 132
  name images that are not on Zenodo (the record: part of the cohort is on Google Drive), which the snippet
  ignores as rows of images the urls do not choose. No esophagus member was read.
- The two `.7z` test cohorts are not zips and are not read by this snippet.

## Known limits

- The label says what class an image is, not where the tumor is in it: every pixel of an image has the same id,
  the white background around the tissue too.
- The planes are images in name order, not a volume: with `no_row: zero` the 33 levels of a biopsy follow each
  other as planes, sorted by name as text (level numbers of differing digit counts would not sort by depth), and
  the next biopsy follows without a gap. The z axis has no voxel size.
- Measuring for a canvas takes every member whole, up to 512 MiB a bind. On Zenodo that was 164 MB in 5 minutes
  for the example, read in 1 MiB pieces under the host's request limit; a set with more is measured in part.
- One request sequence per plane: a member of 10 to 30 MB is staged before any of it is read.
- Equal bytes are judged by CRC-32 and size as the zips' directories state them, not by reading the files.
- A row is matched by the file name without folders and without the extension, exactly; a cell that carries an
  extension matches nothing (that is `tiff-rgb-zip-csv-image-class-canvas-i1143`'s rule). A chosen name that
  occurs twice (two folders, two zips, two extensions) and has a row raises. Rows are never chosen by another
  column (a split).
- One table per array, comma separated with a header, one class per image from one column; at most 255
  classes. The table is read whole at open (refused over 256 MiB).
- A zip inside a zip and a 7z archive are not read; encrypted members raise.
- The example's files are deflated members holding LZW strips. Stored members, uncompressed and zlib files,
  other strip heights, tiled and planar files, files with resolution tags, grey files and non-TIFFs were
  exercised on synthetic zips over a local range server only.

## Example

`examples/zenodo-20052262-tricare-otls-prostate-esophagus.yaml`: the 12 labelled levels of
`prostate_development_cohort_part_005.zip` as raw 0 and their `label` as its semantic label. With
`MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

- `harness smoke`: ok; raw `[12, 3, 16691, 1046]`, label `[12, 16691, 1046]`; no errors; one warning, `label 0:
  dtype uint8 is not the record's ['unknown']`; 9,274,304 bytes fetched from an empty cache in 29 s: the zip's
  directory, the table and the first image.
- The same binding without `canvas`: the error above, 164,027,514 bytes in 5 minutes.
- **Three planes against the files**, with no code of this snippet: `PRD_P025_D1_351.tiff` (8868x1025, the
  record's sample), `PRD_P026_B1_340.tiff` (10343x1046, the widest) and `PRD_P028_E_360.tiff` (16691x1045, the
  tallest), decoded with `tifffile` alone and the table read with `csv.DictReader`. Every whole raw plane and
  label plane, a 256 x 256 box of each channel, and regions across the image's top and bottom edges, with a
  step, backwards and of one row equal the reference; the label is 1 (`normal_tissue`, each file's row) on the
  image's rectangle. A whole plane takes 0.1 to 0.2 s to decode, the box 12 to 17 ms, and `tifffile` never decodes
  the whole page for the snippet.
- `harness crop --n 4 --seed 1`: 4 crops of 4 in 21 s from the cache (1 candidate rejected for content), placed
  on the annotation. `harness verify` found one fault per crop, `crop.json has no licence`: the record block of
  the issue, all this test had of the record, carries no licence.
- The errors quoted above (a pattern that matches nothing, no `image_column`, a column that names no member, no
  `no_row`, no `canvas`, no `classes`) were raised on these files.
- On synthetic zips and tables over a local range server (24 tests through the harness loader): both arrays
  equal a reference built without the snippet, whole and on regions (ints, slices, steps, backward slices, numpy
  ints, empty ranges), with `IndexError` outside; rows found by stem across two zips, one with folders; rows of
  a zip the urls do not choose ignored; `no_row` leave_out and zero, and no table; open reads one image and a
  plane one member, once for both arrays; `duplicates: first`, with the refusal of two classes for one picture;
  two chosen members of one name; `larger` error and empty, at open and at read; the measuring of all images
  and of the largest where they are too many; strips of 2, 5 and all rows, LZW, zlib and uncompressed, tiled and
  planar files, in deflated and stored members; a file of another pixel size, a grey file, a file that is no
  TIFF; every error that offers choices.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
