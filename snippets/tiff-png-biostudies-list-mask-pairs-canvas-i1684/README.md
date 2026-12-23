# tiff-png-biostudies-list-mask-pairs-canvas-i1684

Grey TIFF images and their masks, paired by the rows of one BioStudies annotation list: one row per z plane,
whatever folders the files lie in, files of differing height and width on one canvas, and masks of differing
bit depth as one binary label.

A BioStudies (BioImage Archive) submission keeps its file lists as `.json` and as `.tsv`. An annotation list
names each annotation file under `Files` and the image it belongs to under `source_image`:

```
Files	Annotation Type	source_image
CCI - Confocal/F5_females/Tifs_max/1W/RC54/CL/iba1_pred/masks/0001.png	advanced thresholding	CCI - Confocal/F5_females/Tifs_max/1W/RC54/CL/iba1/0001.tif
```

The snippet takes that list as its url and one of its columns as the files of the array. Two arrays that take
the same list with the same `rows` and `drop` hold the same rows in the same order, so the image column and the
mask column pair plane for plane by the list's own word: no file names are compared and no folder is listed.

Written for `s-biad1944-rat-drg-immunofluorescence-masks` (issue #1684): 8,774 channel tiles and 16,800 masks of
them in a folder per sex, week, animal, section, side, level and channel, which no glob crosses. What the other
list readers do not read there:

- `png-biostudies-list-pairs-i720` gives an array one height and width and refuses a 1-bit grey PNG;
- `ome-tiff-biostudies-list-crops-i840` has the canvas and reads TIFF only;
- `png-grey-mixed-depth-masks-i1201` reads masks of mixed bit depth, from urls or one folder, of one size.

## What it reads

- **url**: exactly one, the tab-separated file list (UTF-8): a first line of column names, then a line per
  file. Empty lines are skipped and a short line is filled with empty cells. The `.json` form of the list, a
  glob, a zip member or a folder raises and says what is taken. The list is fetched whole, once per job (4.6 MB
  for the example).
- **the files**: the cell of `column` is a file's path below `root`, by default the submission's `Files/` folder
  (the url of the list up to its last `/Files/`), percent-encoded by the snippet. A file is known by its **first
  bytes**, not by its name (the example's `dapi_pred/masks/NNNN.png` are TIFFs):
  - a **TIFF of one page with one number a pixel** (YX; any whole-number or float dtype, bilevel too; no colour
    map). One whose rows lie in the file uncompressed, one after another, is read by range: only the rows a
    region asks for. Any other is read whole.
  - a **grey PNG** (colour type 0) of 1, 2, 4, 8 or 16 bits, interlaced or not, read whole. The decoder is given
    its IHDR, IDAT and IEND chunks only, so no other chunk (`tRNS`, `gAMA`, `sBIT`) changes a value, and
    libpng's scaling of a 1-, 2- or 4-bit sample to 0..255 is undone exactly.
  - Anything else (a colour or palette PNG, a TIFF of several pages or samples, a `Thumbs.db`) raises, says what
    the file is and names `drop`.
- **the planes**, in the list's order: `zyx`, z counting the chosen rows (it is not a depth). Two kept rows that
  name the same file raise and say in which columns they differ: an annotation list names an image once per
  kind of mask, so the images are chosen through the mask column (`rows: {Files: '.../nf_pred/masks/*.png'}`
  with `column: source_image`).
- **the values** are the stored samples, with the dtype of the first row's file; a later file of another dtype
  raises at its plane. A file below 8 bits is read with `binary` only. With **`binary: true`** the array is
  `uint8` 0 and 1 whatever the files' bit depths:

  | file | 1 where the stored sample is | 0 where it is | else |
  |---|---|---|---|
  | 1-bit PNG, bilevel TIFF | 1 | 0 | – |
  | 8-bit PNG or uint8 TIFF | 255 | 0 | raises |
  | 2-, 4-, 16-bit | 3, 15, 65535 | 0 | raises |

  The error of a sample that is neither gives the values found and their pixel counts. Nothing is thresholded:
  a mask of ids or an uncertainty map bound as binary is found out, not turned into a mask.
- **the canvas**. Files of one array may differ in height and width. With several rows every plane has
  `canvas: [height, width]`; pixel (y, x) of a file is pixel (y, x) of its plane and the rest of the plane is 0,
  in the image and in its mask alike. Nothing is scaled or cropped: a file larger than the canvas raises at its
  plane. One chosen row is read at its own shape.
- **`voxel_size_nm`**: from the first row's TIFF when it states pixels per centimetre (`ResolutionUnit` 3 with
  `XResolution` and `YResolution`); else `None`. The example's files state none.
- **`access`**: `chunk` when the first row's file is a TIFF read by rows, else `plane` (a PNG, a compressed or
  bilevel TIFF: any region costs the file).

