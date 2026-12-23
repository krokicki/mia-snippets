# csv-semicolon-zip-member-image-class-jpeg-zip-glob-i1678

Reads the **per-image class column of a delimited table** as a label over the **JPEG members of the zip that
holds the table too**. It is a label-only snippet: the pictures are read by `jpeg-zip-glob` (one zip member per z
plane), and this snippet presents the table on that grid, `zyx uint8`, plane k filled with the class id of
picture k.

It is for a classification set published as one zip: a folder of JPEGs and a table beside them with one row per
picture. Zenodo 10715190 (the Carinthia wafer defects) is `data.zip` with 4,591 `data/images/<uuid>.jpg` and
`data/carinthia.csv`, whose lines are `image_path;file_name;label`: **semicolon separated**, the class a number
1 to 6. The other class-table snippets could not read it: `csv-image-class-jpeg-bmp-nested-zips-canvas-i1312`
finds a table inside the zip but splits on commas only (and puts its pictures on a canvas),
`csv-folder-class-png-zip-canvas-glob-i1095` splits on semicolons but reads PNG headers only, and
`csv-case-class-jpeg-zip-glob-i1626` takes a comma separated table at a plain URL.

- **URLs.** The zip or zips that hold the pictures, written as the paired raw has them: `<zip url>`, or
  `<outer zip url>::<inner zip member>` for a zip nested in another (a glob there stands for every inner zip it
  matches). A url with a pattern for the pictures (`<zip>::<inner zip>::folder/*.jpg`) raises: the pattern is
  `params.glob`.
- **Planes.** The members that `glob` matches (`fnmatch`, `*` also crosses `/`, folder entries left out), sorted
  by name as strings within a zip, the zips in url order: exactly what `jpeg-zip-glob` does with the same urls
  and glob, so plane k of the label is plane k of the raw. One picture gives `yx`, as the raw does.
- **The table** is a member of one of the urls' zips, named by `table`. A header line, then one row per picture;
  UTF-8, a BOM accepted; read with Python's `csv` module, so a quoted cell may hold the separator, quotes and
  line breaks. Header names and cells lose the blanks around them, empty lines are passed over. It is read
  whole through the zip (at most 64 MiB), and `zipfile` checks its CRC.
- **The separator** is `delimiter` (`comma`, `semicolon`, `tab`, `bar`, or the character itself). Left out, it
  is detected: of those four, the ones that occur in the header line are tried, and the separator is the one
  that gives the header at least two columns and every row as many fields as the header. Where none or several
  do, open raises with the header line and what each makes of the table. With a stated separator a row with
  another number of fields raises with its line.
- **A picture's row** is the one whose `image_column` cell is **the end of the picture's member name from a
  folder boundary on**, extension included: `data/images/a.jpg`, `images/a.jpg` or `a.jpg` for the member
  `data/images/a.jpg`. So a column of whole member names and a column of file names both join. Backslashes in
  a cell are read as `/`, a leading `./` or `/` is dropped. **Every picture the glob chooses must have exactly
  one row, and no row two pictures.** Rows of pictures the glob does not choose are passed over. Refused, each
  with numbers and examples: a picture without a row, a picture that several rows fit (the same cell twice, or
  two cells that are both ends of its name), a row that fits several pictures (a file name that is in two
  folders).
- **Ids.** The 1-based position in `classes` of the row's `class_column` value, compared as text after the
  blanks around it are dropped; a whole number in `classes` is its digits, so a column of numbers is named
  `[1, 2, 3]`. An entry of `classes` that is itself a list holds several values of one class. A value listed in
  `unlabelled` gives 0. Every value the chosen pictures have must be in one of the two lists, each value once;
  one that is not raises, it is never silently 0. A value no chosen picture has is allowed and keeps its id. At
  most 255 classes.
- **Height and width** come from the JPEG frame header of the first member (SOF, found by walking the segments
  before it, the member read in 64 KiB pieces only that far). No picture is decoded. A first member that is
  not a JPEG raises.
- **Axes** `zyx` (`yx` for one picture), **dtype** `uint8`, **voxel size** `None` (neither the table nor a JPEG
  header states one).
- **Access** `chunk`: a read touches no file and returns the box it is asked for, filled with the planes' ids.
  `open_array` reads each zip's directory, the table and the start of the first member; there is no request per
  picture. A zip `io.open` cannot read by range (a deflated inner zip) is staged whole, as the raw stages it.

The opened array also has `members` (the picture of each plane, `<zip url>::<member>`) and `classes` (the
values of each id), for a test or a debugging round.

## Choosing params

None of them needs `harness describe`: each error lists what the files offer.

- `glob`: the paired raw's, unchanged. Left out or matching nothing, the error lists the zip's folders with
  their files by extension: `data/*.csv (x1), data/images/*.jpg (x4591)`.
- `table`: left out or not a member, the error lists the members that may be tables (`.csv`, `.tsv`, `.txt`,
  `.tab`, `.dat`) with their sizes: `'data/carinthia.csv' (408627 bytes)`. Which of several is the one with a row
  per picture is the record's to say.
