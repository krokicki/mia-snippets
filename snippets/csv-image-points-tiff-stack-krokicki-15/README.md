# csv-image-points-tiff-stack-krokicki-15

A label only. Reads the **class points that one CSV table gives for a whole set of TIFF z-stacks** and marks
those of one stack on that stack's grid, as `zyx` class ids. Written for the Allen `cardio-classifier-brightfield`
deposit: 18 fields of view, each a `<ImageName>_gfp.tif` and a `<ImageName>_brf.tif` (50 x 1736 x 1776, uint16),
and one `manifest.csv` with 3,489 points for all of them:

```
,Xcoord,Ycoord,Label,Zcoord,ImageName
0,1023,1418,C0_diffuse_other,11,5500000118_63x_20190618_Capture1-Capture2-C2[144]Montage-6
```

The label is a points table, not a mask: it says where an annotator clicked and which class the pattern there
has, not which pixels the pattern covers.

## Urls

Two, in either order, told apart by their first bytes: the CSV table and the TIFF stack whose points are wanted.
Plain URLs or zip members (`<zip url>::<member>`); a file that cannot be read by range is staged whole. Of the
TIFF only the header is read, for the grid (about 1 MiB of a 308 MB stack); its pixels never are. The stack's raw
is bound with a TIFF reader such as `tiff-zip-member-4`.

## The array

- **Axes** `zyx`, shape (pages, height, width) of the TIFF, which must be one grey stack (tifffile axes `ZYX`,
  `QYX` or `IYX`: the letters `tiff-zip-member-4` reads as z). `uint8` (`uint16` from 256 classes). Voxel size
  `None`: the table states none. Access `plane`: a plane costs nothing once the table is read, at open.
- **Which rows.** Those whose `ImageName` the TIFF's file name starts with, percent-decoded and followed by `_`,
  `.` or nothing (`...B4%5B144%5DMontage-5_gfp.tif` takes the rows of `...B4[144]Montage-5`, and so does its
  `_brf.tif`; `Montage-1` is not taken for `Montage-10`). `params.image` names them for a TIFF named otherwise.
- **Where.** A point marks pixel (row `Ycoord`, column `Xcoord`), counted from 0 at the top-left corner. The
  coordinates must be whole numbers inside the TIFF's width and height; anything else raises, naming the line.
- **Values.** The pixel holds the point's class id, the 1-based position of its `Label` in `params.classes`;
  every other pixel is 0, which means "no point here", not "background" (bind as `semantic`). Of two rows in
  one pixel the later is kept.
- **z.** The table gives a point no plane. Its `Zcoord` is the number of the image in the annotated set: one
  value for all points of an image, 0 to 17 over the 18 images in the order of their sorted names, so the
  annotators saw one 2D picture per stack. The snippet checks that the image's rows have one `Zcoord` and raises
  otherwise (a table that gives a plane point by point is another format). A point is therefore marked on
  **every plane of the array**, and `z_first` / `z_last` say which run of the stack's pages the array is. Bind
  the run on which the annotated structure is in focus, and give the raw the same run: on the other pages the
  mark would lie on blur or camera noise.

## Params, and how each is chosen

No param needs `harness describe`: a wrong or missing one raises an error that lists what the table offers.

- `classes` (required): the table's `Label` values in id order. Bind any list (`[x]`) and the error lists the
  table's Labels with their row counts; order them as the record's classes. The list is one for the whole
  table, so ids mean the same on every stack: a Label anywhere in the table that is not listed raises, a listed
  class without rows marks nothing.
- `image` (optional): the `ImageName` whose rows are placed, only for a TIFF whose name does not start with it.
  A value that is not in the table, or a TIFF name that fits none, raises with the table's ImageName values and
  their row counts.
- `z_first`, `z_last` (optional, 0-based pages, both included): the run of pages that forms the array, as in
  `tiff-zip-member-4`. Not stated by any file: it is measured on the raw (below). Without them the array is
  the whole stack. A run outside the stack's pages raises with the number of pages.
- `radius` (optional, default 0): also mark every pixel whose centre is within that many pixels of a point's
  pixel (a disc; a pixel in reach of several points takes the nearest, and between points equally near the
  choice is fixed but arbitrary). The table states no size, so a disc is a drawing aid.

## Known limits

- Only this table layout: the columns `Xcoord`, `Ycoord`, `Label`, `ImageName` by name (and `Zcoord`, checked),
  other columns ignored, whole-pixel coordinates. A table in micrometres or fractions is refused by the checks
  above only when its values fall outside the image or are not whole.
- The in-focus run is the binding's statement, not the file's. The snippet cannot know it and does not look at
  pixels; without `z_first`/`z_last` the points are on all pages, most of them out of focus in this deposit.
