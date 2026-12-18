# imc-txt-pixel-table-i929

Reads one Hyperion imaging mass cytometry TXT file, a pixel table, as a channel image: `cyx`, float32,
(channels, height, width). Exactly one URL per array, no glob.

Why it exists: `s-biad4618-imc-aml-bone-marrow-cell-masks` has its raw images only as these TXT files (and as
two `.mcd` files); no snippet read either (`ome-tiff-staged-i576`: `TiffFileError: not a TIFF file:
header=b'Star'`).

## The format

Tab-separated text, lines ending in LF or CR LF. One header line, then one row of text per pixel, X fastest,
then Y:

```
Start_push  End_push  Pushes_duration  X  Y  Z  80Ar(ArAr80Di)  ...  CD45(Sm149Di)  ...  DNA(Ir191Di)  ...
1977        2360      384              0  0  0  5987.224        ...  0.000          ...  0.000         ...
2362        2745      384              1  0  1  5998.441        ...  0.000          ...  2.351         ...
```

- The first six columns are `Start_push`, `End_push`, `Pushes_duration`, `X`, `Y`, `Z`, by these names and in
  this order; a file whose first line is anything else is refused at open, with how it starts.
- Every column after them is a channel. Its header is the channel's name, `marker(isotope)`, and its values
  are ion counts written with three decimals.
- `X` is the pixel's column and `Y` its row, from 0. `Z` counts the pixels from 0 in the files this was
  written on; it is used only for the check at open (below).
- The image is (max Y + 1) rows of (max X + 1) pixels. Since X runs fastest, the last row of text is the pixel
  with the largest X and Y.

## What it returns

- **Axes and shape.** `cyx`, always with `c`, also for one channel: (chosen channels, last Y + 1, last X + 1).
  Pixel (y, x) of channel k is the value of that channel's column in the row of text with `Y` = y and `X` = x;
  nothing is flipped or transposed.
- **dtype.** float32, the record's type for the parsed table: each number is the float32 nearest to the
  decimal text (5987.224 is stored as 5987.2241...). Counts are not scaled, rounded to integers or clipped.
- **Voxel size.** `None`: the file states no pixel size. (The record gives it; Hyperion ablates 1 um spots.)
- **Access.** `file`: any region costs the whole file's bytes.

## How it reads

- **Open** reads the first and the last 64 KiB by range (`io.open`: two 1 MiB blocks, 1.8 MB for the sample),
  takes the channel names from the header line and the image size from the last row. It reads no pixels. Where
  `io.open` raises `NeedsFetch` the file is staged whole instead.
- **Read** fetches the file whole with `io.fetch` (in 8 MiB pieces, once; a cached file costs no bytes). Rows
  of text differ in length, so there is no offset to ask a server for a pixel row by range. It then finds the
  line ends once per array, keeps the byte offset of each image row, and parses only the image rows the region
  covers (`numpy.loadtxt`, about 64 MiB of text at a time), cutting columns and channels after that. A
  256 x 256 box of a 1373 x 1426 image parses 256 of its 1373 rows.
- **One kept block.** The rows parsed last, with all the array's channels, are kept in memory: one block for
  the whole job, not one per array. The harness reads a box channel by channel, and each of those reads after
  the first is cut from the kept block. A read of other rows, or of another array, replaces it.

## What is checked

A table that is not what the shape assumes raises a `ValueError`; it is never read as a shifted image.

- At open: the header's six leading columns; the last row of text has as many numbers as the header has
  columns (a file cut inside a row fails here); the first row is `X=0 Y=0`; and, where `Z` counts the pixels
  (0 and 1 in the first two rows), the last row's `Z` + 1 is height x width. That last check finds an image
  whose last row is not whole, where the last row of text does not give the width:

  `<url>: the last row is X=167 Y=214 Z=259107, where Z counts the pixels from 0: the table holds 259107 + 1
  pixels, which is not 215 rows of 168. Its last image row is not whole, so the last row does not give the width
  (an acquisition that was stopped, or a file cut short); this snippet reads a table that holds every pixel of
  its image, and does not fill in or drop rows`

  (`IMC_AML_Bone_Marrow_TMA2_ROI_E35909_23.txt` of S-BIAD4618: 214 rows of 1210 and 168 pixels of the next.)
- At the first read: the number of rows of text after the header is height x width (blank lines at the end are
  allowed).
- At every read: each row of text parsed has exactly as many numbers as the header has columns, and its `X`
  and `Y` are those of the pixel it is read as. The message names the first pixel that differs.

A row in a part of the file that no read parses is counted, and not parsed.

