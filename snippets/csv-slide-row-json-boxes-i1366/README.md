# csv-slide-row-json-boxes-i1366

Reads the boxes **one slide** has in a CSV table of **one row per slide**, where the row states the slide's
width and height and holds all its boxes as one JSON list, and fills them on the slide's pixel grid. Written for
DigiLut's `ano_annotations_training.csv` (lung transplant biopsy whole-slide images, pipe-separated):

```
Name|Width|Height|User|Annotations
YkEUC4weQR_a.tif|34304|198400|User3|"[{""width"":1806,""height"":1835,""left"":5677,""top"":155084,""cl"":""Other\u0027"",""sc"":-1,""user"":""User3"",""comments"":""Fibrin"",""review"":""N/A""}]"
```

The array is `yx`, `Height` x `Width` of the slide's row, with 0 as background.

It exists because no other snippet reads this table. `csv-box-rows-tiff-grid` wants one row per box with a
Python-literal corner dict and opens the slide's TIFF for the grid; `png-csv-boxes-table` reads a list of boxes
per row but as a z stack of PNGs it opens; `csv-wkt-boxes-size-table-i1284` takes the grid from a table, but a
second one, and reads WKT polygons.

- **urls: one, the table.** A plain url or a `<zip>::<member>` (a deflated member is fetched, the member only).
  The slide is **never opened**: its row states its full-resolution size, and its file is a deflated member of
  a 67 to 72 GB zip, which would have to be taken whole (69 MB for the smallest, about 550 MB on
  average) for a header. A second url, a url
  named as a picture or an archive, or one that starts as a TIFF, a zip or a PNG, raises before more than its
  first block is read. No globs.
- **`image_name`, `name_column`.** The row whose `name_column` cell equals `image_name`, compared exactly as
  written, is the slide's. In DigiLut's table `Name` is the TIFF's file name (the last part of the zip member's
  path), so the binding takes it from the paired raw's url. Left out, or a name no row has, the error says how
  many names the column has and lists the first twelve. Two rows with the name raise.
- **`width_column`, `height_column`** (defaults `Width`, `Height`): the row's cells are the grid, whole numbers
  of pixels. A smoke of the pair compares the label's shape with the raw's, so a table that states another
  size than the slide's file is noticed there.
- **`boxes_column`.** The row's cell is a JSON list of objects; each needs the numbers `left`, `top`, `width`
  and `height`, in full-resolution pixels, x to the right and y down from the slide's top left corner. A box
  covers the pixels `[top, top + height) x [left, left + width)`; a fractional edge is moved outwards (every
  pixel the box touches). The other keys (`sc`, `user`, `comments`, `review`) are not read. Only the slide's
  own cell is parsed. `[]` is a slide without boxes: an all-background array. A cell that is not such a list,
  a box without a number or without area, or one that lies wholly outside the grid raises, naming the table
  row and the box's number. A box that reaches over the grid's edge is **cut off there** (3 of the table's
  1,980 boxes reach 9, 124 and 210 pixels past the right edge of their slide).
