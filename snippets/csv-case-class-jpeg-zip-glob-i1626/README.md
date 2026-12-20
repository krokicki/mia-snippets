# csv-case-class-jpeg-zip-glob-i1626

Reads the class that a CSV table gives a **case** as a label over the **many pictures of that case** in a zip.
It is a label-only snippet: the pictures are read by `jpeg-png-zip-rgb-glob` (`zcyx`, one zip member per z
plane), and this snippet presents the table on that grid, `zyx uint8`, plane k filled with the class id of the
case that member k belongs to.

It is for a deposit of patches cut from slides where the table has one row per case, not per patch, and a
patch's file name carries its case: Zenodo 6550925 (PatchGastricADC22) has `patches_captions.zip` with 262,777
`patches_captions/<case id>_<patch id>.jpg` and `captions.csv` with the columns `id`, `subtype`, `text` and 991
rows. The snippets that read a class per image from a table want one row per image
(`csv-image-class-png-zip-glob-i948`, `tiff-rgb-zip-csv-class-row-rules-i1416`: "a row is one image's") or read
every picture's header at open; here 262,777 members share 991 rows and open reads one picture header.

- **URLs.** The table, one url ending `.csv` (a query or a trailing `/content` aside), and the zip or zips that
  hold the pictures, written as the paired raw has them: `<zip url>`, or `<outer zip url>::<inner zip member>`
  for a zip nested in another (a glob there stands for every inner zip it matches). The order of the table
  among them does not matter; the zips keep their order. A url that ends in a pattern for the pictures
  (`<zip>::folder/*.jpg`) raises: the pattern is `params.glob`, so that the url is the zip, one download.
- **Planes.** The members that `glob` matches (`fnmatch`, `*` also crosses `/`, folder entries left out), sorted
  by name as strings within a zip, the zips in url order: exactly what `jpeg-png-zip-rgb-glob` does with the
  same urls and glob, so plane k of the label is plane k of the raw. `count`, when given, must be their number.
- **The table.** Comma separated with a header line, read with Python's `csv` module, so a quoted field may
  hold commas, quotes and line breaks; UTF-8, a BOM accepted. Header names and cells lose the blanks around
  them, empty lines are passed over, and a row with another number of fields than the header raises with its
  line. It is fetched whole (at most 256 MiB).
- **A member's row.** `key_regex` is matched against the member's whole name, folders included, and its one
  group is the member's key; the member's row is the one whose `key_column` cell equals the key. Many members
  may have one key. The regex must match every chosen member, and a key is on one row: a key that two rows hold
  raises with their lines.
- **The join is counted whole at open**, since the planes of 262,777 members cannot be looked at one by one:
  the number of members whose key no row holds must be `members_without_row` and the number of rows whose key no
  member has must be `rows_without_member`, both 0 when left out. Any other number raises with the counts
  (members, keys, rows, members with and without a row, rows with and without members) and examples. A binding
  that states the number accepts it: such members are planes of 0, such rows are passed over.
- **Ids.** The 1-based position in `classes` of the row's `class_column` value, compared as text; an entry of
  `classes` that is itself a list holds several values of one class. A value listed in `unlabelled` gives 0.
  `classes` and `unlabelled` together must name exactly the values the column holds (over all rows), each once.
  At most 255 classes.
- **Height and width** come from the header of the first member: a JPEG's frame header (SOF, found by walking
  the segments before it, the member read in 64 KiB pieces only that far) or a PNG's IHDR, since the paired raw
  reads either by its first bytes. No picture is decoded.
- **Axes** `zyx`, **dtype** `uint8`, **voxel size** `None` (neither the table nor a JPEG header states one).
- **Access** `chunk`: a read touches no file and returns the box it is asked for, filled with the planes' ids.
  `open_array` reads the table, each zip's directory and the start of the first member; there is no request per
  picture.

## Choosing params

None of them needs `harness describe`: each error lists what the files offer.

- `glob`, `count`: the paired raw's, unchanged. Without `glob` the error lists the zip's folders with their
  files by extension.
- `key_column`, `class_column`: without either, the error lists every column of the table: its values with
  their row counts when they are few (the class column is one of those), three examples otherwise (the key
  column is the one whose cells are found in the member names).
- `key_regex`: without it, the error shows the first member names beside cells of the key column. Write the
  member name as a regex with one group around the part that is the cell
  (`patches_captions/([0-9a-f]{32})_[0-9a-f]+\.jpg`); any other bracket is `(?:...)`. A regex that leaves
  members unmatched raises with their number and examples; one that takes the wrong part raises through the
  join count, which shows the first member and the key taken from it.
