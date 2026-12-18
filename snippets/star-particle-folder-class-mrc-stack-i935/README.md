# star-particle-folder-class-mrc-stack-i935

A label only: the class of every particle image of one MRC particle stack (`.mrcs`), where the class is not a
column of the STAR particle table but a **folder in a path that a column holds**. It is returned as `zyx` class ids
(uint8) on the grid of the stack. The stack's pixels are read by another snippet (`mrcs-star-selected-krokicki-144`
with the stack as its one url, or `mrc-http-3`); this snippet makes the label that pairs with it.

It was written for EMPIAR-13549, a benchmark of Cas9 complexes with DNA extensions of 2 to 14 bp. Each sample was
imaged on its own grid and the particles were then pooled, so the ground truth of a particle is the sample it came
from, and the deposit keeps that only in the paths:

    _rlnMicrographName   MotionCorr/job048/raw_movies/2bp/frames/FoilHole_..._EER.mrc
    _rlnImageName        42@Polish/job148/raw_movies/2bp/frames/FoilHole_..._EER_shiny.mrcs

`star-particle-class-mrc-stack-krokicki-119` reads a class that is a whole column value; it refuses these columns
(every micrograph is another value). This snippet reads the folder.

## What it reads

`urls` are two files, in either order, told apart by their first bytes:

- **the STAR table**: RELION's text format. `data_` blocks, `loop_`, one `_name` line per column (with or without
  the `#n` after the name), then one whitespace-separated row per particle (tabs or spaces; quoted values are
  read). The particle loop is the one loop with the column `_rlnImageName`; other blocks (`data_optics`) are passed
  over. A file with two such loops, or none, is refused with the loops it has.
- **the MRC stack**: only its 1024-byte header is read, for the shape and the pixel size. No pixel of it is read.

RELION writes `_rlnImageName` as `NNNN@path/of/stack.mrcs`: image NNNN, counted from 1, of that stack. That is the
only thing that pairs a row with pixels:

    slice z of the label  =  the row whose _rlnImageName is  <z + 1>@<this stack>
    its value             =  1 + the position in `classes` of the row's class folder

The class folder of a row is the one folder, in the row's path in the column `class_column`, whose whole name
matches `class_pattern`. The path is the column's value split at `/`; its last part, the file name, is not a
folder and is not looked at, and a leading `NNNN@` (when `class_column` is `_rlnImageName`) is passed over.

Every pixel of a slice holds that one id. A slice that no row names is 0: a table that a curation step thinned
names only some images of a stack (the table this was tested on names 27 of the 65 images of one stack). The label
has the stack's shape, and its pixel size on y and x (the header's cell over its sampling); z counts images and
has no size, as in `mrcs-star-selected-krokicki-144`.

Checked on the way, each with an error that says what was found:

- every row of the table, not only the bound stack's, must have exactly one folder that the pattern matches, and
  that folder must be in `classes`. So a binding that passes on one stack does not fail on the 2000th, and the ids
  mean the same in every stack;
- a row that names an image past the stack's last, or image 0, is refused: the bound file is not the stack the
  rows name;
- two rows that name one image with different classes are refused; with the same class they are one.

A filled slice, not a point, because what the table says about the shipped pixels is one fact per stack image
(`_rlnCoordinateX/Y` are positions on the micrograph a particle was cut from). So the label is a classification:
`segmentation_type: semantic`, a label key ending `-semantic`. `harness preview` draws label boundaries, and a
filled slice has none inside a crop: its overlay shows the raw alone, and the class is in
`labels/<label_key>.png`, one value over the whole crop.

## Params

None needs `harness describe` or a look into the file: left out or wrong, each raises an error that lists what the
table offers. Choose them in this order, one `harness smoke` each at most (the table is staged by the first).

- `class_column`: the column whose path holds the class folder, e.g. `_rlnMicrographName`. Left out or not a
  column, the error lists every column of the particle loop. Take the one the record's label names. Where two
  columns hold the same folder (`_rlnMicrographName` and `_rlnImageName` here), either gives the same label.
- `class_pattern`: a Python regular expression that the **whole name** of the class folder matches (`re.fullmatch`
  on each folder of the path), and of no other folder of a path. `[0-9]+bp` matches `2bp` and `14bp` and not
  `job048`, `raw_movies` or `frames`. Left out, the error lists the folder names at each level of the column's
  paths, counted from the start of the path, with their row counts:

      folder level 1: 'MotionCorr' (395560 rows); folder level 2: 'job048' (197780 rows), 'job049' (197780 rows);
      folder level 3: 'raw_movies' (395560 rows); folder level 4: '2bp' (197780 rows), '14bp' (197780 rows);
      folder level 5: 'frames' (395560 rows)

  The level that holds the record's classes is the one to write a pattern for. A pattern that matches no folder
  of some row's path (the error names those folder paths and their rows), or two different folders of one path,
  is refused with the same list. A column whose values are not paths says so there (`rows whose value has no
  folder`).
