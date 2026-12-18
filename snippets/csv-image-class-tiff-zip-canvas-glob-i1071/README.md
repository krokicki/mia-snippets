# csv-image-class-tiff-zip-canvas-glob-i1071

Reads the **per-image class column of a CSV table** as a label over **TIFFs of differing height and width that
are members of a zip**, on the canvas planes of `tiff-grey-lut-zip-canvas-glob-i493`: plane `k` holds the class
of image `k` on the pixels image `k` occupies, and 0 around them.

It is for a classification set kept as two files:

| file | what it is | read by |
|---|---|---|
| a zip of single-plane TIFFs, one per image, not all of one size (`images/<name>.tif`) | the images | `tiff-grey-lut-zip-canvas-glob-i493`, `glob: images/*.tif`, `zyx`, each image in the centre of a canvas |
| a CSV with one row per image: a column with the image's file name, a column with its class as text | the annotation: a class per image | this snippet, `zyx` `uint8` |

`csv-image-class-png-zip-glob-i948` reads such a table over PNG members that all have one size, and fills
whole planes. Here the images differ in size, so the raw's planes are padded, and the label has to follow the
raw's canvas: an image's class goes on the image's rectangle only.

## What it reads

- **URLs.** The table, the one url whose path ends `.csv` (a plain URL or a zip member `<zip url>::<member>.csv`;
  a query string and Zenodo's trailing `/content` are left out of that test), and the zip that holds the images:
  every other url, exactly as the paired raw is bound (a plain `<zip url>`, `<outer zip url>::<inner zip>` for a
  zip in a zip, an outer glob `<outer zip url>::*/images.zip` expanded with `io.expand`; several zips are one
  set). The urls may come in any order. The images are chosen by `params.glob`, not by a `::<glob>` on the url.
- **Planes.** As the raw's snippet makes them, by the same code: the members of each zip that are no folder and
  match `glob` (`fnmatch`, `*` also crosses `/`), ordered by key, digit runs comparing as numbers
  (`Mollusk (9)` before `Mollusk (10)`). The key is the base name without its extension, or what the capture
  groups of `key` hold in the base name. Two files with one key raise. So plane `k` of the label is plane `k` of
  the raw bound with the same urls, `glob` and `key`. The order of the table's rows plays no part.
- **Canvas.** `[height, width]` of every plane. Without `canvas` it is the largest height and the largest width
  among the matched images, read from every image's header at open: what the raw's snippet measures. With
  `canvas` it is the binding's, the one the raw is bound with.
- **Values.** `uint8`. Image `k`, of `h x w`, occupies rows `(H - h) // 2` to `+ h` and columns `(W - w) // 2`
  to `+ w` of its plane, where the raw's snippet puts its pixels. Every pixel of that rectangle is the 1-based
  position in `classes` of the class of the image's row: with `classes: [Echinoderm, Bryozoan, ...]` an
  Echinoderm image is 1 and a Bryozoan image 2. The rest of the plane is **0: the fill is no image and has no
  class**. Inside an image 0 does not occur, every image has a class.
- **Rows.** The table is comma separated with a header line (UTF-8, a BOM accepted, quoted cells as Python's
  `csv` reads them); header names and cells lose the blanks around them; empty lines are passed over; a row with
  another number of fields than the header raises with its line. A row belongs to the member whose **file name
  without folders, extension included,** equals the row's cell in `image_column` (`Mollusk (28).tif` for
  `images/Mollusk (28).tif`), exactly: blanks and brackets inside a name are part of it. `key` orders the planes
  only and plays no part in finding a row.
- **The table and the members must be the same set of images**, checked when the array is opened:
  - a member the glob matches that has no row raises (`1 members have no row: '…::images/Mollusk (28).tif'`);
  - a row whose image is no member raises (`1 rows have no member: 'Mollusk (99).tif' (line 9)`);
  - an image named by two rows raises with both lines: the snippet does not choose between them;
  - a class value that `classes` does not name raises with the value, its rows and its first line.

  Each error gives the counts on both sides, up to 10 names, and the table's columns with their values.
