# jpeg-zip-ecotaxa-tsv-class-canvas-glob-i1479

The class an EcoTaxa table gives each JPEG that a glob picks from the members of a zip, as a label for pictures
that **differ in height and width**: one member per z plane (`zyx`, `uint16`), every plane a canvas of `canvas`
(height, width). Plane k holds the id that `classes` gives the class name of picture k's row, on the pixels
picture k occupies in the centre of its plane, and 0 on the canvas around it. It reads no picture.

It is the label of the planes `jpeg-zip-colour-canvas-glob-i726` reads. Given that array's urls and its `glob`,
`canvas`, `count`, `skip_larger`, `skip_fitting` and `staged`, it chooses the same members in the same order and
puts each id where that snippet puts the picture: rows `(H - h) // 2` to `(H - h) // 2 + h`, columns
`(W - w) // 2` to `(W - w) // 2 + w`, for a picture of h x w on a canvas of H x W.

Written for `zenodo-24191908-planktoscope-baltic-zooplankton` (issue #1479): 2,413 PlanktoScope object crops in
seven station zips, each zip one folder with its JPEGs and `ecotaxa_<sample>.tsv`, the table EcoTaxa exports,
whose column `object_annotation_category` is the only annotation. The class-table readers of the catalog want a
comma separated table, fixed column names (`image_fn`, `label`), PNG or TIFF pictures, or place the picture at
the top left; none skips EcoTaxa's line of column types.

## What it reads

- **urls**: each names one zip, as `jpeg-zip-colour-canvas-glob-i726` takes it: a plain `<zip url>`, or
  `<outer zip url>::<inner zip member>` for a zip nested in another (an outer member glob is expanded with
  `io.expand`). Several zips are concatenated in binding order; a zip named twice raises. The pictures are
  `glob` and the table is `table`, never a second `::` part: a url with two `::` raises and says so.
- **the members**: those of each zip that `glob` matches (fnmatch, case-sensitive, `*` also crosses `/`), stored
  or deflated, sorted by member name as strings (`a_10.jpg` before `a_2.jpg`); member k is plane k. Folder
  entries are never members. Then the size params of the raw leave out what they leave out there
  (`skip_fitting`, `skip_larger`).
- **the size of a picture**: the height and width of its JPEG frame header (SOF0 to SOF15), found by walking the
  segments before it in the first 4,096 bytes of the member, or in the whole member where the header lies later
  (behind an EXIF block or a colour profile). Nothing is decoded. The number of components and the bit depth
  are not judged: the raw's reader does that.
- **the table** (`table`): one member of each zip, in that zip. Tab separated text, UTF-8 with or without a byte
  order mark (Latin-1 where it is not UTF-8, which EcoTaxa also takes), cells quoted with `"` or not, lines
  ending LF or CRLF:
  - line 1 names the columns;
  - line 2 is skipped where every cell of it is `[t]` or `[f]`, the column types an EcoTaxa table carries (all
    seven tables of the example do); a table without that line is read from line 2;
  - every other line that is not blank is a row, and must have as many cells as line 1.
- **the picture of a row**: the cell of `image_column` (`img_file_name`), a path from the table's folder:
  `a.jpg` in `set/ecotaxa_set.tsv` is the member `set/a.jpg`. Rows that name files the glob does not match are
  ignored (the pictures of another array); a matched picture that no row names raises. Two rows may name one
  picture (EcoTaxa lists every image of an object) where they give it the same class; two classes raise.
- **the class of a row**: the cell of `class_column` (`object_annotation_category`), without the spaces around
  it. `classes` gives its id. An empty cell is no class: the plane is 0.
- **the array**: `zyx` `uint16`, `(members, canvas height, canvas width)`; `z` is there for one member too, as
  the raw has it. `access` is `plane`, as the raw's; `voxel_size_nm` is None (a JPEG's JFIF density is a print
  size, and no cell of the table is read as a pixel size: the example's `process_pixel` has no unit).

`open_array` reads each zip's directory and its table, checks `glob`, `table`, the columns and `classes` against
them, and then reads the frame header of every member the glob matches. By range these are the table and runs
of the zip (members closer together than 1 MiB in one request of at most 64 MiB), the runs the raw's open reads,
so `io` holds them once for both arrays; from a staged zip they are local reads. `read` fetches nothing: every
size is known, and a region is built from numbers. A zip that cannot be read by range (a deflated member of an
outer zip, a server without Range) is staged whole with `io.fetch`, once per job, as `staged: true` asks for any
zip.

## Params, and how each is chosen

No param needs `harness describe`: each error of `harness smoke` says what the zip offers. The size params are
those of the raw this label pairs with, copied.

- `glob`: the `glob` of the raw, anchored at a folder (`COMBINE3_leg1_2025_*/*.jpg`). Without it, or when it
  matches nothing, the error lists the zip's folders with the number of files of each ending and a first file:
  `no member of <url> matches params.glob 'x/*.jpg'; its 5 members lie in the folders 's/' (4 .jpg, 1 .tsv;
  e.g. s/a_1.jpg)` (at most 40 folders, then their number).
- `table`: the table's member name, or a pattern that exactly one member of each zip matches
  (`*/ecotaxa_*.tsv`), which is what several zips with a table each need. Without it, or when it matches no
  member or several, the error lists the zip's table members: `params.table is required: ...; got None. Of
  <url>, the zip's .tsv, .txt, .csv and .tab members are ['COMBINE3_leg1_2025_GF1_WP-2_monitoring/ecotaxa_
  COMBINE3_leg1_2025_GF1_WP-2_monitoring.tsv']`. A member that is not tab separated text raises and shows how
  it starts.
- `image_column`, `class_column`: leave them out for an EcoTaxa table (`img_file_name`,
  `object_annotation_category`). A name the first line does not have raises with the columns it has (the first
  40): `... has 0 columns named 'label' (params.class_column, the column that holds each row's class name); its
  first line names 93 columns: 'img_file_name', 'img_rank', 'object_id', ...`.
- `classes`: a list of class names, which get the ids 1, 2, ... in its order, or a mapping of names to ids (0 to
  65535; 0 leaves a class unlabelled, two names may share an id). Bind without it, or with `{x: 1}`, and the
  error lists every class name the rows of the matched pictures hold with its number of rows, and then the names
  as a list to paste:
  `the column 'object_annotation_category' holds 30 class names in the 2413 rows of the pictures that
  params.glob 'COMBINE3_leg1_2025_*/*.jpg' matches (rows of each): 'Acartia' (174), 'Bosmina' (16), ... As a
  list: classes: ["Acartia", "Bosmina", ...]`.
  Every name those rows hold needs an entry; names they do not hold are allowed. So take the names over all
  the zips of a deposit (bind them all as urls once, or join the errors of each) and give the same list on
  every label: an id then means one class in every array.
- `canvas`, `count`, `skip_larger`, `skip_fitting`: the raw's values. Without `canvas` the error states the range
  of the heights and widths, the most frequent sizes, the tallest and the widest file and the smallest canvas
  that holds them all; the raw's own error for a missing canvas also counts the size classes, so choose them
  there. A picture larger than the canvas raises unless `skip_larger` is true, and a wrong `count` raises with
  the number found.
- `staged`: the raw's value.

## What the label means

- The id is the class of the **whole picture**, painted over the picture's rectangle. It is not an outline of the
  object: the background inside the crop carries the id too. The 0 around it is the canvas, which the raw fills
  with its `fill`.
- A crop of 256 x 256 drawn on a plane therefore shows one id and, where it reaches past the picture, 0.
- The planes are independent pictures. z is the order of the member names, zip after zip, and says nothing about
  time or depth.

## Known limits

- Tab separated tables only. A comma separated table raises (`its first line has no tab`); the catalog's CSV
  class readers take those.
- One table per zip, inside the zip, and a row's picture is named from the table's folder. A table at a url of
  its own, or one whose names are relative to another folder, is not read.
- A matched picture without a row raises; there is no param that leaves such planes 0. Narrow the glob instead.
- No column chooses rows. A table whose `object_annotation_status` mixes `validated` with `predicted` rows is
  read whole, predictions included: check that column before calling the label manual (the example's rows are
  all `validated`).
- Open reads the start of every matched picture, as the raw's open does (see that snippet's README); each array
  of a binding reads the headers again, from the job's cache: 2 s per array for the example's 2,413 pictures.