- **`boxes: instance`** (`uint32`): each box is filled with its 1-based number in the row's list.
  **`boxes: semantic`** (`uint8`): each box is filled with the 1-based position of its `cl` in `classes`.
  `classes` lists the values `cl` takes as the JSON decodes them (the cell's `Other\u0027` is `Other'`),
  compared as stripped text, in class id order; ids start at 1 because 0 is background. The empty string may
  be listed, for a box whose `cl` is `""`. Left out, or missing a value one of the slide's boxes has, the
  error lists every value in the table with its box count, over all slides and for this one, so `classes` can
  be chosen from the error alone. `classes` is refused with `instance`.
- **Overlap.** Boxes are painted largest first, so where two overlap the smaller one is on top (list order
  breaks ties: the later box is on top). A box lying wholly under smaller ones leaves no pixel.
- **`count`**: the number of boxes the slide's list must hold (0 for an empty list), so a changed table fails
  at open instead of renumbering the instance ids.
- **`delimiter`** (default `,`; DigiLut `|`). The table is UTF-8 (a BOM is dropped), parsed with Python's `csv`;
  the first row is the header and every row must have its number of cells. A wrong delimiter's error shows the
  header as it was read.
- **`unlisted_shape: [height, width]`**: for a slide the table has **no row** for. The array is then all
  background on that grid, the paired raw's y and x (a smoke of the pair checks it). This is the binding's
  statement, not the table's: a slide left out of the table cannot be told from a misspelt name, and a slide
  nobody annotated is not a slide without lesions, so it needs the record's word for it and a reason. Without
  the param a name without a row is an error; with it a name that *has* a row is one.
- **Access** `chunk`: the table (332 kB for DigiLut) is read whole at open; a read paints only the boxes its
  region touches and costs no bytes. **Voxel size** `None`: the table states pixels and no unit.

No param needs `harness describe`'s format parsers: the columns come from the header (the errors list it; the
table is text, and `harness describe <url> --text FILE` writes it out), the name from the raw's url, the
classes from the record or from the error that lists them.

## What the DigiLut table holds (measured while testing)

- 377 rows, one per slide of `train_1.zip`, `train_2.zip` and `train_3.zip` (123 + 123 + 131 members, each with
  exactly one row). 310 rows hold boxes, 1,980 in all, at most 50 a row; **67 rows hold `[]`**. None of the 123
  slides of `routine.zip` has a row.
- Slides are 34,304 to 83,200 pixels wide and 145,664 to 198,656 high; a box is 25 to 8,908 by 11 to 12,148
  pixels (median 856 x 801), so the boxes of a slide cover very little of it: 0.025% for the median annotated
  slide, 4% at most. 113 boxes overlap another; none is wholly hidden.
- `cl` takes the record's 31 class names and, for 8 boxes on 3 slides (`Cqt6v4tcnk_a.tif`, `RLM4BK1rRc_a.tif`,
  `kRCqpYx49Y_a.tif`), the empty string. 190 of the 310 annotated slides have boxes of more than one class.
- The frame was checked on the pixels of two slides, laid over a reduced page of the TIFF (32x): the one box
  of `YkEUC4weQR_a.tif` and the 15 of `LknLO8WPHb_a.tif` lie on tissue as written (the fraction of stained
  pixels in a box is 0.84 on average and 0.59 at least, on slides where 1.5% and 1.7% of all pixels are
  stained). Flipped in y not one of the 16 touches tissue; flipped in x four do; with x and y exchanged none.
  For both slides the row's `Width` and `Height` are the TIFF's first page.

## Known limits

- The box keys are fixed (`left`, `top`, `width`, `height`, class in `cl`). Corner dicts, polygons and tables
  of one row per box are other snippets' formats. `sc` (the table's score, -1 or 1 to 4), `user`, `comments`
  and `review` are not read: boxes cannot be chosen by them.
- **The labels are boxes, not masks**: where a pathologist drew a rectangle around a lesion, not the lesion's
  outline. Background 0 means "no box".
- **Sparse.** With a few boxes of about 800 pixels on a slide of 80,000 x 190,000, a crop drawn at random
  almost never meets one, and the harness tests only the drawn box of a label this large (it searches a whole
  label plane only up to 2^28 pixels), so test crops of such a slide mostly show an empty label.
- One slide per array, each opening the whole table again (from the cache after the first).
- A slide without a row is all background only by the binding's word (`unlisted_shape`); the snippet cannot
  check that the name is a slide of the dataset.
- A cell longer than Python's `csv` field limit (131,072 characters) raises; DigiLut's longest is 7,356.

## Example

`examples/data-gouv-digilut-lung-transplant-biopsy-wsi.yaml`: the record's sample slide `YkEUC4weQR_a.tif`
(198,400 x 34,304 RGB, a deflated member of `train_2.zip`, read by `tiff-tiled-page-http-i139`) and its one
box twice: by instance (id 1) and by class (id 22, `Other'`, of the record's 31 classes). The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
