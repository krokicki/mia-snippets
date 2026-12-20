# png-biostudies-list-punctatools-masks-krokicki-605

PunctaTools mask renderings named by one BioStudies file list, read as cell instance ids or as a puncta mask:
one row of the list per z plane.

Written for `s-biad2260-idr-condensate-hek293t-puncta-masks` (issue #605). Its annotation list
`Microscopy_Annotations_250903.tsv` names 1,706 mask PNGs under `Files` and the signal PNG of each under
`source_image`, in 260 Sample folders whose directory indexes list nothing. `png-biostudies-list-pairs-i720`
reads the signal PNGs from that list; this snippet reads the masks from it the same way, so the two pair plane
for plane by the list's rows.

## What a mask is

An 8-bit RGB PNG (colour type 2) of the height and width of its signal PNG. The list describes it as
"Cellpose-derived cell masks (colored) and LoG-derived Puncta masks (white)". Looking at the files (all 1,706 were
read with this snippet's code while it was written), a mask draws, on black:

- **each cell in one flat colour of its own.** The colours come from one palette (the same colours recur from
  file to file); a file has up to 88 of them. A cell is not always one piece, and thin slivers of a further
  palette colour, one pixel wide, lie along some cell edges. They are flat colours like any cell's and are read
  as drawn;
- **the puncta in white** `[255, 255, 255]`, pixel-exact, inside cells: from single pixels to pieces of several
  thousand;
- **a scale bar, over both**: a white rectangle 10 rows high near the lower right corner, with the label
  `10 µm` centred below it in white letters whose edges blend into whatever they cover (shades of 1 to 5 px
  each between white and the colour below: the near-identical shades the issue reports are these letters, not
  cell edges). The bar is 91 columns wide in the 1072x1072 and 1200x1200 renderings and 154 in the 2304x2304
  ones, at one place per size. The white pixels of the record's sample mask (1,151) are all bar and label: it
  has no puncta;
- **one pixel of a colour of its own at row 0, column 0** (`[0, g, b]`, in 1,574 of the 1,706 files; black in the
  others), which occurs nowhere else in its file.

## What it reads

- **url**: exactly one, the tab-separated file list (UTF-8): a first line of column names, then one line per
  file. The `.json` form of the list, a glob, a zip member or a folder raises and says what is taken.
- **the files**: the cell of `column` is a file's path below `root`, by default the submission's `Files/` folder
  (the url of the list up to its last `/Files/`), percent-encoded by the snippet. Two kept rows that name the
  same file raise.
- **the planes**, in the list's order; `z` counts rows, it is not a depth. `layer` says which annotation:

  | `layer` | array | a pixel holds |
  |---|---|---|
  | `cells` | `zyx` `uint16` | 0 on black, else the id of its cell |
  | `puncta` | `zyx` `uint8` | 1 where it is white outside the scale bar and the box of its label, else 0 |

- `access` is `plane`: a file is fetched whole (`io.fetch`, about 18 kB) and decoded whole when a region of its
  plane is read; the last plane is kept. `voxel_size_nm` is None: neither the list nor a PNG states a pixel
  size, and the drawn bar is not read as one (see Limits).
- `open_array` reads the list and the header of the first row's PNG. Every other file is read when its plane is.

### How the pixels are decided

1. **The scale bar** is found in each file, not assumed at a place: the one rectangle of 10 rows and 60 or more
   columns that is all white and has straight edges (the row above it, the row below it and the columns before
   and after it are each white on less than half their length). A punctum may touch the bar (one does, in
   Vidr_003) and a large punctum has no such edges: every one of the 1,706 files has exactly one such rectangle. A file with no such rectangle, or with several, raises:
   its puncta could not be told from what the renderer drew.
2. **The label's box** is rows 8 to 24 below the bar's last row, 50 columns centred below the bar. In all 1,706
   files, every white pixel and every blended shade of the label lies inside it and none of the shades outside.
3. **A cell colour** is a colour, neither black nor white, that occurs outside the bar and the label's box,
   the pixel at row 0, column 0 not counted. **Ids** number a file's cell colours from 1 in the order in which a
   row by row reading first meets them. An id is a colour: all pieces of one colour have one id, and each
   file is numbered by itself (id 3 of one plane is not id 3 of the next).
4. **Under a white punctum the id is the cell's.** A punctum covers the colour of the cell it lies in, so its
   pixels take the id of the nearest cell pixel (steps through white pixels that share an edge; of several as
   near, the one first reached from above, below, the left, the right). A punctum that touches no cell stays 0
   (12 px in two of the 1,706 files; 898 files have puncta).
5. **Under the bar and its label the id is the nearest shown pixel's.** The bar, and in the label's box every
   white or blended pixel, hide a cell or the background; each takes the id, or 0, of the nearest pixel that
   shows one, by the same steps. This is an estimate for at most 5 rows either side of the bar's middle. The
   pixel at row 0, column 0 is filled the same way where it has the renderer's colour.
6. **Puncta** are the white pixels outside the bar and the label's box. A punctum below the bar or the label
   cannot be seen and is 0 there, and white inside the label's box is taken as the label (in 14 of the 1,706
   files a punctum reaches into the box, by 2 to 46 px).

## Params, and how each is chosen

None needs `harness describe`: every choice is in an error of `harness smoke`.

- `column`: the column of the masks, `Files` in an annotation list. Bound without it, the error names the list's
  columns, each with its number of distinct cells and the first of them. A column of other files raises at
  open (not a PNG, not 8-bit RGB) or at the first read ("is no rendering of masks: ... 26592 colours").
- `layer`: `cells` or `puncta`. Bound without it, the error says what the first file offers:

  ```
  params.layer is needed: a mask draws two annotations, and the array is one of them. …_midslice_masks.png
  offers 'cells' (ids of the 34 cell colours, in reading order [20, 75, 0] 2401 px, [120, 100, 119] 7847 px, …)
  or 'puncta' (1 on the 299 white px of puncta; the other 1151 white px are the scale bar of 91 columns at row
  1019, column 960 and its label). The file has 106 colours: [0, 0, 0] 772200 px, [216, 90, 255] 23011 px, …
  ```

  Bind the list once per layer, both with the `pairs_with` of the raw that holds the same rows.
- `rows`, `drop`: column name -> fnmatch pattern (`drop`: or a list of patterns), on any column of the list;
  the same on the labels as on the raw they pair with. The masks of one array must have one height and width;
  the read of a plane of another raises, names the file and both sizes. In the example the renderings have
  three sizes (the PNG headers of all 1,706 masks were read), so the list is bound three times: `rows: {Study: IDR_Deletion}` (1200x1200),
  `rows: {Files: "*/IDRs_03??2024.sld - *"}` (2304x2304) and the rest by `drop` of both (1072x1072).
  The example also drops 14 rows by `source_image`: the list names a signal PNG for them that the host answers
  with 404, so their masks have no image to pair with (the masks themselves answer and read).
- `count`: the rows that `rows` and `drop` leave (smoke's `shapes` gives it); open fails on another number.
- `root`: only when the list's paths do not lie below the `/Files/` folder of its url.

## Limits

- **Only this renderer's drawings are read.** The bar's height (10 rows), its least width (60 columns) and the
  label's box are what the files of this deposit have at its three sizes. A rendering with another bar raises
  ("has none"); one with a label of another size would be read with shades of the label left as cell colours.
- **A colour is a cell, however small.** The slivers along cell edges (157 colours of fewer than 10 px among the
  64,186 of the 1,706 files) are ids of their own, and a detached piece has the id of its colour. Whether two
  cells of one file can share a colour cannot be told from the files; none of those looked at does.
- **Ids are not Cellpose's label numbers**, only one id per colour, numbered within the file.
- **What the bar and its label cover is estimated** (cells) or absent (puncta), as said above.
- **No pixel size.** The bar says 10 µm over 91 columns (about 110 nm per pixel) or 154 columns (about 65 nm),
  but it is a drawing rounded to whole pixels and the snippet does not read its label, so `voxel_size_nm` stays
  None, as the record's.
- **The host.** ftp.ebi.ac.uk, through a proxy, often answers 502; fetches are tried again for three minutes.
  Once in about 2,000 requests made while this was written it answered a mask's url with status 200 and an
  empty "Index of" page in HTML instead of the file, and gave the PNG when asked again. Where `io` takes such a
  body for the file, its plane raises ("is not a PNG (it starts b'<!DOCTYPE HTML P')") until the job is run
  again.
- Every plane read costs its whole file, and a plane's ids are computed over the whole plane (0.05 to 0.25 s).
