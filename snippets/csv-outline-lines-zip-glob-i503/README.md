# csv-outline-lines-zip-glob-i503

A label only. Reads object outlines that are kept **one per line in a headerless CSV beside each image** of a
zip, and fills them on the image's grid: one z plane per image, `uint16`, a pixel holding the number of its
object's line in its file and 0 where there is no object.

```
MiDeSeC/test images/19860-18-102.bmp      the image (1024 x 1024)
MiDeSeC/test images/19860-18-102.jpg      the same field with the outlines drawn into it
MiDeSeC/test images/19860-18-102.csv      4 lines, each padded to 138 fields:

789,89,787,90,785,91, ... ,795,89,789,89,,,,,,,,,,,,,,,,,,,,,,
420,753,418,754,417,754, ... ,420,753,,,,,,,,,,,,,,
```

A CSV has no header row. Each line is one object: its outline as `x1,y1,x2,y2,...`, in pixels of the image, x to
the right and y down. The lines of a file are padded with empty fields to the length of its longest line.

No catalog snippet read this: `tiff-csv-contours` and `tiff-rows-csv-contours` want a header and one row per
vertex beside a TIFF, `jpeg-nlm-gt-txt-zip-glob-krokicki-55` wants `GT/<stem>.txt` with a count line and
`id,class,comment,shape,n_points` before the coordinates.

## urls and the one param

- `urls`: the zip that holds the images and the CSV files (a plain url, or `<outer zip>::<inner zip>` for a zip
  inside a zip; an outer glob over several inner zips is expanded). The pattern for the files inside it does
  not go in the url.
- `glob` (always needed): an `fnmatch` pattern over the zip's member names that matches the **images**, e.g.
  `Ankara university datasets/MiDeSeC/train images/*.bmp`. Every match is one z plane, sorted by member name.
  The CSV of `<folder>/<stem>.<ext>` is `<folder>/<stem>.csv` (the last extension replaced, so
  `6368.23.1a4.2.bmp` has `6368.23.1a4.2.csv`).

**How `glob` is chosen.** It is the glob of the raw array the label pairs with, so that both have the same
planes in the same order: `params.glob` of `jpeg-zip-glob`, or the part after `::` of a member glob url of
`jpeg-bmp-tiles-glob`. Both sort the matching member names as this snippet does. Leave `glob` out, or give one
that matches nothing, and the error lists what the zip offers: every folder that holds a `<stem>.csv` beside a
file of the same stem, as a glob with its file count, e.g.

```
'Ankara university datasets/MiDeSeC/test images/*.bmp': 15, '.../test images/*.jpg': 15,
'Ankara university datasets/MiDeSeC/train images/*.bmp': 35, '.../train images/*.jpg': 35
```

Nothing here needs `harness describe`.

## The array

- `zyx`, one plane per image; `yx` when the glob matches a single image.
- `uint16`. A pixel inside an outline holds the **1-based number of that outline's line in its CSV file**; 0 is
  background. Ids restart in every plane. Bind it as `segmentation_type: instance`.
- The grid is the size in the first image's header (a JPEG's frame header, a BMP's info header); no pixel is
  decoded. When a plane is read, its own image's header is read too and must give the same size.
- `access: plane`: a plane costs its image's header and its CSV file, and `read` fills only the outlines that
  reach into the region it is asked for.
- `voxel_size_nm: None`: neither the CSV nor the image headers state a pixel size.

**Coordinates.** `0,0` is the top left corner of the top left pixel, so pixel (row r, column c) covers
x in [c, c + 1) and y in [r, r + 1), and a coordinate may be as large as the image's width or height (the
tested files reach 0 and 1024 on a 1024 grid). A pixel belongs to an outline when its centre
(c + 0.5, r + 0.5) lies inside it (nonzero winding; a centre exactly on a left or top edge is inside, on a right
or bottom edge outside). Coordinates may be fractional (2.6 % of the tested numbers are, e.g. `778.5`).

## What it does with the cases a file can hold

- **An image without a CSV**: `open_array` raises and names the images. A missing file is not a statement
  that the image holds no object, so no empty plane is made up for it; narrow `glob` to the annotated images.
- **A CSV that is empty**, or holds only blank lines or lines of padding: the plane is all 0. The file exists,
  so the image was annotated and has no object.
- **A blank line or a line of padding only** between other lines draws nothing and keeps its number: an id is
  always the line's number in the file, counting every line.
- **A line that is a single point** (or two points, or points on one straight line: anything that encloses no
  area): `read` raises and names the file and line. Filling it would mark no pixel and the object would vanish
  from the label unseen; this snippet draws outlines and passes no object over. A dataset that marks some
  objects with a point needs a reader that says how large a point is.
- **An outline that is not closed** (its last point is not its first) is closed by a straight line from the
  last point to the first. In the tested files every outline repeats its first point at the end.
- **Outlines that overlap**: the larger is filled first and the smaller over it, so an object lying inside
  another stays visible (equal areas: the later line on top). No two outlines overlap in the tested files.
