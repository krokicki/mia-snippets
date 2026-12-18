# csv-zxy-class-points-tiff-shaped-i827

A label only. It reads one table of 3D points, a CSV with the header `,z,x,y,class_code`, and marks each row as a
point on the grid of the multi-page TIFF stack the points annotate. The array is `zyx` with the stack's shape; a
voxel holding a point holds that row's number, every other voxel is 0.

Written for the crowdsourced virus particle tables of BioImage Archive S-BIAD1243
(`s-biad1243-reovirus-cryoet-crowdsourced-points`): a cryo-electron tomogram of reovirus-infected cells, deposited
as several crops, and the aggregated points of two Zooniverse classifier workflows
(`3D_Virus_Classifier_CrowdsourcedWorkflow_Aggregated.csv`, 848 rows, and `2D_...`, 1064 rows) that
`Main_Anno_File_list.tsv` assigns to the crop `Original_Tomogram_ROI_16_144_450_1900_450_1900.tif`.

- **URLs.** Exactly two, in either order: the table and the stack. What a url is is read from its first four
  bytes, not from its name: the one that starts as a TIFF is the stack, the other the table. One url, three urls,
  two tables or two TIFFs raise, with how each url starts. **Bind the stack with the url the raw is bound with.**
  A second table of the same stack is a second label, not a third url: the two classifier tables of this deposit
  mark largely the same particles, and one array of both would mark them twice.
- **The stack.** One plain multi-page TIFF that tifffile wrote with a shaped description
  (`{"shape": [128, 1450, 1450]}`): the file `tiff-shaped-pages-i676` reads for the raw. The grid is taken as
  that snippet takes it, so the label has the raw's shape: z is the first number of the stated shape, rows and
  columns are page 0's. Only the first IFD and its description are read (one block at the start of the file); no
  IFD is walked, no pixel read and nothing staged. A TIFF without a shaped description, one that states another
  number of dimensions or axes that do not start with z, or colour pages raise, with what the file says.
- **The table.** Text, comma-separated, lines ending in LF or CRLF (this deposit's end in CRLF), a UTF-8 byte
  order mark allowed, empty lines skipped. The first line names exactly five columns: an unnamed one (the row
  index pandas writes), `z`, `x`, `y` and `class_code`, **placed by name**, in any order. Every value of every row
  must be a whole number. Any other header, a row with another number of fields, a fraction, a row index that
  occurs twice or a table without rows raises, with the url and the line. A fraction is not rounded: which voxel
  it means would be a guess.
- **Where a row is marked.** At plane `z` and, as `x_is` says, at row `y`, column `x` (`x_is: column`) or at row
  `x`, column `y` (`x_is: row`), all counted from 0: `z` is the page of the stack, a row counts from the first
  stored row of the page, a column from its first column. A row outside the grid raises, naming how many there
  are, the first of them and the grid: the table is then not in this stack's voxel frame.
- **Values.** The voxel of a row holds the row's 1-based number among the table's data rows. The index column is
  **not** the value: it counts from 0, which is the background of a label image. It is read and checked (whole
  numbers, none twice); in both tables of this deposit it runs 0..n-1 without gaps, so id k is the row with
  index k - 1. Two rows at one voxel (neither table has such a pair) mark it once, with the lower number.
- **`x_is`** (must be set): `column` or `row`. The table names its coordinates `z`, `x`, `y` and says no more, and
  both readings are in use: x across the image, or `z, x, y` as the indices of an array, plane, row, column. On a
  square grid both fit, so nothing but the pixels or the deposit's own account decides it; a default would be a
  guess that paints every particle in the wrong place without an error. **For this deposit it is `row`**
  (measured, see below), against what the letters suggest.
- **`class_codes`** (must be set). The tables have a `class_code` column whose meaning nothing in them or in the
  study record states (values 0, 1, 2 and 5). This snippet gives it no meaning. Every row is painted as one
  object with its own id whatever its code, no class is assigned, and the binding lists the values it has seen
  and takes for objects of the label's kind: `class_codes: [0, 1, 2, 5]`. The list must be exactly the set of
  values the table holds. Without the param, with a table holding a value that is not listed, or with a listed
  value the table does not hold, `open_array` raises and lists the table's values with their row counts
  (`class_code 0 (214 rows), 1 (22 rows), 2 (74 rows), 5 (538 rows)`). A value is never dropped, renamed or
  turned into a class.
- **`radius`** (optional, default 0). With `radius: r` every voxel within r voxels of a row's voxel is marked
  with that row's number too: a ball 2r + 1 voxels across, cut at the volume's faces. A voxel in reach of
  several rows takes the nearest, and the lower number of two equally near; each voxel is decided on its own, so
  a region reads as the same voxels of the whole array. The table gives a position and no size, so a ball is a
  mark the binding chooses, not the particle's extent, and it is measured in voxels. The binding's `reasons` must
  say why.
- **Shape, dtype, voxel size.** `zyx`, the stack's (planes, rows, columns). `uint16` up to 65535 rows, `uint32`
  from 65536. `voxel_size_nm` is `None`: the table states none, and neither does a shaped description (the raw
  snippet reports none either).
- **Access and cost.** `plane`, and a read costs no bytes. `open_array` reads the first four bytes of each url,
  the table whole (18 bytes a row) and the stack's first IFD, all through `io.open`: 1,063,913 bytes for the
  3D table and this stack from an empty cache (the table's 15,337 and one 1 MiB block of the TIFF), and only the
  table when the raw was opened before in the same job. `read` paints the region it is asked for from the rows
  held in memory and keeps nothing; the whole array (128 x 1450 x 1450) is painted in 1.4 s. A file that cannot
  be read by range (`NeedsFetch`) is staged whole with `io.fetch`.
- **Requests that fail in transit.** `ftp.ebi.ac.uk` answered two header reads of the match with
  `ProxyError: 502 Bad Gateway`. Each of this snippet's reads is tried again when it fails in transit (a
  transport or proxy error, a timeout, a 5xx, 429 or 408 answer, a body of the wrong length), 8 times over
  three minutes, on top of what `io` does itself; an error that stays is a `TransitFailure` naming the url. Any
  other error (the byte cap, a host that is not allowed, a 404) is raised at once.

## How the params are chosen

- `x_is` and `class_codes`: bind the two urls without params and read the error. It names both params and
  lists what the files offer: the table's rows, the ranges of z, x and y, the values of `class_code` with their
  row counts, the stack's planes, rows and columns, and how many rows fall outside the grid under each reading
  of x. Where only one reading fits the grid, that is the one. Where both fit, as here, take it from the
  deposit's account of its coordinates or measure it on the pixels as below; do not take `column` because the
  column is called x. Name the `class_codes` when the record, the paper or the pixels say that the rows of every
  code are objects of the label's kind; if some are not, this snippet is the wrong reader for the table.
- `radius`: leave it out unless a consumer needs more than the point's voxel. Nothing in the files chooses it.

None of them needs `harness describe`.

## How the placement was checked

The deposit does not say which of x and y is the column, that the three count from 0, or that the tables are in
the frame of the crop the file list names. It was measured on the crop's pixels (the file staged whole, 128 x
1450 x 1450 float32 rescaled to [0, 1], mean 0.526, sd 0.196). A reovirus particle in this tomogram is a dark
ring some 20 to 30 voxels across. The measure is the mean of the raw over the rows' 61 x 61 windows, centred on
the marked voxels, and of that mean patch the annulus 9 to 15 voxels from the centre minus the annulus 18 to 27
voxels out, in sd of the volume: negative where the marks sit in dark rings, zero where they sit anywhere.

