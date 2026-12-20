# csv-image-class-jpeg-bmp-nested-zips-canvas-i1312

Reads the **per-image class column of a CSV table** as a label over **JPEG and 24-bit BMP images** where the
images and the table lie **in one zip, or in zips nested in it**, on the canvas planes of the snippets that read
those images: plane `k` holds the class of image `k` on the pixels image `k` occupies, and 0 around them.

It is for a classification set packed as one archive, often a zip inside the zip a repository serves:

| file | what it is | read by |
|---|---|---|
| JPEGs of differing height and width | images | `jpeg-nested-zips-colour-canvas-glob-i1109`, `zcyx`, each image in the centre of a canvas |
| uncompressed 24-bit BMPs | images | `bmp-png-tiff-zip-canvas-mixed-samples-i944` with `rgb: true`, `zcyx`, the same placement |
| a CSV beside them: one row per image, a column with the image's path, columns with what was scored | the annotation | this snippet, `zyx` `uint8` |

`csv-image-class-tiff-zip-canvas-glob-i1071` does the same for TIFF members with the table at a url of its own;
it cannot reach a table inside a nested zip, reads no JPEG or BMP, and wants the table and the images to be the
same set.

## What it reads

- **URL.** One: the zip that holds the images and the table, written as the paired raw's url is: a plain zip
  url, or `<outer zip url>::<inner zip member>` (at most one `::`).
- **`glob` and `table`** go on from that zip with one `fnmatch` pattern per zip level, the levels separated by
  `::` (`*` also crosses `/`, never `::`): every pattern but the last chooses zips among the members of the zip
  above, the last one the files. A pattern without `::` chooses in the url's zip itself. So the two ways to bind
  the same images give the same planes:

  | raw's snippet | url | `glob` | `table` |
  |---|---|---|---|
  | i1109 | `<outer>` | `*/set.zip::set/2PN/*.jpg` | `*/set.zip::set/metadata.csv` |
  | i944 | `<outer>::<folder>/set.zip` | `set/2PN/*.bmp` | `set/metadata.csv` |

  macOS sidecars (`__MACOSX/`, `.DS_Store`, `._*`) are never matched.
- **Zips.** A zip `io` can address (the url's zip, and a member zip of a plain url's zip) is read through `io`
  at that address, by range where it can be and staged whole where it cannot (a deflated member): the address
  the raw's snippet reads, so both use one staged file. A zip nested deeper is inflated in memory from the zip
  around it for as long as the walk is in it.
- **Planes.** Every match of `glob` is one z plane and must be a JPEG or a BMP by its first bytes. The order is
  the raw's (`order`): by nested path with names compared as strings (`path`, i1109), or by base name without
  extension with digit runs compared as numbers (`number`, i944 without a `key`). Left out, both orders must be
  the same, as they are for zero padded names; where they differ open fails and names the first plane at which
  they do.