- **Anything that is not such a line** raises at `read` with the file, the line number and the reason: a field
  that is not a number (a header row, a name, an empty field between two numbers), an odd count of numbers, a
  number that is not finite, a coordinate outside the image (below 0, or above its width or height).
- More than 65535 lines in one file raise (`uint16`).
- `glob` matching the CSV files themselves, or a file that is neither a JPEG nor a BMP, raises: the image
  gives the grid.

## Tested on

`figshare-29525111-ankara-nusec-mitosec-breast-he`, the MiDeSeC part: 50 H&E fields of 1024 x 1024 (35 train,
15 test) in one zip, each as `<stem>.bmp`, `<stem>.jpg` and `<stem>.csv`, 163 mitoses in all (2 to 7 per image).

**The JPEGs are not the clean images.** Every one of the 50 `.jpg` files has the outlines of its CSV drawn into
it as a red line about 2 pixels wide, and a yellow frame around the image; the `.bmp` of the same stem is the
same field without either (uncompressed 24-bit, 1024 x 1024). Measured on all 50 pairs: 13269 of the 13286 CSV
vertices lie on a red pixel of the JPEG (the other 17 are within 6 pixels of the image border, where the frame
is), and 17 on a red pixel of the BMP (red tissue).
So the example binding takes the **BMPs** as raw (`jpeg-bmp-tiles-glob`), not the JPEGs the record lists: a raw
with its ground truth drawn in is of no use for training or evaluation. The record's note that the BMPs are
undocumented near-duplicates of the JPEGs has it the wrong way round. The snippet itself reads the label for
either glob, and the planes are identical (checked).

What was checked on the data, all 50 files of both folders:

- Every CSV: CRLF lines, no header, 90 to 432 fields per line, of which 54 to 432 are numbers (an even count
  on every line, 27 to 216 points) and the rest trailing padding; no empty field between numbers; every outline
  closed (first point = last); x and y from 0 to 1024. No empty CSV and no image without a CSV.
- The ids of every plane are exactly 1..n for the n lines of its CSV, and each id is one connected component
  (`harness describe --binding` on 5 planes of each array: 2 to 5 ids, `max_components` 1, 0.1 to 0.7 % of the
  pixels nonzero).
- Every plane equals a second, separately written fill (per-pixel even-odd ray crossing, in plain Python) on all
  213035 labelled pixels; 0 differ.
- The fill against the outline **as the authors drew it**, the drawn line being what the JPEG adds to the BMP
  (the image border left out, where the frame is): all 38481 pixels that the JPEG makes clearly redder lie
  within 2 pixels of the label's edge, and all 19021 edge pixels of the label lie within 2 pixels of a pixel
  the JPEG changes. So `x,y` is the order, y runs down, and the lines are on the image's grid. The drawn line is
  centred on the CSV numbers taken as pixel corners: over the 157 outlines clear of the border its centroid is
  0.02 to 0.10 pixels from the outline's (mean and median, x and y), not the 0.5 it would be if the numbers
  were pixel centres.
- Reads of sub-regions (int and slice indices, steps of 2, -1 and -3, an empty z range) equal the same slices of
  the whole array.
- `19860-18-102.csv` (4 lines of 138 fields) and `14673-21-1.csv` (2 lines of 202 fields), the two the issue
  names, are among them.
- `harness smoke` on the example binding: raw `[75, 3, 1024, 1024]`, `[25, 3, 1024, 1024]`,
  `[35, 3, 1024, 1024]`, `[15, 3, 1024, 1024]`; labels `[75, 1024, 1024]`, `[25, 1024, 1024]`,
  `[35, 1024, 1024]`, `[15, 1024, 1024]`; no errors. Two warnings, `label 2` and `label 3: dtype uint16 is not
  the record's ['float32', 'int64']`: the record gives `int64` for the CSV's table of coordinates, and the
  label is the raster drawn from it. `harness crop --n 4` on the two MiDeSeC arrays alone made 4 crops, none
  rejected.
- The cases the real files do not hold (an empty CSV, blank lines, a single point, two points, a straight
  line, an odd count, a header row, an inner empty field, a coordinate outside the image, an image of another
  size, an image without a CSV, a top-down BMP, a JPEG grid) were run on zips made for the purpose.

Cost: the label of the test folder costs about 2 MB to open and read one patch (the zip's directory, and one
1 MiB block each for an image header and a CSV).

## Limits

- One CSV per image, beside it, with the image's stem. A deposit that keeps all outlines in one table, or in
  another folder, is not read.
- Outlines only, one per line, comma-separated; no class column (every object is of the one class the binding's
  label key names), no holes, no header.
- The images must be JPEG or BMP (told by the first bytes, not the name): their headers give the grid.
- An outline smaller than a pixel that encloses no pixel centre draws nothing, although it has an area.
- Ids are line numbers within one file, so they are unique per plane and not across planes.
- The fill is the annotator's outline, which in the tested set is drawn loosely around each mitotic figure.