| reading | 3D table (835 of 848 rows, those 30 voxels inside a plane) | 2D table (1044 of 1064) |
|---|---|---|
| **x the row, y the column** | **-0.385** | **-0.330** |
| x the column, y the row | +0.002 | +0.001 |
| random voxels, as many (20 draws) | -0.008 to +0.010 | -0.004 to +0.009 |
| either reading, rows or columns mirrored | -0.007 to +0.009 | -0.003 to +0.013 |

- **x is the row.** The ring is there with x as the row and absent with x as the column, where the mean patch is
  as flat as that of random voxels (sd over its pixels 0.040 against 0.148; random 0.040 to 0.041), and as
  either reading mirrored in the rows or in the columns. (Mirrored in z, x as the row keeps a fifth of its ring,
  -0.083 and -0.067: a particle is as deep as it is wide, so a point near the middle planes stays inside its
  particle.) A plane drawn with both readings shows the same by eye (plane 38, 34 rows of the 3D table): circles
  about the marks lie on the ring-shaped particles with x as the row and between them with x as the column.
- **z is a plane of this crop, counted from 0.** With x as the row, the measure by plane offset from the
  table's z (3D table): -0.284 at -8, -0.355 at -4, -0.378 at -2, -0.384 at -1, **-0.385 at 0**, -0.383 at +1,
  -0.377 at +2, -0.358 at +4, -0.297 at +8; the 2D table the same way (-0.329, **-0.330**, -0.328 at -1, 0, +1).
  Strongest at the table's own plane and falling equally on both sides: the points are at the particles' middle
  planes. The crop is planes 16 to 144 of the full tomogram by its name; the tables' z (13 to 98) is already in
  the crop's frame.
- **x and y count from 0.** The centre of the mean ring (the shift that makes the mean patch most nearly
  radial, searched in steps of 0.25 voxel) lies +0.5 voxel in the row and -0.25 in the column from the marked
  voxel for the 3D table, +0.25 and -0.5 for the 2D table: within half a voxel, not a voxel off.