- **What is read of an image.** Its height and width only: ImageLength and ImageWidth of the first IFD of the
  TIFF (classic or BigTIFF, either byte order). The member is inflated from its start to the end of that IFD and
  no further, so a few hundred bytes where the IFD follows the header (as ImageJ and `tifffile` write it) and the
  whole member where the IFD follows the pixels. No pixel is decoded, and `tifffile` is not used. A member that
  is no TIFF (a macOS `._` sidecar) raises with its first bytes.
- **When, and how much.** `open_array` fetches the table whole (`io.fetch`) and reads each zip's directory
  through `io.open` (a zip that cannot be read by range is staged whole).
  - *Canvas measured:* every image's header is read at open. As in the raw's snippet, and by the same rule, a
    zip whose matched members are half of it or more (by compressed size) is taken whole with `io.fetch` first:
    the raw's snippet has staged that file when it measured, so the label asks the server for nothing more, and
    alone it is one download where range reads would be a request for nearly every 1 MiB block. `read` then
    touches no file. `access` is `chunk`.
  - *Canvas given:* only the first image's header is read at open; plane `k` reads image `k`'s header the first
    time it is asked for (kept afterwards). An image larger than the canvas raises there, naming the file;
    nothing is cropped. `access` is `plane`.

  Any int, slice, step and direction is read; an index outside the array raises `IndexError`.
- **Voxel size.** `None`: a class table has none, and the raw's snippet states none either.

The opened array also has `classes`, the names in id order, for a test or a debugging round.

## Params

`glob`, `image_column`, `class_column` and `classes` are needed, and each is chosen from this snippet's own
errors with no other tool: leave one out (or get it wrong) and `harness smoke` reports what the files offer. No
param needs `harness describe`'s format parsers.

- `glob`: the pattern the paired raw is bound with. Left out, or matching nothing, the error lists the zip's
  file counts by folder and extension:

  ```
  params.glob is needed, a member name pattern such as 'images/*.tif' (got None); <zip url>: it holds 229 files:
  'images/': 229 .tif. params.glob is the pattern that the paired raw's snippet
  (tiff-grey-lut-zip-canvas-glob-i493) is bound with
  ```

- `image_column` and `class_column`: left out, or not a column of the table, the error lists every column: all
  its values with their rows when they are at most 12, the number of distinct values and three examples
  otherwise. On the example's table:

  ```
  params.image_column is needed, the name of the column that holds each image's file name (got None); the table
  has 229 rows and the columns 'nombre_foto' (229 distinct, e.g. 'Echinoderm047.tif', 'Echinoderm048.tif',
  'Echinoderm019.tif'), 'clase' (5 distinct: 'Bryozoan' (x48), 'Echinoderm' (x50), 'Foraminifera' (x41),
  'Mollusk' (x44), 'Red algae' (x46)), 'set' (2 distinct: 'train' (x183), 'valid' (x46)). params.image_column is
  the one that holds each image's file name, params.class_column the one that holds its class
  ```

  The image column is the one with as many distinct values as the table has rows and file names as values; a
  wrong one fails the check against the members. The class column is one with few values. Where several
  columns have few values (`clase` and `set` here), the list cannot say which is the label: that is the record's
  to say, and the binding's `reasons` give the source.
- `classes`: the class names in class id order, each once (text, or whole numbers for a column of codes; at most
  255). It must name **every value the column holds**. Left out:

  ```
  params.classes is needed, the values of column 'clase' in class id order (id = position, from 1; each once, at
  most 255; got None); column 'clase' holds 5 distinct values, each with its rows: 'Bryozoan' (x48), 'Echinoderm'
  (x50), 'Foraminifera' (x41), 'Mollusk' (x44), 'Red algae' (x46). Name every one of these, in the order the
  record lists its classes
  ```

  A list that leaves a value out is refused (`leaves out 1 of the values of the class column: 'Foraminifera'
  (x41, first on line 78)`), an empty cell included: a row whose value is not a class would have no id. A name
  that **no row has is allowed** and keeps its id; this differs from `csv-image-class-png-zip-glob-i948`, which
  refuses it. It lets two tables (a training set and a test set that lacks a class) be bound with one list and
  the same ids. The price: a misspelt name is only caught because the column's real value is then left out. The
  order is the binding's choice, since a table of text has none: take the record's class order and say so in
  `reasons`, with the counts.
