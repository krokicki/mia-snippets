# csv-image-class-png-zip-glob-i948

Reads the **per-image class column of a CSV table** as a label over the **PNG members of a zip**: plane `k` of
the label is filled with the class of the image that is plane `k`.

It is for a classification set kept as two files:

| file | what it is | read by |
|---|---|---|
| a zip of small image patches, one PNG per patch (`<folder>/1.png` …) | the images | `jpeg-png-zip-rgb-glob`, `glob: <folder>/*.png`, `zcyx` |
| a CSV with one row per patch: a column with the patch's file name, a column with its class as text | the annotation: a class per image | this snippet, `zyx` `uint8` |

No catalog snippet turned a text column of a table into a label on a zip's images: the class tables read so
far are a RELION STAR table over an MRC stack, an HDF5 vector beside an HDF5 stack
(`hdf5-patch-class-vector-i740`, whose way of painting a class over its whole patch this snippet follows), and
tables of points or boxes at pixel coordinates. A class table has no coordinates in the image: in the example's
table `coordinateX`/`coordinateY` are positions in the slide the patch was cut from, and are not read.

## What it reads

- **URLs.** Two, in either order: the table, a url whose path ends `.csv` (a plain URL or a zip member
  `<zip url>::<member>.csv`; a query string and Zenodo's trailing `/content` are left out of that test), and the
  zip that holds the images (any other url: a plain URL, or `<outer zip url>::<inner zip>` for a zip in a zip).
  It is the url the paired raw is bound with. No glob urls: the images are chosen by `params.glob`.
- **Planes.** The members of the zip that are no folder and match `glob` (`fnmatch`, `*` also crosses `/`),
  sorted by name as strings: `1.png`, `10.png`, `100.png`, … This is how `jpeg-png-zip-rgb-glob` chooses and
  orders its planes (the same expression over the same `namelist()`), so plane `k` of the label is plane `k` of
  the raw bound with the same zip and glob. The order of the table's rows plays no part.
- **Rows.** The table is comma separated with a header line (UTF-8, a BOM accepted, quoted cells as Python's
  `csv` reads them); header names and cells lose the blanks around them; empty lines are passed over; a row with
  another number of fields than the header raises with its line. A row belongs to the member whose **file name
  without folders** equals the row's cell in `image_column` (`1.png` for `Train_Set/1.png`), exactly, the
  extension included.
- **The two must be the same set of images**, checked when the array is opened:
  - a member the glob matches that has no row raises (`2 members have no row: …`);
  - a row whose image is no member raises (`1 rows have no member: '31.png' (line 2)`);
  - an image named by two rows raises with both lines: the snippet does not choose between them;
  - two matched members with one file name (a glob that crosses folders) raise.

  Each of these errors gives the counts on both sides, examples, and the table's columns with their values.
- **Values.** `uint8`. Every pixel of plane `k` is the 1-based position in `classes` of the row's cell in
  `class_column`: with `classes: [AMF, NMF]`, an `AMF` image is all 1 and an `NMF` image all 2. **0 does not
  occur**: every image has a class. `classes` must be exactly the column's values (below).
- **Shape.** `zyx`: z the images, y and x the height and width in the **PNG header of the first member** (its
  IHDR chunk; the start of that member is inflated, nothing is decoded). The other members' headers are not
  read: `jpeg-png-zip-rgb-glob` raises at `read` on a member whose size differs from the first, so a set of
  mixed sizes fails on the raw's side when such a plane is read.
- **When, and how much.** `open_array` fetches the table whole (`io.fetch`; 1.1 MB in the example), reads the
  zip's directory through `io.open` (the zip's tail by range; a zip that cannot be read by range is staged whole,
  as the raw's snippet does) and the 1 MiB block that holds the first member's start. Those blocks are the ones
  the raw's snippet reads for the same zip, cached once. `read` touches no file: it indexes the class ids with
  the region's z and repeats each over the y and x asked for. Any int, slice, step and direction is read; an
  index outside the array raises `IndexError`.
- **Access.** `chunk`: a box costs what it holds.
- **Voxel size.** `None`: a class table has none, and a PNG's pHYs is a print size.

## Params

All four are needed, and each is chosen from this snippet's own errors, with no other tool: leave one out (or
get it wrong) and `harness smoke` reports what the files offer.

- `glob`: the pattern the paired raw is bound with. Left out, or matching nothing, the error lists the zip's
  folders with their files by extension:

  ```
  params.glob is needed, a member name pattern such as 'images/*.png' (got None); the zip holds 11937 files:
  MIDOG25_Binary_Classification_Train_Set/*.png (x11937). params.glob is the pattern that the paired raw's
  snippet (jpeg-png-zip-rgb-glob) is bound with
  ```