- **Every class code is particles.** The same measure per code, averaged over the five planes about each row,
  3D table / 2D table, against 20 draws of as many random voxels:

  | class_code | rows 3D / 2D | ring, 3D | ring, 2D | random, 3D | what the mean patch shows |
  |---|---|---|---|---|---|
  | 0 | 214 / 202 | -0.443 | -0.434 | -0.015 to +0.015 | a dark ring 12 to 21 voxels out, bright inside |
  | 1 | 22 / 82 | -0.446 | -0.502 | -0.038 to +0.085 | a dark ring 9 to 18 voxels out |
  | 2 | 74 / 100 | -0.173 | -0.232 | -0.029 to +0.035 | a faint dark ring 9 to 15 voxels out |
  | 5 | 538 / 680 | -0.383 | -0.286 | -0.009 to +0.010 | a dark ring 6 to 12 voxels out |

  With x as the column every code is flat (-0.034 to +0.014). The codes plainly sort particles by appearance
  (ring size and filling), which is what a classifier workflow of virus particles does, but what each stands for
  is not in the deposit and is not asserted here. Code 2 is the weakest, five to ten times the spread of random
  voxels: a reviewer who learns that it means "not a particle" should not bind this table with this snippet.

A table of another deposit with the same header may be written x across, count from 1 or lie in another frame.
The snippet reads it as the binding says, without error unless a row falls outside the grid. Check the placement
as above before binding one.

## Known limits

- **One table, one stack, one header.** No globs, no series of single-page TIFFs
  (`csv-zyx-points-tiff-series-krokicki-102` reads tables `id,x,y,z,label` on such a series), no ImageJ stack
  (`imagej-points-csv-tiff-stack-i322` reads ImageJ's `X`, `Y`, `Slice` tables on one). A table without
  `class_code` is refused.
- **`VirusPicker_Locations.csv` of this deposit is refused**, as it should be: 90,708 unaggregated volunteer
  clicks, header `,z,x,y`, fractional x and y up to 1999.5 and 2000.0 and z 29 to 139, which is not the 128 x
  1450 x 1450 crop's frame although the file list names that crop as its source image; the deposit does not
  document the frame. The snippet refuses it at its header (`the table's header line is ',z,x,y'`); it would
  refuse it again for its fractions, and for the rows outside the grid.
- **A table of another crop is refused only when a row falls outside the grid.** The 3D table on
  `Original_Tomogram_ROI_0_139_523_1035_405_917.tif` (512 x 512 planes) raises with 730 of 848 rows outside; a
  crop as large as the right one would take the points without error, in the wrong places. Nothing in a table
  names its stack: the binding pairs them by the deposit's file list.
- **Points, not particles.** A row is one voxel of 269 million; without `radius` it is hard to see in a preview,
  and a crop has a handful of labelled pixels at most (the particles' middle planes; the planes above and below
  a particle's point are 0 although the particle is there). 0 means "no aggregated point here", not "no virus".
- **Two readings of x cannot be told apart by the snippet** on a square grid; `x_is` is the binding's statement.
- The ids are the table's row numbers; another table of the same particles (the 2D workflow's) numbers them
  differently.
- The table is held in memory as three int64 arrays; a table over 16 MiB raises.
- Only the first IFD of the stack is read: a file with fewer pages than its description states is not noticed
  here (the raw snippet counts them when it reads).

## Example

`examples/s-biad1243-reovirus-cryoet-crowdsourced-points.yaml`: the crop as raw (`tiff-shaped-pages-i676`) and
the 3D classifier table on it as `unknown-virus_particle-points`, with `x_is: row` and
`class_codes: [0, 1, 2, 5]`. The 2D table opens with the same params; it is not bound because it would take the
same label key, which a raw takes once.

`harness smoke` passes: raw and label both `[128, 1450, 1450]`, one warning (`label 0: dtype uint16 is not the
record's ['float64', 'int64']`, expected: the record gives the tables' own dtypes, and the painted numbers are
uint16), no errors. From an empty cache it fetched 935,348,173 bytes in six minutes: the raw staged whole by its
own snippet (934,284,260; its pages are deflated), one 1 MiB block for the TIFF's header and the table's 15,337.
With the raw already in the cache it fetched the table alone.

Through `read`, on the real files: both tables open as `zyx` `uint16` `(128, 1450, 1450)`; the whole array has
848 (3D) and 1064 (2D) nonzero voxels with the ids 1..848 and 1..1064, and row n of the table is id n at
`[z, x, y]` for every row; a box of 16 x 256 x 256 equals the same voxels of the whole array; with `radius: 12`
that box holds 34 balls where it held 14 points.

`harness crop --n 4` made four crops (three unlabelled draws rejected on the way) and `harness verify` passes
them 4 of 4 once the record carries a licence (the issue's record block has none, so `verify` reports
`crop.json has no licence` with it and nothing else); `harness preview` shows the point in the middle of a
ring-shaped particle.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