- `classes`, `unlabelled`: without `classes` the error lists every value of the class column with its rows and
  their members. Name each value as the table writes it, in the record's class order; the ids are the positions.
  A value that is not one class (two diagnoses in one cell, an empty cell `''`) is either a class of its own or
  goes in `unlabelled`; say which and why in the reasons.
- `members_without_row`, `rows_without_member`: leave them out. When the join is not whole, the error gives the
  numbers and examples; state a number only when those members truly have no class, or those rows' pictures are
  truly not in the zip, and give the reason.

## Known limits

- The class is the case's, painted over every pixel of every patch of the case. It says nothing about what one
  patch shows or where in it.
- Only the first member's header is read. The label has that height and width on every plane; the raw raises at
  `read` on a member of another size, the label cannot.
- The planes follow `jpeg-png-zip-rgb-glob` without its `numbers` param: a raw bound with `numbers` has fewer
  planes than this label, and the harness refuses the pair.
- A member's key comes from its name only (one regex, one group), and is compared with the cell exactly, after
  blanks around both are dropped: no case folding, no number parsing, no key built from two parts of a name.
- One table, comma separated. A table inside a zip is taken as `<zip>::<member>.csv` and fetched as `io.fetch`
  stages a member.
- Opening costs each zip's directory: 38.7 MB for the example's 262,777 members, the same blocks the raw's open
  reads.
- Several zips, a nested zip, deflated members, a table inside a zip, a PNG first member, a frame header behind
  large APP segments, grouped `classes`, and the two `..._without_...` counts above 0 were exercised on synthetic
  files only (the example is one plain zip with stored JPEG members and a whole join); `unlabelled` was also
  run on the example's files.

## Example

`examples/zenodo-6550925-gastric-adc-captions-he.yaml`: Zenodo 6550925, `patches_captions.zip` (7.2 GB) and
`captions.csv` (264,506 B). Raw `zcyx (262777, 3, 300, 300)`, label `zyx (262777, 300, 300)`, both `uint8`.

What open counted on the real files: 262,777 members, 991 keys, 991 rows; every member has a row and every row
has members (2 to 1,860 per case). Members per id:

| id | `subtype` | rows | members |
|---|---|---|---|
| 1 | Well differentiated tubular adenocarcinoma | 283 | 60,490 |
| 2 | Moderately differentiated tubular adenocarcinoma | 265 | 73,336 |
| 3 | Papillary adenocarcinoma | 135 | 37,454 |
| 4 | Moderately to poorly differentiated adenocarcinoma | 81 | 24,378 |
| 5 | Poorly differentiated adenocarcinoma, non-solid type | 78 | 21,080 |
| 6 | Poorly differentiated adenocarcinoma, solid type | 67 | 24,379 |
| 7 | Well to moderately differentiated tubular adenocarcinoma | 61 | 18,775 |
| 8 | Signet ring cell carcinoma | 17 | 2,046 |
| 9 | Mucinous adenocarcinoma | 3 | 752 |
| 10 | Poorly differentiated adenocarcinoma, solid type. Moderately differentiated tubular adenocarcinoma. | 1 | 87 |

Tested on those files:

- `harness smoke`: ok, raw `[262777, 3, 300, 300]`, label `[262777, 300, 300]`, 38,927,891 bytes fetched (the
  zip's directory, the table and the first member; the raw alone is 38,663,385). One warning, that the record
  states no dtype for the label.
- The id of every one of the 262,777 planes, read through the snippet, equals a separate join of the same files
  (the zip listing from `harness list`, the table through `csv.DictReader`, the key as the file name up to its
  first `_`). That read fetched nothing.
- `harness crop --n 4`: 4 of 4 crops, none rejected for content; each crop's label is the one id of its
  member's case (checked against the table for the four members).
- With the tenth value in `unlabelled` in place of `classes`, its 87 planes are 0 and the others unchanged.

On synthetic zips over the harness's range server (not part of this directory): the planes against
`jpeg-png-zip-rgb-glob` on the same urls for one zip, several zips and nested zips; regions of every kind (index,
slice, step, empty, out of range); stored and deflated members; that open asks for no member but the first; the
frame header behind 300 kB of APP segments, a PNG first member, a member that is neither; a table that is a zip
member, with a quoted field over two lines; and each refusal with the choices it lists.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
