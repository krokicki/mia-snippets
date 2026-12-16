# tiff-rgb-csv-indexed-points-krokicki-509

Reads a set of **single-page TIFF images**, one image per z plane (`z` is kept for a single image too), or the
**point tables written for them, one headerless CSV per image**, as a label on the grids of those images.
Written for the SEM micrographs and particle annotations of figshare 22126238 (`SEM/<stem>.tif`,
`Annotation/<stem>.csv`).

The array is either

- **images** (`read: images`, the default): `zcyx` for colour files (the samples of an RGB TIFF are `c` 0..2 =
  R, G, B), `zyx` for grey ones. Values and dtype are the file's own, nothing is rescaled or cropped; or
- **points** (`read: points`): `zyx`, `uint16`. A table is text, one point per line, three comma-separated
  fields `index,x,y`:

  ```
  1,716,467
  2,728.5,512.5
  GT,2
  ```

  `index` is the line's running number from 1, `x` the column and `y` the row of the point in the pixels of its
  image, as decimals. The last line may be `GT,<n>`, the number of points. The pixel that holds a point is set
  to the point's index, every other pixel is 0. This is a points table, not a mask: it says where each object's
  centre is, not which pixels the object covers, and 0 is "no point here", not "background".

## URLs

A plain file, a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>` or a glob over an
HTTP directory index `<dir url>/::<pattern>` (`fnmatch`; `*` also crosses `/`), expanded with `io.expand`. A
file whose name ends in `.tif` or `.tiff` is an image, one ending in `.csv` is a point table, and any other file
among the urls raises, naming it: anchor the globs (`…/SEM/*.tif`, `…/Annotation/*.csv`), so that scripts and
notes beside the images are not matched.

- **The planes of every array are its images**, in binding order and by member name within a glob. Tables may
  stand anywhere in the list; they never decide z.
- **Raw:** the image urls. Add the tables' urls only when images without a table are to be left out (below).
- **Label:** *the urls of its raw* plus the tables' urls, and `read: points`. Plane k is the table of image k,
  on the grid that image's own TIFF header gives (no pixel of the image is read).
- **Which table belongs to which image** is `pair_by`. Open fails when a table has no image, when two images or
  two tables have one key, and when an image has no table, unless `images_without_table` says to leave those out.

## An image without a table

It is **never read as an empty plane**. A missing file does not say "nothing here": in the deposit this was
written for, the images without a table are full of particles (see Tested on). So:

- by default such images raise at open, and the error counts and lists them;
- with `images_without_table: leave_out` they are left out of the array, **images and points alike**. Give the
  raw and its label the same urls (images and tables) and this param, and both have the same planes in the same
  order. The raw then reads the tables' names only, never their contents.

A table that exists and holds no point (empty, or only `GT,0`) is a plane without points: there the file says
so.

## Params, and how each is chosen

None of them needs `harness describe`: the errors of `harness smoke` say what the files hold.

- **`read`**: `points` for a label, nothing (or `images`) for a raw.
- **`pair_by`** (when the urls hold tables): `stem`, the default, pairs files of the same name without folders
  and extension (`SEM/1/1_001.tif`, `Annotation/1/1_001.csv`). `numbers` reads the whole numbers of each stem
  as numbers (`017` is 17) and pairs an image with the table whose numbers end with the image's: `1_17.tif`
  (1, 17) with `200_1_017.csv` (200, 1, 17). All images must hold the same count of numbers. Bind with the
  default first: when the names differ, its error shows three tables and three images that found no partner,
  which is enough to see the pattern. Then **look at one pair**: lay a table's points over its image.
- **`images_without_table`**: `leave_out`, see above. The error of a binding without it lists the images;
  the reason says what the deposit tells about them. Set although every image has a table, it raises.
- **`radius`** (points, default 0): also marks every pixel whose centre is within that many pixels of a point's
  pixel (a disc), for a consumer that needs more than one pixel per object. A pixel in reach of several points
  takes the nearest. The tables state no size, so a disc is a drawing aid, not the object's extent.
- **`count`**: the number of planes the array must have, after `images_without_table`; open fails on another
  number. Give raw and label the same.

## Placement

A point at `(x, y)` marks pixel `(row, column) = (floor(y), floor(x))`: x runs right and y down from the top
left corner, coordinates count from 0, and pixel `(i, j)` covers x in `[j, j + 1)` and y in `[i, i + 1)`, so
its centre is at `.5` (ImageJ's frame; most coordinates of the deposit are half numbers). A point with x or y
below 0, or at or beyond the image's width or height, raises: it means another frame or another image. Two
points in one pixel: the later line is kept.

## What is refused

- A TIFF with more than one page or series, or whose axes are not `YX`, `YXS` or `SYX` (planar samples).
- An image whose shape or dtype differs from the first image's, when its plane is read (`open_array` reads the
  first image's header only): bind the files of another shape as a second array.
- A table line that is not `index,x,y` with numbers (a header line too), an index that is not the line's
  running number, a `GT` line that is not the last or does not state the number of points, more than 65,535
  points in one table.

## Access, bytes, voxel size

- **Access** is `plane`. A stored member or a plain file is read by range, and an uncompressed TIFF whose
  strips follow one another then costs only the rows a region needs; a compressed, tiled or planar one is
  decoded whole. A deflated zip member is staged whole with `io.fetch`, once per dataset cache.
- A label plane reads its image's header to size itself. For a deflated member that stages the member; in a
  binding that also binds the images as raw it is a cache hit.
- **Voxel size** is `None`. A plain TIFF's resolution tags are a print size. The files this was written for do
  state a pixel size each (FEI tag `FEI_HELIOS`, `[Scan] PixelWidth` and `PixelHeight` in metres), but the
  images of one set are taken at several magnifications and an array has one voxel size, so none is reported;
  the values are listed below.

## Known limits

- `pair_by: numbers` is a rule about names. It refuses what is not one to one, but only looking at a pair shows
  that the table found is the right one.
- Ids restart in every plane, and a table's ids are its line numbers: nothing links a point to another image.
- Fields are split on commas; quoted fields, other separators and header lines are not read.
- Grey, compressed, tiled, planar and big-endian TIFFs, `radius`, a table without points and plain-file urls
  were run on synthetic files only; the deposit's files are all of one kind (below).

## Tested on

`figshare-22126238-gt-biosensor-nanoparticles-om-sem` (examples/): `Data available.zip`
(`https://ndownloader.figshare.com/files/39596812`), 6,777 members. **Every one of the 2,215 SEM TIFFs and
2,197 CSVs was read**, the 2,197 bound planes through the snippet as raw and as label.

- **Images.** All are single-page RGB `uint8`, 1094 x 1536, uncompressed, one row per strip, deflated in the
  zip (so each is staged whole, about 1.7 MB of 5.06 MB). The three samples are equal in rows 0-1023 of
  all 2,215 images and differ only in the information bar below (rows 1024-1093, a coloured logo), which the
  array keeps as stored; the dataset's own `CropSEM.m` cuts those 70 rows.
- **Tables.** All 2,197 are ASCII with CRLF line ends, no header and no blank line; their 60,212 point lines
  all have three fields and an index equal to the running number. 2,080 end with `GT,<n>`, and n is the
  number of points in every one (the 117 without it are the 100 nm folders 1 and 2). A table holds 1 to 525
  points; none is empty. Coordinates are whole or half numbers (70% of the lines hold a `.5`), x from 0 to
  1535.5 and y from 0 to 1022.5: all inside the image, none in the information bar, and counted from 0.
- **Label planes.** The 2,197 planes hold 60,212 points on 60,186 marked pixels: 26 points repeat the
  coordinates of another point of their table (in 3 tables of the 100 nm set), share its pixel, and the later
  one is kept. No two points with different coordinates share a pixel. Every plane's largest id is its
  table's number of points.

  | set | images | tables | planes | points | marked pixels | pixel size stated by the TIFFs, nm (planes) |
  |---|---|---|---|---|---|---|
  | 50 nm | 120 | 120 | 120 | 2,900 | 2,900 | 1.35 (118), 2.7 (2) |
  | 200 nm | 251 | 251 | 251 | 4,893 | 4,893 | 2.7 (87), 3.37 (1), 4.5 (76), 5.4 (1), 6.74 (62), 8.99 (20), 13.49 (4) |
  | 300 nm | 230 | 230 | 230 | 9,107 | 9,107 | 2.7 (142), 4.5 (66), 6.74 (17), 8.99 (4), 13.49 (1) |
  | 100 nm | 1,614 | 1,596 | 1,596 | 43,312 | 43,286 | 1.35 (2), 2.25 (4), 2.7 (1318), 4.5 (210), 5.4 (2), 6.74 (60) |

- **Pairing.** `stem` pairs the 50 nm and 100 nm sets. In the 200 nm and 300 nm sets the SEM files are
  `1_<n>.tif` and the tables `<size>_1_<nnn>.csv`; `numbers` pairs them one to one (251 and 230; the 300 nm
  set has no 1, 6, 14 and 66 on either side).
- **Images without a table.** 18 of the 1,614 images of the 100 nm set: `1_037`, `1_038`, `4_115`, `5_001`,
  `5_162`, `5_223`, `6_110`, `7_044`, `7_115`, `7_132`, `7_170`, `7_171`, `8_001`, `8_002`, `8_043`, `8_123`,
  `8_126`, `8_209`. The deposit's `Dataset indexing.xlsx` lists 17 of them as multi-layer with more than 3
  particles (`5-001` is not in it), so they are unannotated, not empty, and the binding leaves them out of raw
  and label (1,596 planes each).
- **Frame.** Drawn on `50_1_003.tif`, `100 nm particles/SEM/1/1_001.tif` and `200 nm particles/SEM/1_17.tif`
  (with `200_1_017.csv`), every point sits on the centre of a particle. Mean grey value (sample 0, rows
  0-1023) at the marked pixels of all planes, against the same pixels moved 40 px up, down, left and right,
  mirrored in x, mirrored in y, x and y exchanged, and against the pixels of the table before in z (a wrong
  pairing):

  | set | at the points | moved 40 px | mirrored x / y | exchanged | table before | whole images |
  |---|---|---|---|---|---|---|
  | 50 nm | 99.3 | 85.5 to 87.7 | 79.3 / 82.8 | 80.9 | 74.4 | 64.1 |
  | 200 nm | 114.3 | 99.0 to 114.8 | 88.7 / 91.7 | 89.5 | 86.6 | 80.3 |
  | 300 nm | 99.3 | 87.6 to 97.1 | 86.1 / 86.5 | 85.4 | 86.2 | 76.1 |
  | 100 nm | 118.2 | 102.9 to 104.7 | 98.9 / 100.7 | 98.7 | 97.3 | 80.1 |

  The particles are brighter than the substrate; they lie in clusters, so a moved point often lands on a
  neighbour, while a mirrored, exchanged or wrongly paired one falls to the level of the image.
- **Harness.** `smoke` ok (7,790,370 bytes from an empty cache; warnings only: the record gives the labels'
  dtype as the CSV's float64, the label arrays are uint16). Reading every bound TIFF cost 3,696,551,948
  bytes, the tables about 4 MB more. `crop --n 4` made 4 crops with their points in
  `labels/unknown-nanoparticle-points.png` (7 and 11 points in two of them, none in the other two), and
  `preview` drew them; a point is one pixel, so it is hard to see in a preview.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