- `key` (optional): the `key` the paired raw is bound with, if it has one. A name it does not match raises, and
  so do two files with one key.
- `canvas` (optional): the `canvas` the paired raw is bound with, if it has one. Leave it out when the raw has
  none: both snippets then measure the same canvas from the same headers. A raw with `canvas` and a label
  without (or the reverse) can differ in shape, which `harness smoke` reports as an error.

## Bioclast Classification in AFM Images (Zenodo 15689363)

- `images.zip` (63,174,364 bytes): 229 deflated members `images/<name>.tif` and the folder entry `images/`.
  Names are `<Class><NNN>.tif` or `<Class> (<N>).tif`, with blanks and brackets (`Mollusk (28).tif`,
  `Red algae032.tif`, `Bryozoan (20).tif`). Every file is a single-page uint16 grey TIFF, uncompressed, with its
  IFD at byte 8: 140 big-endian ImageJ files and 89 little-endian files without ImageJ metadata.
- Sizes (height x width): 508x508 (90 files), 509x508 (14), 510x508 (14), 508x507 (11), 507x507 (3), 1020x1020
  (22), 1017x1019 (22), 1020x1019 (17), 1015x1015 (16), 1017x1017 (12), 1018x1016 (7), 1017x1014 (1). The canvas
  is 1020 x 1020; a 508x508 image fills 24.8% of its plane.
- `split0.csv` to `split4.csv` (7,892 bytes each, LF line ends, no BOM): a header `nombre_foto,clase,set` and
  229 rows. `nombre_foto` is the member's file name, each once; the 229 names are the zip's 229 base names.
  `clase`: Echinoderm 50, Bryozoan 48, Red algae 46, Mollusk 44, Foraminifera 41, and it is the start of the file
  name on every row. `set` is `train` or `valid`. The five tables hold the same images with the same class and
  differ only in `set` (five folds), which this snippet does not read: each gives the same label. The example
  binds `split0.csv`.
- The example binds `classes: [Echinoderm, Bryozoan, Red algae, Mollusk, Foraminifera]`, the record's order:
  **1 = Echinoderm, 2 = Bryozoan, 3 = Red algae, 4 = Mollusk, 5 = Foraminifera**, 0 = fill.

## Known limits

- The label says what class an image is, not where a grain is in it: every pixel of an image has the same id.
  `harness describe --binding` measures one id in one component on every plane.
- The rectangle is the image's height and width in the centre of the canvas. It is the image's place only on
  the planes of `tiff-grey-lut-zip-canvas-glob-i493` (or a snippet that centres the same way); this snippet
  reads one array and cannot see how its raw is bound. `harness smoke` compares the shapes, not the placing.
- Whether a file is one the raw's snippet reads (one page, grey, 8 or 16 bits) is not checked here: only the
  first IFD's height and width are read. A file the raw refuses still has a rectangle in the label.
- The table and the glob's members must be the same set. A table that also covers images elsewhere, or images
  without a row, raise; nothing is left out silently. There is no selection of rows by another column (the
  `set` of the example), since the raw's snippet cannot select the same images.
- One zip set and one table per array, the table comma separated with a header, one class per image from one
  column. An empty cell is a value like any other, which `classes` cannot name.
- A row is matched by file name without folders, exactly. A table that names images without their extension,
  or by path, raises with examples of both sides.
- At most 255 classes (`uint8`). The table is read whole at open (refused over 256 MiB).
- Measuring takes a zip whole when the images are half of it or more (63 MB in the example), also when only the
  label is opened; with `canvas` given the label reads the zip's directory and one header at open.
- TIFF members only; PNG or JPEG members raise `is not a TIFF`.
- The example is deflated members holding uncompressed classic TIFFs with the IFD at byte 8. BigTIFF, an IFD
  after the pixels, compressed and tiled TIFFs, stored members, nested zips, several zips, `key` and `canvas`
  were exercised on synthetic zips over a local range server only.

