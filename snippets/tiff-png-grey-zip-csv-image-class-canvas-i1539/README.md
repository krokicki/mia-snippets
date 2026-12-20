# tiff-png-grey-zip-csv-image-class-canvas-i1539

Reads **grey pictures that are members of a zip, some of them TIFFs and some PNGs in one folder**, one picture
per z plane on a canvas (`zyx` `uint8`), and **the class a CSV table gives each picture** as a label on the same
planes (`zyx` `uint8`): plane `k` holds the class of picture `k` on the pixels picture `k` occupies, 0 around them.

It is for a classification set that was saved in two formats under one numbering, with one table for all of it:

| file | what it is | array |
|---|---|---|
| a zip with `micrographs/micrograph<N>.tif` and `micrographs/micrograph<N>.png`, one picture each | the pictures | urls: the zip; `glob: …/micrographs/*` |
| a CSV with one row per picture: a column with the picture's file name, a column with its class as text | a class per picture | urls: the zip and the table; the same `glob`, and `image_column`, `class_column`, `classes` |

Written for Zenodo 23050464 (UHCSDB mirror): 915 uint8 grey TIFFs and 46 palette PNGs whose palette is the grey
ramp, all 522 x 645, and `metadata.csv` whose `path` column names all 961. The readers that existed take one
format each, so the set had to be split by glob into two arrays, and then the table has rows that neither half
holds (`csv-image-class-tiff-zip-canvas-glob-i1071` and `csv-image-class-png-zip-glob-i948` refuse that);
`bmp-png-tiff-zip-canvas-mixed-samples-i944` reads both formats but no palette PNG and no table. Here one snippet
reads the pictures and the label, so both have the same planes by the same rule and nothing depends on how
another snippet orders its files.

## What it reads

- **URLs.** The zip that holds the pictures (a plain `<zip url>`, or `<outer zip url>::<inner zip>`; several
  zips are one set, in the order of the urls) and, for the label, the table: the one url whose path ends `.csv`
  (a plain URL or a zip member `<zip url>::<member>.csv`; a query string and Zenodo's trailing `/content` are
  left out of that test). **The table among the urls makes the array the label**; without it the array is the
  pictures. The pictures are chosen by `params.glob`, not by a `::<glob>` on the url.
- **Planes.** The members of each zip that are no folder and match `glob` (`fnmatch`, `*` also crosses `/`), in
  the order of their member names with digit runs comparing as numbers: `micrograph9.tif`, `micrograph10.png`,
  `micrograph11.tif`. The order of the table's rows plays no part. The pictures and the label bound with the
  same zip urls, `glob` and `canvas` have the same planes.
- **Formats.** A file is a TIFF or a PNG by its first bytes, whatever its name says; a file that is neither
  raises with its first bytes. Every file is read as one grey plane of 8 bits:
  - a TIFF of one page with one sample of 8 unsigned bits a pixel, photometric MINISBLACK (classic or BigTIFF,
    any compression `tifffile` decodes): the samples as stored;
  - a PNG of 8-bit grey (colour type 0): the samples as stored; of 8-bit RGB (colour type 2): the value R, G
    and B share; of a palette (colour type 3, 1 to 8 bits): the grey of the pixel's palette entry, so the palette
    is applied. A pixel whose R, G and B differ is a colour: the file raises with the count of such pixels and the
    first one. No channel is chosen and no mean taken.

  Not read, and refused with what the file is: TIFFs of several pages, of several samples a pixel, of 16-bit or
  float samples, MINISWHITE or palette TIFFs; PNGs of 16 bits, with an alpha channel or with transparency.
- **Canvas.** Every plane is `[height, width]`: `canvas`, or without it the largest height and the largest width
  among the matched pictures. A picture of `h x w` sits unchanged at rows `(H - h) // 2` to `+ h` and columns
  `(W - w) // 2` to `+ w`; the rest of the plane is 0. Nothing is cropped, resampled or rescaled.
- **Label values.** `uint8`. Every pixel of picture `k`'s rectangle is the 1-based position in `classes` of the
  class of the picture's row. The rest of the plane is **0: the fill is no picture and has no class**; inside a
  picture 0 does not occur. The label is the class of the whole picture, not an outline of anything in it: a
  scale bar or data bar inside the picture carries the id too.