- `classes`: the folder names the pattern matches, in class id order (id = position, from 1; at most 255), each
  as the paths write it. The table gives no order: take the record's (its `classes` list). It must hold every
  name the pattern finds **in the whole table**; left out or lacking one, the error lists the names found with
  their row counts. It **may hold more**: classes of the dataset that this table has no row of. A dataset's
  tables are subsets of each other (here one of 2 and 14 bp only, one of 2, 8 and 14 bp, one of all thirteen),
  and one full list gives a class the same id with each of them. A name that the pattern itself does not match
  is refused, since no folder found could ever be it: that catches a misspelt class.
- `stack` (optional): the stack's path as `_rlnImageName` writes it after the `@`. By default the stack is the one
  path in the table that the MRC url's path **ends with**, folder by folder
  (`.../particle_stacks/Polish/job148/raw_movies/2bp/frames/x_shiny.mrcs` ends with
  `Polish/job148/raw_movies/2bp/frames/x_shiny.mrcs`). The file name alone is not enough: in EMPIAR-13549 the
  same file names exist under `Polish/job148/` and `Polish/job188/`, two polishing jobs with different particles,
  and a table of one job bound to a stack of the other would paint the wrong images without an error. Set
  `stack` only when the error asks: the download does not keep the table's folders, or the file was renamed. The
  error lists the table's stacks that have the url's file name, or, when none has, the table's stacks.

## Cost

The table has no index, so finding the rows of one stack means reading all of it. It is staged whole with
`io.fetch` (once per dataset cache: a second label of the same table, or a later job on the same cache, costs no
bytes) and read line by line. Kept are the bound stack's rows and two tallies, rows per stack and rows per folder
path of the class column, so memory grows with the number of stacks and folders, not of rows; the pattern is
matched once per folder path, not once per row. A class column with more than 200,000 different folder paths is
refused where the 200,001st is seen. On the 484 MB, 395,560 row table it was tested on, an open took 2 to 3 s
once the table was staged; every row is checked for its column count and its `NNNN@stack` form on the way. Reads
cost no bytes (`access: plane`).

The dataset's largest table is 3.3 GB: it fits a 5 GB job once, and is staged for all stacks bound to it. A
binding has one label entry per stack, each with the table's url and that stack's url; each entry reads the staged
table again (those seconds). The snippet takes no glob.

## Known limits

- One-line rows only: STAR's multi-line `;` text fields and `save_` frames, which RELION does not write, are not
  parsed.
- `_rlnImageName` must be `NNNN@stack`. A table of single images without the `NNNN@` is refused with the value it
  found.
- The class is a whole folder name. A class that is part of a file name, or part of a folder name
  (`sample_2bp_grid3`), is not read: the class would be the whole folder name, each different one a class.
- Paths are compared as text with `/` between folders; a percent-encoded url is not decoded (use `stack`).
- 255 classes at most.
- MRC headers of modes 0, 1, 2, 6, 12 with axis order 1 2 3.
- The class is all that is read of a row. Coordinates, poses, defocus and the other columns are not returned.

## Tested on

`empiar-13549-cas9-cryoem-heterogeneity-benchmark` (EMPIAR-13549):
`particle_stacks/job149_run_data_filtered_deepclassposes_214only_equalsize.star` (484,393,859 B, 395,560 particle
rows of 11,974 stacks; 197,780 rows under `2bp` and 197,780 under `14bp`, in `_rlnMicrographName` and in
`_rlnImageName` alike) with two stacks of `Polish/job148/raw_movies/`:

- `2bp/frames/FoilHole_10900853_Data_10900032_10900034_20230511_171134_EER_shiny.mrcs` (65 x 256 x 256): id 1 on
  the 27 images the table names, 0 on the other 38;
- `14bp/frames/FoilHole_11952057_Data_11949253_11949255_20230513_040115_EER_shiny.mrcs` (106 x 256 x 256): id 13
  on the 30 images the table names, 0 on the other 76.

The ids of both labels were compared, slice by slice, with the table's rows for those stacks picked out
independently (`grep` of the stack's file name, `awk` on the image number and the fourth folder of
`_rlnMicrographName`). The same-named stack under `Polish/job188/` is refused with this table.
