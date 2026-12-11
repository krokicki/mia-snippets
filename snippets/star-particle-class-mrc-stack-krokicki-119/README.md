# star-particle-class-mrc-stack-krokicki-119

A label only: the class of every particle image of one MRC particle stack (`.mrcs`), read from a STAR particle
table and returned as `zyx` class ids (uint8) on the grid of the stack. The stack's pixels are read by `mrc-http-3`
(one url, no params); this snippet makes the label that pairs with it.

## What it reads

`urls` are two files, in either order, told apart by their first bytes:

- **the STAR table**: RELION's text format, as RELION and the `starfile` package write it. `data_` blocks, `loop_`,
  one `_name #n` line per column, then one whitespace-separated row per particle (tabs or spaces; quoted values are
  read). The particle loop is the one loop with the column `_rlnImageName`; other blocks (`data_optics`) are passed
  over. A file with two such loops, or none, is refused with the loops it has.
- **the MRC stack**: only its 1024-byte header is read, for the shape and the voxel size, as `mrc-http-3` reads
  them. No pixel of it is read.

RELION writes `_rlnImageName` as `NNNN@path/of/stack.mrcs`: image NNNN, counted from 1, of that stack. That is the
only thing that pairs a row with pixels, and it is what this snippet uses:

    slice z of the label  =  the row whose _rlnImageName is  <z + 1>@<this stack>
    its value             =  1 + the position in `classes` of the row's value in `class_column`

Every pixel of a slice holds that one id. A slice that no row names is 0 (a table that a selection job thinned
names only some images of a stack). The label has the stack's shape and the stack's voxel size (z is the image
index, not depth; the header's z spacing is passed on as `mrc-http-3` passes it).

A row that names an image past the stack's last, or image 0, is refused: the bound file is not the stack the rows
name. Two rows that name one image with different classes are refused; with the same class they are one.

### Why a filled slice, and not a point

A particle table is a table of points, but its points (`_rlnCoordinateX/Y`) are on the micrograph a particle was
cut from. In the dataset this was written for those micrographs (the in-silico mixtures `micrographs/NNNN.mrc`) are
not shipped, and the table holds no coordinate on the micrographs that are. What the table says about the shipped
pixels is one fact per stack image: which class the particle in it is. That is a class of the whole image, and it
is painted as such, the way a per-tile class table is painted over its tile. Marking the box centre instead would
add nothing a reader does not know (every particle is extracted centred in its box), and it is not in the file.
So the label is a classification, `segmentation_type: semantic`, with a label key ending `-semantic`.

`harness preview` draws label boundaries, and a filled slice has none inside a crop: its overlay shows the raw
alone. The class is in `labels/<label_key>.png`, one value over the whole crop.

## Params

None needs `harness describe` or a look into the file: left out or wrong, each raises an error that lists what
the table offers.

- `class_column`: the column that holds the class, e.g. `_source_species` or `_rlnClassNumber`. Left out or not a
  column, the error lists the particle loop's columns. Take the one the record's label describes.
- `classes`: the values of that column in class id order (id = position, from 1; at most 255). It must hold every
  value the column has **in the whole table**, each once, so one `classes` gives the same ids to every stack of a
  dataset and a value that is new in stack 2000 does not fail there. Left out, or with a name the column does not
  have, or lacking one it has, the error lists the column's values with their row counts. The table gives no
  order: take the record's (its `classes` list). Values are compared as text, so a class number is written in
  quotes (`classes: ["1", "2", "3"]`).
- `stack` (optional): the stack's path as `_rlnImageName` writes it after the `@`. By default the stack is the one
  path in the table whose file name is the MRC url's file name (`.../Particles/3228.mrcs` is
  `particles/3228.mrcs`; directories are not compared, since the table's are relative to a RELION project that
  the download need not mirror). Set it only when the error asks: no path has that file name (a renamed file), or
  several have. The error lists the table's stacks.

## Cost

The table has no index, so finding the rows of one stack means reading all of it. It is staged whole with
`io.fetch` (once per dataset cache: a second label of the same table, or a later job on the same cache, costs no
bytes) and read line by line. Nothing but the bound stack's rows and two tallies (rows per stack, rows per class
value) is kept, so memory does not grow with the table. On the 467 MB, 1.6 million row table it was tested on,
an open took 5 to 11 s once the table was staged; every row is checked for its column count and its
`NNNN@stack` form on the way. A column with more than 255 different values is refused as soon as the 256th is
seen. Reads cost no bytes (`access: plane`).

A binding has one label entry per stack, each with the table's url and that stack's url; each entry reads the
staged table again (those seconds). The snippet takes no glob: for thousands of stacks that is thousands of entries, and
the raw side (`mrc-http-3`, one url per array) has the same shape.

## Known limits

- One-line rows only: STAR's multi-line `;` text fields and `save_` frames, which RELION does not write, are not
  parsed.
- `_rlnImageName` must be `NNNN@stack`. A table of single images without the `NNNN@` (one file per particle) is
  refused with the value it found.
- The stack is matched by file name or by `stack`, as text; a percent-encoded url file name is not decoded (use
  `stack`).
- 255 classes at most.
- MRC headers as `mrc-http-3` reads them: modes 0, 1, 2, 6, 12 and axis order 1 2 3.
- The class is all that is read of a row. Coordinates, defocus and the other columns are not returned.

## Tested on

`empiar-13973-cahra-compositional-heterogeneity` (EMPIAR-13973): `Particles/source.star` (467,007,316 B,
1,613,664 particle rows of 3,228 stacks, `_source_species` with six values) paired with `Particles/3228.mrcs`
(164 x 288 x 288) and with `Particles/0001.mrcs` (500 x 288 x 288). The ids of both labels were compared, slice by
slice, with the table's rows for those stacks picked out independently (`awk` on `_rlnImageName`): 3228.mrcs is
161 GDH and 3 PKM2, 0001.mrcs 497 GDH and 3 Beta-Amylase.