- **Rows.** The table is comma separated with a header line (UTF-8, a BOM accepted, quoted cells as Python's
  `csv` reads them); names and cells lose the blanks around them; empty lines are passed over; a row with another
  number of fields than the header raises with its line. A row belongs to the chosen member whose **file name
  without folders, extension included,** equals the row's cell in `image_column` (`micrograph10.png` for
  `…/micrographs/micrograph10.png`). Checked at open:
  - a chosen member without a row raises, with the count and up to 10 names: a picture without a row has no class;
  - two rows for one chosen member raise with their lines; two chosen members with one file name (in two
    folders) raise;
  - a class value on a picture's row that `classes` does not name raises with the value, its rows and its line;
  - **rows of pictures the glob does not choose are passed over**, so a glob may choose part of what the table
    names (`…/*.tif`). The opened label states how many as `rows_passed_over`.
- **Voxel size.** `None`. The pictures of one array need not share a pixel size, and no resolution tag (TIFF) or
  `pHYs` chunk (PNG) is read: in the files this was written for they state a print density (200 per unit, no
  unit), and the scale differs per picture (the table's `micron_bar` / `micron_bar_px`).
- **When, and how much.** Open reads each zip's directory through `io.open` (a zip that cannot be read by range
  is staged whole), and for the label fetches the table whole (`io.fetch`).
  - *`canvas` given:* open reads the first picture's header; plane `k` costs member `k`, its local header and
    data in one read of the zip. The pictures inflate and decode the member whole (a deflated member and a PNG
    cannot be read from the middle) and return the region asked for; the last plane is kept, so crops of one
    plane decode it once. The label decodes no pixel: it inflates the member as far as its header reaches (26
    bytes of a PNG; a TIFF up to the end of its first IFD, which is all of it where the IFD follows the pixels).
    A picture larger than the canvas, or of a kind that is not read, raises when its plane is read. `access` is
    `plane` for both.
  - *`canvas` measured:* open reads every picture's header. A zip whose matched members are half of it or more
    (by compressed size) is first taken whole with `io.fetch`, staged once for the pictures and the label; else
    the headers are read by range in the order the members lie in the zip. A file of a kind that is not read is
    refused at open with the count of files of each kind. The label then touches no file when read (`access:
    chunk`); the pictures are `plane`.

## Params, and how each is chosen

None needs `harness describe`: every choice is listed by the error the snippet raises without it.

| param | needed by | how it is chosen |
|---|---|---|
| `glob` | both | Bind without it: the error lists the zip's folders with their file counts by extension and a first file (`'…/micrographs/': 46 .png, 915 .tif, e.g. …`). The pattern that takes both formats of a folder ends in `*`. The same on the pictures and the label. |
| `canvas` | optional | Leave it out and read the measured canvas from smoke's shapes (y and x); then give that value on both arrays to spare the read of every header at each open. A canvas that is too small raises at the first picture that does not fit. |
| `image_column` | label | Bind without it: the error lists every column of the table with its values. It is the column whose values are file names of the members (`'path' (961 distinct, e.g. 'micrograph1.tif', …)`). A wrong column raises with the members that have no row. |
| `class_column` | label | From the same list: a column of few distinct values, listed with the rows of each. Which of several is the label is the record's to say. |
| `classes` | label | Bind without it: the error lists every value the column holds on the pictures' rows, with its rows. Name all of them, in the record's class order; id = position, from 1. A name no row has is allowed and keeps its id. |

## Known limits

- Grey pictures of 8 bits only (above). Colour pictures, 16-bit samples and stacks need another snippet.
- The label needs every chosen member to have a row. Where some pictures have none, choose the others by glob,
  or use a snippet that leaves such planes out.
- A row is found by the file name alone, so the glob must choose pictures of one folder (or folders whose file
  names differ).
- Measuring the canvas reads every matched member's header, for TIFFs whose IFD follows the pixels every member
  whole: for a large zip give `canvas`.
- The order of planes is by member name; a set whose order is stated elsewhere (a time series) is not this
  snippet's.
- Zip members must be stored or deflated and not encrypted.

## Tested on

`zenodo-23050464-uhcsdb-steel-sem-micrographs` (`examples/`): one zip of 270 MB, 961 pictures (915 TIFF, 46 PNG),
`metadata.csv` as a member of the same zip. All 961 planes of the pictures were compared with an independent
decode of each member (`tifffile`, `imagecodecs`), and all 961 label planes with the table's class of that file,
with `canvas` given and measured.