## Example

`examples/zenodo-15689363-bioclast-afm-classification.yaml`: the 229 images as raw 0 through
`tiff-grey-lut-zip-canvas-glob-i493`, the `clase` column of `split0.csv` as their semantic label through this
snippet. With `MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

- `harness smoke`: ok; raw `[229, 1020, 1020]`, label `[229, 1020, 1020]`; no errors; one warning, `label 0:
  dtype uint8 is not the record's ['unknown']` (the record had not read the label); 63,442,060 bytes fetched from
  an empty cache in 1 min 36 s: the zip, taken whole by the raw's snippet, its directory and the table. Opening
  the label alone from an empty cache costs the same 63,442,060 bytes (measured over a local range server), so
  in the smoke the label added only the table's 7,892.
- **The whole label against the files**, read with `tifffile` and `csv.DictReader` and no code of this snippet,
  from copies of the zip and the tables behind a local range server: for each of the five tables, all 229 planes
  equal the class id of the image's row on the centred `h x w` rectangle and 0 elsewhere, in the plane order of
  the raw's snippet (opened beside it, member by member); 50, 48, 46, 44 and 41 planes of ids 1 to 5. On every
  eighth plane the raw's nonzero pixels lie inside the label's rectangle and reach to within 3 pixels of each of
  its sides (the images hold real 0 pixels, so not all of them are nonzero). With `canvas: [1020, 1020]` three
  planes read by region equal the measured label.
- `harness describe --binding`, 5 planes (z 22, 68, 114, 160, 206): one id in one component on each, ids 2, 1,
  5, 4, 3; `fraction_nonzero` 1.0, 0.248, 0.996, 0.999, 0.248. By the zip's listing and the table those planes
  are `Bryozoan (23).tif` (1020x1020), `Echinoderm021.tif` (508x508), `Foraminifera (17).tif` (1017x1019),
  `Mollusk (22).tif` (1020x1019) and `Red algae024.tif` (508x508), whose classes have those ids and whose areas
  are those fractions of 1020 x 1020. Label `uint8`, `access: chunk`, `voxel_size_nm` null.
- `harness crop --n 4 --seed 1`: 4 crops of 4, none rejected, all on plane 11. Checked without snippet code:
  plane 11 by the zip's listing is `images/Bryozoan (12).tif` (1015x1015, `clase` Bryozoan); each label PNG
  equals the rectangle of id 2 cut at the crop's box (three boxes inside the image hold only 2; the box at
  y 35, x 1 holds 2 and a column of 256 fill pixels of 0, x 1 being left of the image, which starts at column
  2), and each `raw.png` is the member's pixels under the crop's stretch to within rounding. `harness verify`
  found one fault per crop, `crop.json has no licence`: the record block of the issue, all this test had of the
  record, carries no licence.
- The errors of params that do not fit, on these files: no `glob`, no `image_column`, no `classes`, a class left
  out, `class_column: set` and a glob over a part of the folder (`images/Mollusk*.tif`: 44 members, `185 rows
  have no member`) each raise with what the files hold, as quoted above.
- On synthetic zips and tables over a local range server (11 tests, loaded through the harness loader, the raw's
  snippet opened beside the label): the label equals the reference on 648 regions (ints, slices, steps, backward
  slices, numpy ints, empty ranges) and raises `IndexError` outside; its nonzero pixels are the raw's on every
  plane for deflated and stored members, little- and big-endian classic TIFF and BigTIFF, zlib-compressed, tiled
  and ImageJ files, hand-written TIFFs whose IFD follows the pixels, names with blanks and brackets, a `key`, a
  given `canvas`, two zips, a zip inside a stored and inside a deflated zip, and an outer glob; the table as a
  zip member, under a `/content` url, with a BOM, CRLF and blank lines; and every refusal above (a member
  without a row, a row without a member, an image with two rows, a class not named, a table named without the
  extension, a ragged row, a table that is not UTF-8, urls without a table or without a zip, members that are
  no TIFF or are cut short, an image larger than a given canvas).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