## Params

Both are optional and name channel columns exactly as the header spells them, e.g. `CD45(Sm149Di)`: the whole
name, marker and isotope, case and punctuation included. Two columns can share a marker (`DNA(Ir191Di)`,
`DNA(Ir193Di)`), so the marker alone is not a name.

- `channels`: the columns to keep, in the order the array is to have them. Entry k is channel k.
- `exclude`: the columns to leave out; the others keep the file's order.
- Neither: every channel column, in the file's order. Both: an error.

How to choose, with no other tool: bind with `channels: ['?']` and run `harness smoke`. The error lists what
the file has, in file order:

`<url>: params.channels names ['?'], which the file does not have; the file has 51 channel columns:
'80Ar(ArAr80Di)', 'Y8999(Y89Di)', 'Pd104(Pd104Di)', 'CollagenI(In115Di)', ...`

The same list comes with any name the file does not have, a name it has twice, a param that is not a list of
strings, and an `exclude` that leaves nothing. Then:

- A Hyperion table holds every mass the instrument recorded, not only the panel: columns whose name is just an
  isotope or a background mass (`80Ar(ArAr80Di)`, the argon of the plasma, a few thousand counts on every
  pixel; `131Xe(Xe131Di)`, `BCKG190(BCKG190Di)`, `208Pb(Pb208Di)`) are no stain. The harness draws a crop from
  one channel chosen at random, so leave them out with `exclude`, or name the panel with `channels`. The
  record's channel count and stains say which columns are the panel.
- Use `channels` where the files of a dataset do not all have the same columns in the same order, so that
  channel k is the same marker in every array, or to keep a few channels.
- Use `exclude` where the files share their columns and a few are to go: the list is shorter.

## Bindings

- One file per array. ROIs of different sizes are separate raw entries, each with its own label entry
  (`pairs_with`); a mask that is a plain TIFF on the same grid is read by `tiff-zip-member-dtype-i351`.
- Put a small file first: `harness smoke` reads its patch from raw 0, and that fetches the file whole.

## Limits

- Hyperion TXT only: the six leading columns by name, tab-separated, a dot as the decimal mark. `.mcd` files
  are not read.
- The table must hold every pixel of a rectangle, in order. An acquisition that stopped inside a row, a table
  with pixels missing or ordered otherwise is refused, not padded or cut.
- A read costs the whole file's bytes (69 MB to 693 MB per ROI in S-BIAD4618) whatever the region; only the
  parsing follows the region.
- The kept block is as large as the rows of the last read: a whole image of 1373 x 1426 with 39 channels is
  305 MB.
- Values are float32: above 16,384 counts neighbouring float32 values are more than 0.001 apart, so the third
  decimal is not kept.
- Not tested from a zip member; `containers` says `http`.

## Tested on

`s-biad4618-imc-aml-bone-marrow-cell-masks` (`examples/`): 76 ROIs, each TXT with its cell mask.

- `harness smoke`: all 152 arrays open, every raw `cyx` (39, Y, X) and its mask `yx` (Y, X) on the same grid,
  302 x 651 to 1373 x 1426; 196 MB fetched.
- The sample `IMC_AML_Bone_Marrow_TMA1_ROI_T20_90364_I.txt` (68,916,478 bytes, 51 channel columns, 196,602
  rows) read whole equals an independent parse of the file with Python's `csv` module, value for value as
  float32.
- Orientation against its mask `Mask_ROI_T20_90364_I.tiff`: the mean of `DNA(Ir191Di)` inside the mask's
  cells is 38 times the mean outside as read, and 1.7 to 2.0 times with the image flipped in y, in x or in
  both. `80Ar(ArAr80Di)` is the same inside and outside (1.00).
- A second ROI, of the other TMA: `IMC_AML_Bone_Marrow_TMA2_ROI_E35569_11.txt` (456,302,316 bytes, 1106 x
  1166, lines ending in CR LF) with `Mask_ROI_E35569_11.tiff`: `DNA(Ir191Di)` is 51 times higher inside the
  cells as read, 1.0 to 1.6 times flipped. From the staged file the whole image of two channels parses in 4 s
  and the rows of one 256 x 256 box in 0.9 s.
- `harness crop --n 4` on the example binding: 4 crops with their label, all from that second ROI (channels 8,
  11, 27 and 35 of the 39), 654 MB fetched, no rejection. `harness verify` finds nothing but the licence the
  issue's record block does not carry.
- `IMC_AML_Bone_Marrow_TMA2_ROI_E35909_23.txt`, the ROI the binding leaves out, is refused at open with the
  message quoted above.