- **Canvas.** `[height, width]` of every plane: `canvas`, or the largest height and the largest width among the
  images (what i944 measures, and the smallest canvas i1109's error states). Sizes come from the headers: a
  JPEG's frame header (SOF; the first 4096 bytes of the member, the whole member where it lies later) and the
  first 54 bytes of a BMP. No pixel is decoded.
- **Rows.** The table is comma separated with a header line (UTF-8, a BOM accepted, quoted cells as Python's
  `csv` reads them; names and cells lose the blanks around them; a row with another number of fields raises
  with its line). A row is an image's when its cell in `image_column` is **the end of the image's member name
  from a folder boundary on**, extension included: `2PN/P001_E01_2PN.bmp`, or `P001_E01_2PN.bmp`, for the member
  `2PN_Embryo_Day_2/2PN/P001_E01_2PN.bmp`. Backslashes in a cell are read as `/`, a leading `./` or `/` is
  dropped. **Every image the glob matches must have exactly one row.** Rows of images the glob does not match
  are passed over: one table serves the several arrays of a binding. Refused, each naming what it found: an
  image without a row, an image that two rows fit, a cell that two rows have.
- **Values.** `uint8`. Image `k`, of `h x w`, occupies rows `(H - h) // 2` to `+ h` and columns `(W - w) // 2`
  to `+ w` of its plane, where both raw snippets put its pixels. Every pixel of that rectangle is the 1-based
  position in `classes` of the image's value in `class_column`; the rest of the plane is **0, the fill**. An
  image whose value is named in `unlabelled` (an empty cell: nothing was recorded) has no class and is **0 on
  its whole plane**. A value that neither list names is an error, never silently 0.
- **Cost.** `open_array` reads the zips' directories, the table and every image's header (in a range-read zip,
  headers that lie close together in one request). `read` touches no file: `access` is `chunk`. Any int, slice,
  step and direction is read; an index outside the array raises `IndexError`.
- **Voxel size.** `None`: a class table has none, and the raw's snippets state none.

The opened array also has `classes` (the names in id order) and `members` (the image of each plane by its nested
path), for a test or a debugging round.

## Params

Each is chosen from this snippet's own errors: leave one out (or get it wrong) and `harness smoke` reports what
the files offer. No param needs `harness describe`'s format parsers.

- `glob`: the glob the paired raw is bound with (for an i944 raw bound with `<outer>::<inner zip>`, that glob as
  it is). Left out or matching nothing, the error lists every file below the url's zip as such patterns:
  `'<folder>/2PN_Embryo_Day_2.zip::2PN_Embryo_Day_2/2PN/*.jpg' (256 files; e.g. …/P032_E01_2PN.jpg)`.
- `table`: left out, matching nothing or several files, the error lists the `.csv` files by nested path:
  `its .csv files are '…::2PN_Embryo_Day_2/metadata.csv', '…/patients.csv', '…/splits.csv'`. The one with a row
  per image is the record's to say.
- `image_column`: left out or not a column, the error lists the table's columns, each with all its values and
  their row counts when they are at most 12, else the number of distinct values and three examples:

  ```
  the table has 776 rows and the columns 'patient_id' (100 distinct, e.g. 'P001', 'P002', 'P003'), ...,
  'file_name' (776 distinct, e.g. '2PN/P001_E01_2PN.bmp', '2PN/P001_E02_2PN.bmp', 'Day2/P001_E01_D2.bmp'), ...,
  '2pn_degree' (7 distinct: '' (x389), '0PN' (x17), '1PN' (x10), '2-cell' (x2), 'Z1' (x68), 'Z2' (x113), 'Z3'
  (x177)), ..., 'embryo_grade' (5 distinct: '' (x389), '0' (x3), '1' (x272), '2' (x90), '3' (x22))
  ```

  It is the column with as many distinct values as rows and paths as values. A wrong one fails: a column with
  repeated cells is refused, and one whose cells end no member name leaves every image without a row.
- `class_column`: left out or not a column, the same list **over the rows of the images the glob matches**, so
  a column filled in only for other images shows as one empty value:

  ```
  of the table's 776 rows, the 132 of the images params.glob matches hold the columns ..., 'stage' (1 distinct:
  'Day2' (x132)), ..., '2pn_degree' (1 distinct: '' (x132)), ..., 'blastomere_count' (6 distinct: '2' (x11), '3'
  (x21), '4' (x62), '5' (x21), '6' (x16), '7' (x1)), ..., 'embryo_grade' (3 distinct: '1' (x88), '2' (x35), '3'
  (x9))
  ```

  Which of several columns of few values is the label is the record's to say; several columns are several
  labels of one raw, each with its `label_key`.
- `classes`: the values that are classes, in class id order (text, or whole numbers for a column of codes; each
  once, none empty, at most 255). Left out:

  ```
  params.classes is needed, ...; on the 256 rows of the images params.glob matches, column '2pn_degree' holds 7
  distinct values, each with its rows: '' (x1), '0PN' (x6), '1PN' (x8), '2-cell' (x1), 'Z1' (x40), 'Z2' (x71),
  'Z3' (x129) ('' is an empty cell)
  ```

  A list that leaves a value out is refused with the value, its rows and its first line. A name that no matched
  image has is allowed and keeps its id, so the arrays of one binding share one list and the same ids. The
  order is the binding's choice: take the record's class order and say so in `reasons`.
- `unlabelled` (optional): the values that state no class, e.g. `['']` for an empty cell. Such an image is 0
  throughout. Use it only for what the source calls missing, with the reason; a set in which no image has a class
  (a column of the other stage) is refused.
- `canvas`, `count` (optional): those of the paired raw. A raw with `canvas` and a label without can differ in
  shape, which `harness smoke` reports.
- `order` (optional): `path` or `number`, needed only where the two orders differ.

## Human zygotes and day-2 embryos (Mendeley nj5nky8mdp)

- `https://data.mendeley.com/public-api/zip/nj5nky8mdp/download/1` holds one deflated member, `Human Zygotes at
  the 2PN Stage and the Same Embryo/2PN_Embryo_Day_2.zip` (514,659,037 bytes), which `io` stages whole. In it:
  `2PN_Embryo_Day_2/2PN/` and `.../Day2/` with 132 `.bmp` and 256 `.jpg` each (`P###_E##_2PN`, `P###_E##_D2`;
  P001 to P031 are BMP, P032 to P100 JPEG), `metadata.csv`, `patients.csv`, `splits.csv`, `README.md`,
  `make_splits.py`.
- Sizes: every BMP is 1024x1280. 2PN JPEGs: 251 of 1024x1280 and 750x808, 380x366, 408x378, 468x411, 881x972;
  Day2 JPEGs: 253 of 1024x1280 and 356x427, 408x387, 445x437.
- `metadata.csv` (60,390 bytes, CRLF): 776 rows, 16 columns; `file_name` is the path below `2PN_Embryo_Day_2/`.
  2PN rows carry `2pn_degree` and five pronuclear features, Day2 rows `blastomere_count`, `fragmentation_pct`
  and `embryo_grade`; the columns of the other stage are empty. Empty where a value is due: `2pn_degree` of
  `P083_E01_2PN` and `embryo_grade` of `P088_E01_D2` (the zip's README lists both as missing annotations).
- The example binds four labels, one per raw:
  - `2pn_degree` on the 2PN arrays, `classes: [Z1, Z2, Z3, 0PN, 1PN, 2-cell]`: **1 = Z1, 2 = Z2, 3 = Z3,
    4 = 0PN, 5 = 1PN, 6 = 2-cell**. Planes per id: JPEG 40, 71, 129, 6, 8, 1 and one unlabelled; BMP 28, 42, 48,
    11, 2, 1.
  - `embryo_grade` on the Day2 arrays, `classes: [1, 2, 3, 0]`: **1 to 3 = the grade, 4 = grade `0`** (not
    cleaved). Planes per id: JPEG 184, 55, 13, 3 and one unlabelled; BMP 88, 35, 9, 0.

## Known limits

- The label says what class an image is, not where the embryo is in it: every pixel of an image has the same id.
- The rectangle is the image's place only on planes that centre it as i1109 and i944 do; this snippet reads one
  array and cannot see how its raw is bound. `harness smoke` compares the shapes, not the placing.
- One url, so one zip tree, per array; a raw bound with several urls has no label here. i1109's `skip_larger`,
  `skip_fitting` and i944's `key` and `pictures` are not followed: a raw bound with them has other planes.
- JPEG (8 bit, one or three components) and uncompressed 24-bit BMP members only, as the two raw snippets read
  them; anything else raises with its first bytes. i944 also reads PNG and TIFF, which this does not.
- One class per image from one column; comma separated, UTF-8, read whole (refused over 256 MiB); at most 255
  classes. A row is found by the end of the member name, extension included: a table that names images without
  extension leaves them without a row.
- Opening a label alone costs what its raw costs to open: here the 515 MB inner zip, staged once and shared.
- A deeper nested zip is inflated in memory once for the images and once more for the table.
- On real data only a deflated zip in a zip was read. Zips two levels deep, stored zips read by range, a plain
  zip, differing orders, top-down BMPs and JPEGs with a late frame header were exercised on synthetic zips.

## Example

`examples/mendeley-nj5nky8mdp-human-zygote-day2-embryo-pairs.yaml`: the four raws of the issue's draft and a
label on each. With `MIA_HARNESS_JOB_BYTES=5000000000` and the three hosts of the issue allowed:

- `harness smoke`, from an empty cache: `ok: true`; raw `[256, 3, 1024, 1280]` x2 and `[132, 3, 1024, 1280]` x2,
  labels `[256, 1024, 1280]` x2 and `[132, 1024, 1280]` x2; no errors; four warnings `label N: dtype uint8 is not
  the record's ['unknown']` (the record had not read the labels); `bytes_fetched` 515,516,060, the number the
  issue reports for the four raws alone: the labels fetch nothing more.
- **Every plane against the files**, read with `zipfile`, `csv.DictReader` and `imagecodecs` and no code of this
  snippet: on all 776 planes of the four labels, the plane equals the class id of the image's row on the centred
  `h x w` rectangle (the size of the decoded image) and 0 elsewhere; the plane order equals the raw snippet's own
  list of members on all four arrays; on the 8 smaller JPEGs the raw's nonzero pixels fill exactly the label's
  rectangle (e.g. plane 215 of 2PN, `P089_E01_2PN.jpg` 380x366: rows 322 to 702, columns 457 to 823); 300 random
  regions per label equal the whole.
- `harness describe --binding`, 5 planes per label: one id in one component on each, `fraction_nonzero` 1.0;
  `uint8`, `access: chunk`, `voxel_size_nm` null.
- `harness crop --n 4 --seed 1`: 4 crops, no errors, all on plane 22 of raw 1 (`Day2/P039_E02_D2.jpg`, grade 1 in
  the table); each label PNG is 1 throughout. `harness verify` found one fault per crop, `crop.json has no
  licence`: the record block of the issue carries none.
- The errors quoted above are those of these files; also tried on them: `table: 2PN_Embryo_Day_2/*.csv` (several
  files), `image_column: patient_id` (repeated cells) and `image_id` (256 images without a row), `class_column:
  embryo_grade` on a 2PN array (no image has a class), a class left out, no `unlabelled`, `canvas: [1024, 1024]`,
  `count: 255`, a glob that also matches `make_splits.py`, two urls.
- On synthetic zips over a local range server (6 tests through the harness loader, the raw's snippet opened
  beside the label): the label's nonzero pixels are the raw's for JPEGs in a zip in a stored and in a deflated
  zip, for BMPs in a plain zip (one stored top first) and for JPEGs in zips two levels deep; `order` `path` and
  `number` give i1109's and i944's member lists where they differ, and open fails without it; a CRLF table with a
  BOM and backslash paths; a stored zip of 60 JPEGs opened in at most 6 requests and read with none; and 24
  refusals.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