## Params and how each is chosen

Every choice is made from the snippet's own errors (run `harness smoke` on a draft): no other tool has to know
the list or the files.

- **`column`** (needed): the column whose file is the plane. Missing or unknown, the error lists the columns
  with their first cells. `source_image` for the images, `Files` for the masks.
- **`rows`** (needed): `{column name: fnmatch pattern or list of patterns}`, case-sensitive, `*` also crosses
  `/`. Missing, or with a pattern that matches nothing, the error says **what the list holds**: for each column
  of paths the kinds of file, written as the pattern that chooses the kind (first folder, `*`, the last two
  folders, `*.` and the extension), with their row counts and the cells those rows have in the other columns;
  for any other column its cells with their row counts:

  ```
  column 'Files', paths of 33 kinds (as patterns that choose them): 'CCI - Apotome/*/nf_pred/masks/*.png'
  (2080 rows; Annotation Type: 'deep learning'), ..., 'CCI - Apotome/*/nf_npa/masks/*.png' (1042 rows;
  Annotation Type: 'deep learning + dilation'), ..., 'CCI - Apotome/*/nf_pred/masks/*.db' (1 row; ...)
  ```

  Copy a pattern as it stands: with its extension it leaves out what else lies in the folder (the `Thumbs.db`
  row). Give the **same `rows` (and `drop`) on a raw and on its label**. What a kind of mask marks is the
  record's to say; the list's other columns are shown so that the binding can quote them.
- **`drop`**: the same form; rows that match are left out after `rows`. For a row whose file the host does not
  hold, a file that is not read, one of another dtype, or one too large for the canvas: each of those errors
  names its file.
- **`canvas`** (needed with more than one row): open the array without it. The open then reads the header of
  every chosen file and fails with the canvas to set, the most frequent shapes, the bit depths found (which say
  whether the masks need `binary`) and the files the host does not hold:

  ```
  2080 rows are chosen (...) and params.canvas is missing ... By their headers the 2080 files are 551 to 3013
  high and 687 to 3163 wide, in 83 shapes: set params.canvas to [3013, 3163], on this array and on the array
  paired with it. The shapes [Y, X], most frequent first: [1545, 1306] (163 files), ... The files are PNG 8-bit
  (2080).
  ```

  Measuring costs a file's first 1 MiB block, or all of a smaller file, in batches of 256 over the job's
  connections (2,080 PNG masks: 43 MB, five minutes). Measure where the files are small: put the **masks** as
  the one `raw` of a draft binding (`column: Files`, the kind's `rows`, `binary` where they are binary), take
  the canvas from its error and give it to the images and to the masks; `grid` then checks at every plane that
  a mask has its image's shape. Files of one shape get that shape as their canvas. With `canvas` set, an open
  reads one header.
- **`binary`**: `true` for masks of two values (see the table). Chosen from the record (a binary mask) and the
  bit depths in the canvas error; a set of 8-bit files alone needs it as well, to be 0 and 1 and not 0 and 255
  beside a 1-bit set. Leave it out for ids (Cellpose masks).
- **`grid`**: on the masks' array, the column of their images (`source_image`). Each plane read compares the
  mask's height and width with its image's header and raises when they differ. Without it nothing does.
- **`count`**: the number of rows `rows` and `drop` leave (smoke's `shapes` gives it), so that a changed list
  is noticed.
- **`root`**: only when the list's paths do not lie below the list's `Files/` folder.

## Known limits

- **z is a list position.** The planes are independent tiles; neighbouring planes are not neighbours in space.
- **The canvas is as large as the largest file**, so a small tile leaves most of its plane 0 (in the example's
  Apotome arrays the commonest tile, 1545 x 1306, covers a fifth of a 3013 x 3163 plane). A crop drawn there
  is empty in the raw and in the label; the harness's content filter decides what is kept.
- **One raw per kind of mask.** An image named by several kinds of mask is bound once per kind, each time
  through that kind's `rows`; the snippet does not put two kinds of mask on one raw, since the kinds cover
  different images. Arrays whose rows name the same images in the same order may share a raw (bind the label
  with `pairs_with` that raw); the snippet does not check that across arrays, so the binding's `reasons` say
  how it was established.
- **A row whose file is missing or unreadable is found when its plane is read** (or when the canvas is
  measured), not at an open with `canvas`: an annotation list may name images the deposit does not hold (the
  example's `atf3_all` and `aft3_all` folders). The error names the file and `drop`.
- **`binary` checks the rows it reads**, not the whole file.
- No retry of its own: `io` retries what fails in transit.
- `harness fetch` of a binding fetches the list only; the files come when planes are read.