- `delimiter`: leave it out. State it only when the error asks, which shows the header line and, for each
  separator in it, the columns it gives and how many rows have another number of fields.
- `image_column`, `class_column`: left out or not a column, the error lists every column: all its values with
  their row counts when they are at most 12 (the class column is one of those), three examples otherwise (the
  image column is the one whose cells are member names or file names). For `class_column` the list is over the
  rows of the chosen pictures:

  ```
  the table has 4591 rows and the columns 'image_path' (4591 distinct, e.g.
  'data/images/2661734b21874fdf9e35a4319a9e7462.jpg', ...), 'file_name' (4591 distinct, e.g.
  '2661734b21874fdf9e35a4319a9e7462.jpg', ...), 'label' (6 distinct: '1' (x55), '2' (x8), '3' (x4008), '4' (x289),
  '5' (x4), '6' (x227)) (split on ';')
  ```

  Where a table has both a path column and a file name column, the path is the stricter join. A wrong column
  fails: its cells end no member name, so every picture is without a row.
- `classes`, `unlabelled`: without `classes` the error lists every value of the class column on the chosen
  pictures with its number of pictures. Name each value as the table writes it (a whole number as a number; a
  value such as `'01'` or `'1.0'` quoted), in the record's class order; the ids are the positions. A value that
  states no class (an empty cell `''`) goes in `unlabelled`, with the reason.

## Known limits

- The class is the picture's, painted over every pixel of its plane. It says nothing about where in the picture
  anything is.
- Only the first member's header is read. The label has that height and width on every plane; the raw
  (`jpeg-zip-glob`) raises at `read` on a member of another size, the label cannot. A set of pictures of
  differing size needs a canvas reader for raw and label.
- A picture is joined by its name with its extension, compared exactly: no case folding, no name without
  extension, no key cut out of a name. Every chosen picture needs a row; there is no param that lets pictures
  without one through as 0.
- One table, a member of one of the urls' zips; a table at a URL of its own is not taken. The table is UTF-8;
  a table in another encoding (an Excel export in cp1252 with non-ASCII cells) raises.
- The detected separator is one of comma, semicolon, tab and bar; any other single character is stated. A
  decimal comma inside an unquoted cell of a comma separated table is a field boundary, as in any CSV.
- JPEG members only, as the paired raw reads them; the `samples` of a colour raw do not matter to the label,
  which has no c axis.
- Comma, tab and bar tables, a stated separator, a header with two separators, quoted cells, a BOM, rows of
  other pictures, backslash paths, `unlabelled`, grouped `classes`, several zips, a nested zip (stored and
  deflated), stored members, one picture (`yx`), a colour raw and a frame header behind large APP segments were
  exercised on synthetic files only (the example is one plain zip with deflated grey JPEGs, a semicolon table
  with CRLF line ends and a whole join).

## Example

`examples/zenodo-10715190-carinthia-wafer-sem-defects.yaml`: Zenodo 10715190, `data.zip` (133.8 MB). Raw
`zyx (4591, 480, 480)` through `jpeg-zip-glob`, label `zyx (4591, 480, 480)`, both `uint8`.

What open found on the real files: the separator `;` (3 columns, every one of the 4,591 rows 3 fields), 4,591
members and 4,591 rows, every member with exactly one row. Pictures per id:

| id | `label` | pictures |
|---|---|---|
| 1 | 1 | 55 |
| 2 | 2 | 8 |
| 3 | 3 | 4,008 |
| 4 | 4 | 289 |
| 5 | 5 | 4 |
| 6 | 6 (per the record: no defect visible, SEM misaligned) | 227 |

Tested on those files:

- `harness smoke`: ok, raw `[4591, 480, 480]`, label `[4591, 480, 480]`, 1,720,294 bytes fetched (the zip's
  directory, the table and the first member, in 1 MiB blocks the raw's open shares). One warning, that the
  record states no dtype for the label (`unknown`).
- The id of every one of the 4,591 planes, read through the snippet, equals a separate join of the same files
  (the zip listing from `harness list` sorted as strings, the table's text from `harness describe --text` split
  on `;`), with `image_column: image_path` and again with `image_column: file_name`; the members are the raw's
  in the raw's order. Those reads fetched nothing.
- `harness crop --n 4`: 4 of 4 crops, none rejected for content; each crop's label PNG holds the one id the
  table gives its picture (planes 362, 362, 1815, 1517, all class 3).
- Each param left out or wrong raises with the choices quoted above.

On synthetic zips over the harness's range server (not part of this directory): the planes against
`jpeg-zip-glob` on the same urls for one zip, several zips and nested zips; regions of every kind (index, slice,
step, reversed, empty, out of range); stored and deflated members; the four separators detected and stated, a
header that holds two of them, a wrong stated one, rows of uneven length; quoted cells over two lines, a BOM,
blank lines; each refusal of the join and of the class lists with what it names; a frame header behind 300 kB of
APP segments, a first member that is not a JPEG or ends early; and that open reads less than 3 MiB of an 8 MB zip
of 400 members while a read asks the server for nothing.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