- On the real data: deflated members of plain zip URLs, staged and by range, tables with a byte order mark,
  quoted cells, LF line ends and the type line, `classes` as a list. Tables without a type line, without a byte
  order mark, unquoted, with CRLF line ends or in Latin-1, `classes` as a mapping, stored members, a zip that
  must be fetched whole, pictures in subfolders of the table's folder and every error path were exercised on
  synthetic zips only. Nested zips are read by the code this snippet shares with
  `jpeg-zip-folder-class-canvas-glob-i1373` and were not exercised here.

## Example

`examples/zenodo-24191908-planktoscope-baltic-zooplankton.yaml`: Zenodo 24191908, seven station zips (2.8 to
19.1 MB, 60.3 MB together), each one folder of colour JPEG crops and an EcoTaxa table of 93 columns with one row
per JPEG. The record states the url of two zips; the names of all seven are from the Zenodo record's file list.

Measured on all files: 2,413 JPEGs, three components of 8 bits, 84 to 2286 pixels high and 95 to 2544 wide; every
table has the type line; `object_annotation_status` is `validated` in every row and `img_rank` is 1; 30 class
names over the seven tables (14 to 22 in one table), from `Synchaeta monopus` (947 pictures) to four names with
one picture.

The pictures are bound as 15 raws, the size classes of the steps 256, 512, 1024 and the largest picture's side
that hold a picture, each over all seven zips, and 15 labels of this snippet with the same size params and one
class list (planes per class; rows are canvas height, columns canvas width):

