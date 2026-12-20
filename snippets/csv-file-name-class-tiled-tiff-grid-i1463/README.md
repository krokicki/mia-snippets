# csv-file-name-class-tiled-tiff-grid-i1463

Reads the **class a CSV table gives one whole-slide image by its file name** as a label on the
**full-resolution pixel grid of that slide**: a `yx` `uint8` array in which every pixel holds the id of the
slide's class.

It is for a slide-level classification set kept as a table beside its slides:

| file | what it is | read by |
|---|---|---|
| slides, each a tiled TIFF of its own height and width at a plain URL (`a155cf.ome.tiff`, ..., OME-TIFF) | the images | `tiff-tiled-http`, one raw per slide, `cyx` |
| one CSV with a row per slide: a column with the slide's file name, a column with its class (`GT,file_name`, `luad,dfa642.ome.tiff`, ...) | the annotation: a class per slide | this snippet, one label per slide, `yx` `uint8` |

Written for Zenodo 12818228 (Kludt et al., NSCLC biopsy cases WNS, part 2): 70 OME-TIFF slides and
`OWN_WNS_BX_v1_anon_PARTS_1_AND_2.csv`, whose 141 rows name the slides of this deposit and of its sibling
(Zenodo 12818177) by file name. The earlier class-table snippets read their images from an archive
(`csv-image-class-tiff-zip-canvas-glob-i1071` and its kind) or find a slide's row by a case number
(`csv-case-class-svs-grid-i1226`).

## What it reads

- **URLs.** Two, in any order: the table and the one slide this array is the label of. The slide is the url
  whose file starts as a TIFF does (classic or BigTIFF, either byte order); the other is the table. Plain urls
  or zip members (`<zip url>::<member>`); a file that cannot be read by range is staged whole with `io.fetch`.
  Two slides, no slide, or another number of files raise.
- **One array per slide.** Slides differ in shape, so a set of them is not a stack: bind a label per slide,
  each with the table's url and its slide's, `pairs_with` the raw that reads the same slide.
