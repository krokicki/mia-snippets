# mrcs-star-selected-krokicki-144

Reads **one MRC image stack** (`.mrcs`) of 2D class averages, and reads the **category saved for each image** in a
STAR table beside it as a label on the stack's grid. Written for EMPIAR-10812, the training set of RELION's
`class_ranker`: 233 job folders, each one 2D classification run with

```
<job>/run_classes.mrcs        float32, 20 to 400 class averages of 46 to 500 pixels square
<job>/backup_selection.star   one _rlnSelected value per class average, written by relion_display
```

```

# version 30001

data_

loop_ 
_rlnSelected #1 
0
0
0
5
...
```

No catalog snippet read the table. `mrc-http-3` reads such a stack's pixels, but reports no voxel size for it (the
header's z cell is 0, and it wants all three), so both arrays are read here and a binding needs one snippet.

## Urls

- **One url, the stack**: the image array.
- **Two urls, the stack and its STAR table**, in either order: the label. They are told apart by their first
  bytes (a table is text; an MRC header has NUL bytes), not by their names. Of the stack a label reads the
  1024-byte header only (one 1 MiB block of `io`, the one the raw's open already fetched); the table is read whole
  at open.

Plain URLs or zip members (a deflated member is staged whole with `io.fetch`); no globs. One job per array: the
stacks of a dataset differ in box size and class count (137 shapes among the 233 jobs here), so a binding lists
one raw and one label per job folder.

## The stack

- **Header**, parsed by the snippet: `nx, ny, nz`, `mode`, `mx, my`, the cell, `mapc/mapr/maps`, `nsymbt`, and
  `MACHST` for the byte order. Data starts at `1024 + nsymbt`. A file shorter than its header says is refused.
- **Axes** `zyx`: z counts the images (an image stack, space group 0; it is not a depth), y and x are an image's
  rows and columns as stored. Shape `(nz, ny, nx)`.
- **Modes** 1 → int16, 2 → float32, 6 → uint16, 12 → float16, returned as stored. Mode 0 is refused: a header
  does not say whether its bytes are signed (`mrc-http-3` has the param for that). The tested files are all
  mode 2.
- **Access** `chunk`. `read` fetches, for each image asked for, the rows asked for as one byte range (rows are
  contiguous) and cuts x from them; nothing is read at open but the header.
- **Voxel size**: `{"y", "x"}` only, cell / m (n when m is 0), Å to nm; `None` when the x or y cell is 0. There is
  no `z` entry, because a stack states no distance between its images (RELION writes a z cell of 0). A stage
  that needs a z size takes it from its own input.

## The label

- **The table** is STAR as RELION writes it: `#` comments, `data_<name>` blocks, `loop_`, one `_name [#n]` line
  per column, then one row per image, values separated by blanks (a quoted value may hold spaces). A BOM, CRLF line
  ends and a missing final newline are accepted. It must have **exactly one loop with the column `_rlnSelected`**,
  found by name; other columns, loops and blocks are passed over.
- **Row i is image i** (the first row after the column lines is image 0 of the stack), and the loop must have
  exactly as many rows as the stack has images. The table names no image, so this is by order: `relion_display`
  writes the rows in the order of the classes in `run_model.star`, which lists them as `000001@…/run_classes.mrcs`
  onwards. Checked on three jobs (below).
- **The array**: `zyx`, the stack's shape, `uint8`, the stack's voxel size. Every pixel of image i holds row i's
  `_rlnSelected`, a whole number 0..255: the label says what category an image has, not where anything is in it.
  Access `chunk`; a read costs no bytes and builds only the region asked for.
- **Values** are the table's. In `relion_display` they are the colours a person gave the classes: 0 is "not
  coloured", 1 to 6 are red, green, blue, cyan, magenta, yellow. What a colour means is the dataset's to say;
  EMPIAR-10812 says 1 best, 5 second-best, 2 third-best, 3 or 4 fourth-best, 6 and 0 the worst.

## Params

- `unselected` (optional, label only; a whole number 1..255): the id returned for the images whose `_rlnSelected`
  is 0. Absent, they are 0 as stored.

  The harness reads 0 as "no annotation": it aims crops at nonzero label pixels, and a `labelled` filter drops a
  sample whose label is all 0. Where the dataset says its uncoloured classes were judged like the others (here:
  "non-coloured classes (0) are the worst"), 0 is a category of its own and the largest one (19,264 of the 26,539
  images of EMPIAR-10812), and left at 0 those images would count as unannotated. Set `unselected` then, to a
  value no table of the dataset holds: `relion_display` writes 1..6, so 7 is free. Leave it out where an
  uncoloured class means nobody looked at it.

  **How it is chosen**: from the dataset's own description of its categories, as above; nothing in the files says
  it. A value the table already holds is refused, so two categories are never merged, and the error lists the
  table's values with their counts, e.g. `the table holds 0 (84 images), 1 (10 images), 2 (1 images), 5 (5
  images)`. That check sees one table: choose a value outside the whole scheme, not just outside one job's
  values. It is refused on a one-url array (the stack has no categories).

No other params. Nothing needs `harness describe`.

## Refused, at open

Each error names the file, and the line where there is one.

- Urls that are not one stack, or one stack and one text file (the error shows how each file starts); a stack
  that is text, has a nonsensical header, mode 0 or a complex mode (the error lists the modes read), an axis order
  other than 1 2 3, or fewer bytes than its header promises.
- A table with no loop holding `_rlnSelected`, or more than one: the error lists every loop of the file with its
  block, line, row count and columns. A block that gives `_rlnSelected` as a single `_name value` pair instead of
  a loop is refused this way too.
- A row count that is not the stack's image count (the table belongs to another stack); a row with another
  number of values than the loop has columns; a `_rlnSelected` that is not a whole number 0..255; text outside
  any loop; a table that is not UTF-8 or is over 16 MiB.
- `unselected` outside 1..255, on a stack, or equal to a value the table holds.

## Binding it

One raw per job, `urls: [<job>/run_classes.mrcs]`, and one label per raw, `urls: [<job>/run_classes.mrcs,
<job>/backup_selection.star]`, `pairs_with` that raw, `segmentation_type: semantic`. Every file is named in the
binding: a directory glob (`<dir>/::<glob>`) matches the names of one index page, and each job is a folder of its
own, so no glob stands for the stacks of several jobs. A binding of all 233 jobs of EMPIAR-10812 is 466 entries,
about 115 kB of YAML.

A stack no larger than the crop size is cropped whole, one crop per image, uniform in its category; a larger
one gives crops that hold part of a class average under the whole image's category.

## Known limits

- Only `_rlnSelected`, and only as a loop column. The job's score (`job_score.txt`, one number per job), the
  class metadata of `run_model.star` and the features of `features_normalized.star` are not read: they are not
  arrays on the image grid.
- The table is matched to the stack by row count alone. A table of another job with the same number of classes
  reads without error; pair the two files of one folder in the binding.
- One stack per array; no canvas for stacks of differing size and no globs.
- Mode 0 and complex modes are not read; `mapc/mapr/maps` 1 2 3 only; an extended header is skipped, not parsed;
  byte order from `MACHST` alone.
- STAR beyond what RELION writes is not read: `;` multi-line values, `save_` frames, a quote inside a quoted
  value.
- `unselected` moves category 0 only. There is no remapping of the other values and no merging.
- Empty classes (images that are all zero) are returned as they are; the harness's content filter rejects them.

## Tested on

`examples/empiar-10812-2d-class-selection-training.yaml`: 12 of the 233 jobs, chosen to cover what the files
hold: the record's sample job, the smallest and largest box (46 and 500 px), the fewest and most classes (20 and
400), a job with all six values the dataset holds, one with no class 0, one with nothing but class 0, the one
stack whose header states no pixel size, and stacks above and below the 256-pixel crop. Labels use
`unselected: 7`.

- **All 233 jobs, surveyed** by direct requests (the first 1024 bytes of every `run_classes.mrcs`, every
  `backup_selection.star`, every folder index): each folder holds the same eight files; every stack is mode 2,
  little-endian, `mapc/mapr/maps` 1 2 3, no extended header, `m = n`, z cell 0; every table is the loop above
  with the one column, and **its row count equals its stack's image count in all 233**. The values are 0
  (19,264 images), 1 (4,848), 5 (1,080), 2 (884), 3 (408) and 6 (55); 4 does not occur. Pixel sizes run from
  0.81 to 7.15 Å; one header (`EegieQuee9pu`) has a cell of 0. The stacks add up to 5.7 GB of the entry's 20.7.
- **Pixels.** `Eeheevaoj2qu/run_classes.mrcs`, read whole through the snippet, equals the file fetched
  separately (1,639,424 B), value for value: min -8.188, max 7.675, mean 0.0642, std 0.8705, the record's
  numbers and the header's own. Voxel size 0.424 nm on y and x (cell 271.36 Å over 64 samples).
- **Label.** The same job's label, read whole, holds row i's value throughout image i: 84 images of 0, 10 of 1,
  1 of 2 and 5 of 5; with `unselected: 7`, 84 of 7 and the rest unchanged.
- **Row order.** `run_model.star` of three jobs (`Eeheevaoj2qu`, `feeCad3atu3f`, `Ua9aamaineib`) lists its
  classes as images `000001@` to the last, in order. Paired by row, the classes with a nonzero `_rlnSelected`
  hold a larger share of the particles (`_rlnClassDistribution`: mean 0.020 against 0.008, 0.031 against 0.005,
  0.025 against 0.002 for the uncoloured) and have a finer estimated resolution; in 1000 random orders of each
  table that mean never came as high (at most 0.018, 0.022, 0.019).
- **Harness.** `smoke` ok from an empty cache: 12 raws and 12 labels opened with matching shapes, 11,710,402
  bytes (a 1 MiB block and a table per job); its only warnings are the label dtype, which the record gives as
  `unknown`. `crop --n 12` made 12 crops (6 candidates rejected on content), all in the two largest stacks,
  whose images have the most crop positions; a second run on the eight jobs up to 210 px made 10 whole-image
  crops of 46 to 210 px. In both, every `labels/manual_gt-class_average_category-semantic.png` is uniform and
  equals the `_rlnSelected` of its image in the table fetched separately (7 for 0), and `crop.json` carries the
  job's pixel size. `verify` reports only `crop.json has no licence`: the Record block of the issue has no
  licence field.
- **Synthetic files** over the harness's local range server (18 tests, not part of this directory since a
  snippet PR adds nothing outside it): modes 1, 2, 6 and 12 in both byte orders with an extended header, against
  numpy for whole reads and regions (ints, negative ints, slices, steps, reversed, empty, missing axes); the
  voxel size with m unset, with an `mz` of 1 and with a cell of 0; that open fetches one block and a patch only
  the blocks its rows lie in; the label in both url orders, with LF and CRLF, a BOM, no final newline, further
  columns and blocks, quoted values, and that it costs no bytes after open; `unselected`; stored and deflated zip
  members; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