| height \ width | 256 | 512 | 1024 | 2544 |
|---|---|---|---|---|
| 256 | 172 | 390 | 21 | 1 |
| 512 | 320 | 751 | 144 | 14 |
| 1024 | 7 | 95 | 254 | 75 |
| 2286 | 0 | 7 | 51 | 111 |

The class [2286, 256] holds no picture and is not bound. The arrays are 30% to 69% fill; one canvas for all
would be 95% fill.

Tested on the real zips, from `zenodo.org`:

- All 2,413 label planes were read through the loader and the harness's `IO` (the whole plane, a 256 x 256
  region and, per array, a range of planes) and compared with a separate reading: the zips decoded with
  `imagecodecs`, the tables split on tabs without the `csv` module, the size classes chosen from the decoded
  sizes. Every plane holds its row's id on the rectangle where the picture lies and 0 elsewhere, every picture
  is in exactly one array, and all 30 ids occur. Every seventh plane of each raw was compared too: the picture
  lies where the label says.
- Station XVI by range from an empty cache (`staged` left out, canvas [1496, 1913], 168 planes): equal to the
  staged reading on every plane; 2,849,017 bytes fetched, the zip's size, since its members lie closer together
  than `io`'s blocks.
- `harness smoke` from an empty cache: ok, 15 raw and 15 label shapes, equal pairwise, 60,303,903 bytes fetched
  (the seven zips, once), 5 min, nearly all of it Zenodo's download; no error, and one warning per label,
  `dtype uint16 is not the record's ['unknown']` (the record does not state a label dtype).
- `harness crop --n 4` and `--n 16` made 4 of 4 and 16 of 16 crops (5 draws rejected for content in the first,
  5 for overlap in the second, none as unlabelled), and `harness verify` passed every crop, run with the
  deposit's licence (CC-BY-4.0, from the Zenodo record) added to the record: the issue's record block has none,
  and verify asks for one. In the crops looked at, the label is 0 exactly where the raw is fill and one id
  elsewhere. Most crops come from the arrays with the largest canvases, as the raw snippet's README explains.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