- **Grid.** `ImageLength` x `ImageWidth` of **level 0 of series 0** as `tifffile` lists the file's series: the
  page `tiff-tiled-http` reads (the first image of an OME-TIFF's header, else the first page), so the label has
  its raw's shape outside `c`. Only the TIFF header, the IFDs of that series and the OME-XML are read; no pixel
  is decoded. The page need not be tiled for the label, but the raw's snippet reads tiled pages only.
- **The table.** Text with a header row, the delimiter being the one of `,` `;` tab `|` the header holds most
  often; UTF-8 (a BOM is not part of the first header), else Latin-1; LF or CRLF line ends; quoted cells as
  Python's `csv` reads them. Header names and cells lose the blanks around them. Columns without a header are
  not read, and rows without a value are no rows. At most 16 MiB.
- **The slide's row.** The row whose `image_column` cell is the slide's file name, extension included, spelled
  exactly (case matters); a cell with folders before the name (`part2/a155cf.ome.tiff`, `/` or `\`) is compared
  by what follows them. The slide's file name is `name`, or without it the last path part of the slide's url
  (query and fragment left out, percent escapes decoded) or of the zip member; for a Zenodo API url
  `.../files/<name>/content` it is `<name>`.
- **Rows of other slides are allowed.** The table may list more slides than are bound (here it lists two
  deposits): only the row of the slide at hand is used. Their names and classes are not checked.
- **Values.** Every pixel is the 1-based position in `classes` of the row's `class_column` cell: with
  `classes: [luad, lusc]` a `luad` slide is 1 everywhere and a `lusc` slide 2 everywhere. Values are compared
  as text, exactly as the table spells them (`luad` is not `LUAD`). **0 is never written**: the class belongs
  to the whole slide, so it lies on background glass as on tissue, and this label says nothing about where the
  tumour is.
- **Refused**, when the array is opened, each with what the table offers:
  - `image_column` or `class_column` left out or not the header of exactly one column, or both the same
    column: every column with a header, with its values and the rows of each (a column of many values with
    their number and three examples);
  - `classes` left out, empty, longer than 255, or with a repeated or empty entry: the class column's values
    with their numbers of rows;
  - a slide without a row: the name that was looked for and the names the column holds (the first 40, and how
    many there are);
  - a slide whose rows (several with its name) give different classes: the lines and the classes;
  - a slide whose class `classes` does not name, an empty cell included: the value, its line and the column's
    values with their rows.
- **When, and how much.** `open_array` reads the table whole and the slide's header by range. `io` fetches in
  1 MiB blocks, so what a slide costs is the blocks that hold its TIFF header, its first IFD with the tile
  tables `tifffile` reads beside the tags, and its OME-XML: 3,085,336 B of `a155cf.ome.tiff` (3.5 MB of
  `f259c6.ome.tiff`, 4.0 MB of `c5f59b.ome.tiff`) and the 3,117 B table, measured with the label alone.
  Those are the blocks `tiff-tiled-http` fetches when it opens the same slide, so in a job with both the label
  adds the table only: opening the raw after the label fetched nothing. `read` touches no file and builds the
  box it is asked for; any int, slice, step and direction is read, and an index outside the array raises
  `IndexError`. `access` is `chunk`.
- **Voxel size.** The slide's, as `tiff-tiled-http` states it: the first OME image's `PhysicalSizeY` and
  `PhysicalSizeX` with their units, in nm; `None` for a TIFF that is not OME or does not state them.

The opened array also has `classes` (the values in id order) and `name` (the file name its row was found by),
for a test or a debugging round.

## Params

`image_column`, `class_column` and `classes` are needed, and each is chosen from this snippet's own errors with
no other tool: leave one out (or get it wrong) and `harness smoke` reports what the table offers. No param needs
`harness describe`'s format parsers.

- `image_column`: the header of the column that holds the slides' file names. Left out, the error is e.g.
  `params.image_column is needed ... the table ... has 141 data rows and the columns (each with its values and
  their rows): 'GT': 'luad' (x89), 'lusc' (x52); 'file_name': 141 distinct values, e.g. 'd3aa76.ome.tiff',
  'c84957.ome.tiff', '6191d4.ome.tiff'`. It is the column whose values look like the slides' file names.
- `class_column`: the header of the column that holds the class, from the same list: the column with a few
  values, each on many rows. Which of several such columns is the label is the record's to say.
- `classes`: the class column's values in id order, each once, as the table spells them. Left out, the error
  lists them with their rows (`Column 'GT' holds 2 distinct values, each with its rows: 'luad' (x89), 'lusc'
  (x52)`). **Give every slide of a dataset the same list**, so that an id is one class on all of them; the
  snippet opens one slide at a time and cannot check that. A listed value the slide at hand does not have is
  allowed. Say in the binding's reasons what each value means and where that is written.
- `name`: only for a slide whose url does not end in the file name the table knows it by (a download url with
  an id in place of the name): the slide's cell of `image_column`. A name no row has raises with the names the
  column holds. Say in the reasons where the pairing of slide and row is written.

## Limits

- A slide-level class only. Tables with regions, boxes or points are other snippets'.
- The row is found by file name, compared exactly. A table keyed by a case number is
  `csv-case-class-svs-grid-i1226`'s; a table that names its slides without their extension, or in another
  case, needs `name` on every label.
- The table says which slides exist only by name: this snippet lists no deposit. A binding names each slide's
  url itself, and a slide of the table that is not bound gets no array.
- One class column per array, and one class per slide; a slide whose rows disagree is refused, not resolved.
- The grid is that of level 0 of series 0, as for `tiff-tiled-http`. Paired with a raw that another snippet
  reads from another page, the shapes differ and the harness refuses the label.
- The label is as large as the slide (25116 x 30452 for the smallest slide here) and constant: a region is
  built in memory when it is read, so a read of a whole slide is up to several GiB of one value. The harness
  asks a `chunk` array for the boxes of its crops.
- Tested on OME-TIFF (BigTIFF, one top-level page of 512 x 512 JPEG tiles) at plain Zenodo API urls. Classic
  TIFF, TIFFs without an OME header, zip members, staged files and the other table variants (`;` and tab
  delimiters, quoted cells, Latin-1, cells with folders) were tested on synthetic files only.

## Example

`examples/zenodo-12818228-nsclc-wns-biopsy-subtyping-wsi-part2.yaml`: two of the deposit's 70 slides, one of
each class, each read by `tiff-tiled-http` and labelled by this snippet with `image_column: file_name`,
`class_column: GT`, `classes: [luad, lusc]`.

| slide | row | raw (`cyx` uint8) | label (`yx` uint8) | pixel size y, x (nm), label and raw |
|---|---|---|---|---|
| `a155cf.ome.tiff` | `luad` (line 50) | 3 x 25116 x 30452 | 25116 x 30452, all 1 | 230.4732, 230.4732 |
| `f259c6.ome.tiff` | `lusc` | 3 x 40106 x 35281 | 40106 x 35281, all 2 | 230.5157, 230.4732 |

`harness smoke` on this binding passes (it warns only that the label's `uint8` is not the record's `unknown`,
the dtype the record gives the CSV). A third slide, `c5f59b.ome.tiff` (`lusc`, 61219 x 78485), was opened the
same way outside the binding: on all three the label has its raw's height, width and pixel size. The record
names one slide's url only; which of the table's 141 names are this deposit's it does not say (the table also
lists the sibling deposit, Zenodo 12818177), so the binding holds the record's sample slide and one slide of
the other class, whose url was checked to exist.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