- One stack per array. The other stacks of a table are further arrays, each with its own TIFF url and run.
- The label can be placed on a stack of other pixels than the annotators saw (here the bright-field stack of
  the same field): the snippet takes the grid from whichever TIFF it is given.
- The table is read whole at open (326 kB here) and its rows kept in memory.

## Tested on

`allen-cardio-classifier-actn2-hipsc-cm-3d-points` (examples/), `https://allencell.s3.amazonaws.com/aics/cardio-classifier-brightfield/`.

- **Every stack opens.** The label was opened for all 36 TIFFs (18 `_gfp`, 18 `_brf`; each exists under
  `<ImageName>` percent-encoded plus the suffix, each 50 x 1736 x 1776 `QYX` uint16) and compared with a
  placement made independently from the CSV: identical on pages 0, 27 and 49 and on a sub-region. 3,489 rows give
  3,484 marked pixels (five pixels hold two rows of one class). Ids: 1 `C0_diffuse_other` 594, 2 `C1_fibers` 727,
  3 `C2_disorganized_puncta` 688, 4 `C3_organized_puncta` 906, 5 `C4_organized_z_disks` 569.
- **Frame.** `Xcoord` reaches 1762, more than the 1736 rows, so it is the column. On every one of the 18 GFP
  stacks, the mean ACTN2-mEGFP signal at the points (5 x 5 pixels each, on the page where it is highest) is 1.75
  to 3.30 times the page's mean, 1.45 to 2.83 times the best of the same points transposed, mirrored in x, in y
  or in both, and 1.27 to 2.46 times the best of the points moved 40 px left, right, up or down. Drawn on page
  27 of the sample stack, the 126 `C4_organized_z_disks` points run along the striated myofibrils.
- **z.** `Zcoord` is constant per image and equals the image's rank among the sorted names (0 to 17). The page
  where the signal at the points peaks is unrelated to it: page 27 for the sample stack (`Zcoord` 0, whose page
  0 is camera noise, mean 120 at the points against 1,480 on page 27) and between 6 and 35 over the 18 stacks.
- **In-focus runs**, for binding the other stacks: the pages on which the mean GFP at the image's points, above
  its lowest page, is at least half that of its best page (all 50 pages read for the sample stack; for the others
  every second page and every page within 9 of the peak):

  | ImageName (plate, montage) | points | peak page | z_first..z_last |
  |---|---|---|---|
  | 5500000101 B4 Montage-5 (the sample) | 126 | 27 | 25..30 |
  | 5500000101 B4 Montage-6 | 50 | 24 | 22..26 |
  | 5500000102 C2 Montage-13 | 487 | 23 | 20..27 |
  | 5500000102 C2 Montage-24 | 202 | 21 | 19..23 |
  | 5500000105 C2 Montage-3 | 258 | 30 | 27..32 |
  | 5500000105 C2 Montage-4 | 371 | 32 | 30..34 |
  | 5500000115 C2 Montage-12 | 94 | 18 | 15..21 |
  | 5500000115 C2 Montage-8 | 53 | 17 | 15..19 |
  | 5500000116 B5 Montage-1 | 429 | 20 | 17..23 |
  | 5500000116 B5 Montage-6 | 221 | 16 | 14..18 |
  | 5500000118 C2 Montage-17 | 165 | 33 | 31..35 |
  | 5500000118 C2 Montage-6 | 199 | 35 | 33..37 |
  | 5500000124 B2 Montage-10 | 100 | 17 | 15..19 |
  | 5500000124 B2 Montage-3 | 132 | 19 | 17..21 |
  | 5500000124 B2 Montage-5 | 53 | 17 | 15..19 |
  | 5500000127 B2 Montage-10 | 193 | 6 | 3..8 |
  | 5500000127 B2 Montage-11 | 153 | 8 | 5..10 |
  | 5500000127 B2 Montage-3 | 203 | 8 | 5..11 |

- **Harness.** `smoke` ok from an empty cache (warnings only: the record gives the label no dtype). `crop --n 4`
  made 4 crops for each of five seeds, of the GFP and of the bright-field raw, with the points in
  `labels/manual_gt-sarcomere_organization-points.png` (0 to 16 marked pixels a crop, value 5); `preview` drew
  them. `verify` reports only `crop.json has no licence`: the Record block of the issue has no licence field.
- **Synthetic files** over the harness's local range server (12 tests, not part of this directory since a
  snippet PR adds nothing outside it): any region against the whole array (ints, slices, steps, reversed), both
  url orders, both suffixes, `image`, the z run, `radius`, more than 255 classes, a table without `Zcoord` or
  index column (BOM, CRLF, blank line), deflated and stored zip members, header-only reading of the TIFF, and
  every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