- `image_column` and `class_column`: left out, or not a column of the table, the error lists every column: all
  its values with their rows when they are at most 12, the number of distinct values and three examples
  otherwise. On the example's table:

  ```
  params.image_column is needed, the name of the column that holds each image's file name (got None); the table
  has 11937 rows and the columns 'image_id' (11937 distinct, e.g. '1.png', '2.png', '3.png'), 'filename' (475
  distinct, e.g. '201.tiff', '202.tiff', '203.tiff'), 'coordinateX' (5618 distinct, …), 'coordinateY' (4666
  distinct, …), 'Tumor' (7 distinct: 'canine cutaneous mast cell tumor' (x2327), …), 'Scanner' (5 distinct: '3D
  Histech' (x6100), 'Aperio CS2' (x3015), 'Hamamatsu S360' (x582), 'Hamamatsu XR' (x1789), 'Hamammatsu XR'
  (x451)), 'Origin' (4 distinct: …), 'Species' (2 distinct: 'Canine' (x8427), 'Human' (x3510)), 'expert1' (2
  distinct: 'AMF' (x1487), 'NMF' (x10450)), 'expert2' (2 distinct: 'AMF' (x2416), 'NMF' (x9521)), 'expert3' (3
  distinct: '' (x7127), 'AMF' (x1026), 'NMF' (x3784)), 'majority' (2 distinct: 'AMF' (x1748), 'NMF' (x10189)).
  params.image_column is the one that holds each image's file name, params.class_column the one that holds its
  class
  ```

  The image column is the one with as many distinct values as the table has rows and file names as values; a
  wrong one is refused (`filename` above, the source slide: `names 447 images more than once: '201.tiff' (x18:
  lines 2, 3, 4 and 15 more), …`, and a column of other names fails the check against the members). The class
  column is one with few values. Where several columns could be the label (three annotators and their consensus here),
  the list cannot say which: that is the record's or the dataset's description to say, and the binding's
  `reasons` give the source.
- `classes`: the values of `class_column` in class id order, each once (text, or whole numbers for a column of
  codes; at most 255). It must be exactly what the column holds. Left out:

  ```
  params.classes is needed, the values of column 'majority' in class id order (id = position, from 1; each once,
  at most 255; got None); column 'majority' holds 2 distinct values, each with its rows: 'AMF' (x1748), 'NMF'
  (x10189). Name exactly these, in the order the record lists its classes
  ```

  A list that differs is refused with the same counts and both differences (`in the column and not named:
  ['NMF']`, `named and on no row: ['XMF']`): a row whose value is not a class would have no id, an empty cell
  included (`expert3` above cannot be bound, 7,127 of its cells are empty), and a class that no row has is not
  confirmed by the file. The order is the binding's choice, since a table of text has none: take the record's
  class order and say so in `reasons`, with the counts.

## MIDOG25_Atypical_Classification_Train_Set (Zenodo 16044804)

- `MIDOG25_Atypical_Classification_Train_Set.zip` (426,110,589 bytes): 11,937 members, all
  `MIDOG25_Binary_Classification_Train_Set/<n>.png`, n = 1 … 11937 without gaps, deflated. The first in plane
  order, `1.png`, is 128 x 128 by its header; the raw's snippet reads `[11937, 3, 128, 128]` `uint8`.
- `MIDOG25_Atypical_Classification_Train_Set.csv` (1,113,793 bytes, LF line ends, no BOM): a header and 11,937
  rows, columns `image_id, filename, coordinateX, coordinateY, Tumor, Scanner, Origin, Species, expert1, expert2,
  expert3, majority`. `image_id` is `1.png` … `11937.png`, each once, in numeric order (the planes are in string
  order, so row 2 is plane 1,112, not plane 1).
- `majority`: `AMF` 1,748 rows, `NMF` 10,189, nothing else. The example binds `classes: [AMF, NMF]`, the
  record's order: **1 = atypical mitotic figure, 2 = normal mitotic figure**.
- `majority` is read as stored. It is not always the vote of the three expert columns: `expert3` is empty on
  7,127 rows, all of them rows where `expert1` and `expert2` agree and `majority` is their value; on the 4,810
  rows with three votes `majority` is the value two or three of them give, except on 49 rows (for example 25
  rows `AMF, AMF, NMF` with `majority` `NMF`). The table does not say why; the record says to use `majority`.
- `coordinateX`, `coordinateY` and `filename` place the patch in its source slide (`201.tiff` …); they say
  nothing about a position inside the 128 x 128 patch and are not read.

## Known limits

- The label says what class an image is, not where the figure is in it: every pixel of a plane has the same
  id. `harness describe --binding` therefore measures `fraction_nonzero` 1.0 and one id in one component on
  every plane, and the `labelled` filter of a stage passes every image.
- PNG members only: the height and width come from a PNG header. A zip of JPEGs (which the raw's snippet also
  reads) raises `… is not a PNG`.
- One header is read. A member of another size than the first is found by the raw's snippet when that plane is
  read, not by this one.
- One zip and one table per array, the table comma separated with a header. No `numbers` selection as the raw's
  snippet has, so a set bound as one array per image size is not followed.
- The table and the glob's members must be the same set. A table that also covers images elsewhere (a test
  set in another zip), or images without a row, raise; nothing is left out silently and no image gets 0.
- One class per image from one column. Several columns are not combined (no vote is taken), and an empty cell
  is a value like any other, which `classes` cannot name.
- A row is matched by file name without folders, exactly. A table that names images without their extension,
  or by path, raises with examples of both sides.
- At most 255 classes (`uint8`). The table is read whole at open (refused over 256 MiB).

## Example

`examples/zenodo-16044804-midog2025-atypical-mitosis.yaml`: the 11,937 patches as raw 0 through
`jpeg-png-zip-rgb-glob`, the `majority` column as their semantic label through this snippet. With
`MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

- `harness smoke`: ok; raw `[11937, 3, 128, 128]`, label `[11937, 128, 128]`; no errors; one warning, `label 0:
  dtype uint8 is not the record's ['unknown']` (the record had not read the label); 4,648,254 bytes fetched
  from an empty cache (the table, the zip's directory and the 1 MiB block with `1.png`), all of them by
  opening the label alone as well. Zenodo's rate limit makes that take two to three minutes.
- **The whole label against the table**, read here with Python's `csv.DictReader` and no snippet code: the
  11,937 values of `read({"y": 0, "x": 0})` equal `{AMF: 1, NMF: 2}[majority]` of the rows taken in the order
  of `sorted(image_id)`, 1,748 planes of 1 and 10,189 of 2; plane 0 is `1.png` (NMF, 2), plane 1 `10.png` (NMF,
  2), plane 2 `100.png` (AMF, 1), plane 11936 `9999.png` (NMF, 2). `read` fetched nothing.
- `harness describe --binding`, 5 planes (z 1193, 3581, 5968, 8355, 10743): `fraction_nonzero` 1.0 and one id
  on each, ids 2, 2, 2, 2, 1, the classes of `11071.png`, `2478.png`, `4626.png`, `6775.png` (NMF) and
  `8924.png` (AMF) in the table; label `uint8`, `access: chunk`, `voxel_size_nm` null.
- `harness crop --n 4 --seed 1`: 4 crops (planes 724, 8299, 8106, 9559; a 128 x 128 raw is cropped whole), no
  content or label rejection. Checked without snippet code: each plane's member by the zip's sorted listing
  (`1065.png`, `6724.png`, `6550.png`, `7859.png`) fetched and decoded, and the crop's `raw.png` is that
  member's channel under the crop's stretch to within rounding; each label PNG holds the one value 2, and
  `majority` of the four rows is NMF. `harness verify` found one fault per crop, `crop.json has no licence`:
  the record block of the issue, all this test had of the record, carries no `license`.
- The errors of params that do not fit, on these files: no `glob`, a glob that matches nothing, no
  `image_column`, `image_column: filename`, no `classes`, `classes: [AMF]`, `classes: [AMF, NMF, XMF]`,
  `class_column: expert3` (its empty cells are not named) and a glob over a part of the folder (`…/1*.png`:
  3,049 members, `8888 rows have no member`) each raise with what the files hold, as quoted above.
- On synthetic zips and tables over a local range server (26 tests, loaded through the harness loader): the
  label equals the reference on 440 regions (ints, slices, steps, backward slices, numpy ints, empty ranges)
  and raises `IndexError` outside; its planes are in the order of `jpeg-png-zip-rgb-glob` over the same zip
  (plane by plane against the raw's pixels, the zip written in numeric order and the table in reverse);
  stored and deflated members; a BOM, blank lines, quoted cells, columns in another order; the table as a zip
  member and under a `/content` url; the image zip inside another zip, stored and deflated; classes as numbers; and every refusal above (a member without a row, a
  row without a member, an image with two rows, two members with one file name, a table named without the
  extension, a ragged row, a table that is not UTF-8, urls that are two tables or no zip, JPEG members).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
