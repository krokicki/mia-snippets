# csv-slide-class-ome-zarr3-zip-grid-i1377

Reads **one class column of a CSV table** as an **image-level class label on the grid of one level array of a
zipped OME-Zarr 0.5 image** (Zarr v3): the whole array is filled with the class of the slide the zip holds.

It is for a set of whole slide images with a case table beside them:

| file | what it is | read by |
|---|---|---|
| one zip per slide, an OME-Zarr 0.5 pyramid (`<slide>.ome.zarr.zip`, levels `<slide>.ome.zarr/0`, `/1`, …) | the pixels | `ome-zarr3-zip-i330`, url `<zip url>::<slide>.ome.zarr/<level>`, `czyx` |
| a CSV with one row per case: a column that names the case's slide file or files, columns of what is known of the case | the annotation: a class per slide | this snippet, `zyx` `uint8` |

The catalog's class-table readers present a table over the PNG, TIFF or HDF5 planes of one container
(`csv-image-class-png-zip-glob-i948`, whose params and errors this snippet follows); none takes its grid from a
Zarr array, which is a folder of a zip and no file member.

## What it reads

- **URLs.** Two, in either order: the table, a url whose path ends `.csv` (a plain URL or a zip member
  `<zip url>::<member>.csv`; a query string and a trailing `/content` are left out of that test), and the level
  array, `<zip url>::<array dir>` or its `<array dir>/zarr.json` member. It is the url the paired raw is bound
  with; both forms open the same array, here and in `ome-zarr3-zip-i330`. No globs: one slide per binding entry.
  A url that names no array (the zip alone, a level the zip does not hold) raises an error that lists the
  arrays of the zip; one that names a group lists the arrays below it.
- **Grid.** The level's `zarr.json` gives the shape. The axes come from the image group one directory up
  (`attributes.ome.multiscales`, the entry whose `datasets` list the level; the level's own `dimension_names`
  when no group lists it), exactly as `ome-zarr3-zip-i330` takes them. The label has the array's **z, y and x**
  in stored order: `tczyx` (1, 3, 1, H, W) is presented as `zyx` (1, H, W), which is the raw's `czyx`
  (3, 1, H, W) without c. Time is left out as the raw's snippet leaves it out (it fixes one timepoint); a class
  is of the whole slide. The level is the one the url names, so zips with different numbers of levels (here 12
  in T001, 11 in T017) need nothing else.
- **Slide.** The zip's file name without its folders and without `.ome.zarr.zip` (or `.zarr.zip`, `.ome.zarr`,
  `.zarr`, `.ozx`, `.zip`): `…/ome-zarr/SR386_40X_HE_T001_01.ome.zarr.zip` is slide `SR386_40X_HE_T001_01`.
- **Rows.** The table is comma separated with a header line (UTF-8, a BOM accepted, quoted cells as Python's
  `csv` reads them, so `"MLH1, PMS2 LOSS"` is one cell); header names and cells lose the blanks around them;
  empty lines are passed over; a row with another number of fields than the header raises with its line. A cell
  of `image_column` names one file or several separated by `;`
  (`SR1482_WSIs/SR1482_40X_HE_T004_01.czi;SR1482_WSIs/SR1482_40X_HE_T004_02.czi`). Each file stands for the slide
  of its name without folders (`/` or `\`) and without its extension (`.czi`, `.svs`, `.ome.tiff`: a last
  `.xxx` of up to five letters and digits that starts with a letter, or one of the store endings above). A row
  belongs to the zip when one of its files is that slide, the whole name, case included.
  - no row names the slide: `KeyError`, with the slide, how many slides the column names, six of them and the
    table's columns;
  - two rows name it: `ValueError` with both lines and cells. The snippet does not choose between them.
- **Values.** `uint8`. Every voxel is the 1-based position in `classes` of the row's cell in `class_column`:
  with `classes: ['0', '1']` a slide whose row has `0` is all 1 and one whose row has `1` all 2. **0 does not
  occur.** A row whose value is not in `classes` is refused by name (below): it is never given 0.
- **When, and how much.** `open_array` fetches the table whole (`io.fetch`; 69,104 bytes here), finds the row
  and its class, and only then reads the zip's directory (`io.list`, the same listing the raw's snippet reads,
  cached once), the level's `zarr.json` and the group's. **No chunk is read**, at open or later: `read` fills the
  box it is asked for and touches no file. Any int, slice, step and direction is read; an index outside the
  array raises `IndexError`, a region key that is not an axis `ValueError`.
- **Access.** `chunk`: a box costs what it holds (nothing).
- **Voxel size.** What the raw's snippet reports for the same url, by the same rule: the level's `scale` in nm
  when every space axis has a unit, else `None`. In S-BIAD1285 it is `None` for both: y and x have 0.1112 µm,
  z has no unit.

## Params

All three are needed, and each is chosen from this snippet's own errors, with no other tool: leave one out (or
get it wrong) and `harness smoke` reports what the table offers. The table is read before the zip, so these
errors cost the table alone.

- `image_column` and `class_column`: left out, or not a column, the error lists every column: all its values
  with their rows when they are at most 12, the number of distinct values and three examples otherwise. On
  `SR386_labels_v02.csv` (shortened):

  ```
  params.image_column is needed, the name of the column that holds each row's slide file or files (got None);
  the table has 427 rows and the columns 'case_id' (427 distinct, e.g. '001', '003', '004'), 'source_image' (427
  distinct, e.g. 'SR386_WSIs/SR386_40X_HE_T001_01.czi', …), 'died_within_5_years' (3 distinct: '0' (x264), '1'
  (x161), 'NULL' (x2)), … 'mmr_ihc' (3 distinct: 'MLH1, PMS2 LOSS' (x28), 'NO LOSS' (x395), 'PMS2 LOSS' (x4)),
  'mmr_loss_binary' (2 distinct: '0' (x395), '1' (x32)), 'primary_metastatic' (1 distinct: 'P' (x427)), …
  ```

  The image column is the one whose cells are file names of the slides; a wrong one is refused (`case_id`: `no
  row … names the slide 'SR386_40X_HE_T001_01' in column 'case_id'. … The column names 427 slides in 427 rows,
  e.g. '001', '003', …`). The class column is one with few values. Which of several such columns is the label
  (survival, a mutation, MMR status) the list cannot say: that is the record's to say, and the binding's
  `reasons` give the source.
- `classes`: the values of `class_column` that are classes, in class id order, each once (text, or whole numbers
  for a column of codes: `[0, 1]` and `['0', '1']` are the same; at most 255). Left out:

  ```
  params.classes is needed, the values of column 'mmr_loss_binary' that are classes, in class id order (id =
  position, from 1; each once, at most 255; got None); column 'mmr_loss_binary' holds 2 distinct values, each
  with its rows: '0' (x395), '1' (x32)
  ```

  - Every named value must be on some row of the table (`names values that no row of the class column has:
    ['2']`): a class no row has is not confirmed by the table, and is usually a misspelling.
  - A column value may be left out when it is no class (`NULL`, `Not performed`). A slide whose row has such a
    value is then refused by name, so it is left out of the binding: `the slide 'SR386_40X_HE_T004_01' (line 4
    of …) has 'NULL' in column 'died_within_5_years', which is not one of params.classes ['0', '1']: it has no
    class id, and this snippet gives no slide 0. column 'died_within_5_years' holds 3 distinct values, …`.
  - An array is one slide, so the snippet cannot see that every entry of a binding names the same list: give
    all of them the same `classes`, or the ids of two slides do not mean the same. The order is the binding's
    choice; say in `reasons` what each id is.

## S-BIAD1285 (SurGen)

- `SR386_labels_v02.csv` (69,104 bytes, CRLF line ends, no BOM): a header and 427 rows of 31 columns, one row per case,
  `source_image` one CZI path per row (`SR386_WSIs/SR386_40X_HE_T<case>_01.czi`), each once.
  `mmr_loss_binary` is `0` on 395 rows and `1` on 32, nothing else; `mmr_ihc` beside it is `NO LOSS` on the
  395 and `MLH1, PMS2 LOSS` (28) or `PMS2 LOSS` (4) on the 32. The example binds `classes: ['0', '1']`:
  **1 = no MMR loss, 2 = MMR loss**.
- `SR1482_labels_v02.csv` (70,670 bytes): 416 rows of 15 columns; 177 `source_image` cells name two or more CZIs separated by
  `;`, 593 files in all. It has no binary column (`MMR` is free text: `No Loss` 145, `No loss` 121, `Not
  performed` 108, …), and the example does not bind it.
- **Pairing, over the whole deposit.** The 1,020 names of the `ome-zarr/` listing, taken through this snippet's
  name rule against the table of their cohort (no zip opened): every zip is named by exactly one row, 427 of
  SR386 and 593 of SR1482, and no row names a file without a zip.
- The zips: `SR386_40X_HE_T001_01.ome.zarr.zip` has 1,231 members, levels 0 to 11; `T017_01` 738 members,
  levels 0 to 10. Level arrays are `t c z y x` (1, 3, 1, H, W) `uint8`, shards of 8192 with inner chunks of
  1024, zstd; the group's multiscales give level 0 the scale `[1, 1, 1, 0.11118506602624069,
  0.11118506602624069]` with `micrometer` on y and x and no unit on z.

## Known limits

- The label says what class a slide is, not where anything is in it: every voxel has the same id, the glass
  around the tissue included. A measure of the label finds one id in one component and nothing else, and
  a filter that asks for a labelled crop passes every crop.
- One slide, one level and one class column per array. Several columns are not combined, values are not
  merged (two spellings of one class are two values: `No Loss` and `No loss` cannot share an id), and no number
  is cut at a threshold.
- The slide is matched by file name only: the folder a cell names is not compared, and a table that names its
  slides by a case number or by a name that differs from the zip's is refused, with examples of both sides.
  Files of one cell are separated by `;` and nothing else.
- The store is a zip of a Zarr v3 array (a `.zarray` zip raises, saying so); the group must be the array's
  parent directory. Only shape, axes and scale are read: whether the level's chunks can be decoded is the raw
  snippet's to find.
- No `scales`: the level is in the url, not in a param, so no coarser scale can be offered through this snippet.
- At most 255 classes (`uint8`). The table is read whole at open (refused over 256 MiB), comma separated with a
  header.
- Only the urls of the binding are prefetched by `harness fetch`; `<zip url>::<array dir>` is a folder, not a
  member, as for the raw (its README prefers the `zarr.json` form for that reason).

## Example

`examples/s-biad1285-surgen-crc-he-wsi-labels.yaml`: four SR386 slides at level 0 through `ome-zarr3-zip-i330`,
and for each the `mmr_loss_binary` of its case through this snippet: T001 and T003 (`0`, id 1), T017 and T022
(`1`, id 2). With `MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=ftp.ebi.ac.uk`:

- `harness smoke`: ok; raw `[3, 1, 180395, 286600]`, `[3, 1, 143690, 253501]`, `[3, 1, 153413, 191635]`,
  `[3, 1, 150164, 279446]`, labels the same without c (`[1, 180395, 286600]` …); no errors; one warning per
  label, `dtype uint8 is not the record's ['unknown']` (the record had not read the label); 13,167,260 bytes
  fetched from an empty cache. The host answers slowly: 4.5 minutes.
- **The four labels alone, from an empty cache**, against the table read with Python's `csv.DictReader` and no
  snippet code: `zyx` `uint8`, `access: chunk`, `voxel_size_nm` None; the values of four regions of each (a
  patch at the origin, a stepped patch at the far corner, a stepped row through the middle, one voxel) are
  `{1}`, `{1}`, `{2}`, `{2}`, which is `mmr_loss_binary + 1` of the rows `SR386_WSIs/<slide>.czi` (`NO LOSS`,
  `NO LOSS`, `MLH1, PMS2 LOSS`, `MLH1, PMS2 LOSS`). Opening fetched 69,104 bytes of table and 2.5 to 2.9 MB per
  slide (the zip's directory and the blocks with the two `zarr.json`), 11,069,838 bytes in all; the reads
  fetched nothing.
- The errors quoted above were raised on these files (no `image_column`, no `class_column`, `image_column:
  case_id`, no `classes`, `classes: ['0', '1', '2']`, `classes: ['1']` on a slide of class `0`,
  `class_column: died_within_5_years` on T004 whose cell is `NULL`, and an SR1482 zip with the SR386 table):
  0 bytes fetched beyond the table. On `SR1482_labels_v02.csv`, `T004_01` and `T004_02` are both found on
  line 4, whose cell names the two files.
- `harness crop --n 4 --seed 1`: 4 crops, 3 draws rejected for content (glass), none for want of a label,
  28,312,242 bytes; three crops of T003 and one of T001 (y 113584, x 224575 of `[3, 1, 143690, 253501]`, …).
  Read back without snippet code: each `labels/unknown-mmr_status-semantic.png` is 256 x 256 and holds the one
  value 1, and `mmr_loss_binary` of both slides' rows is `0`. `harness verify` found one fault per crop,
  `crop.json has no licence`: the record block of the issue, all this test had of the record, carries no
  `license`.
- On synthetic stores written by zarr-python 3 (sharded, zstd), zipped, and tables over a local range server
  (33 tests, loaded through the harness loader): the label has the grid `ome-zarr3-zip-i330` presents for the
  same url (shape without c, the same voxel size) for `tczyx`, `cyx`, `yxc`, a series of 4 timepoints, a level
  1 and an array without a group; it equals a filled reference on 630 regions (ints, slices, steps, backward
  slices, numpy ints, empty ranges), raises `IndexError` outside and requests nothing; open asks for the
  table and two `zarr.json` and no chunk member; stored and deflated members; the table with a BOM, CRLF and
  blank lines, as a zip member and under a `/content` url; quoted cells with commas; cells of two files;
  names with dots, backslashes, `.ome.tiff` and store endings; classes as numbers, as text and as a part of
  the column; and every refusal above (a slide without a row, with two rows, a value that is no class, a
  class no row has, class lists that are no lists, columns that are not there or there twice, a ragged row, a
  table that is not UTF-8 or is a zip, urls that are two tables or no table, a zip alone, a level that is not
  there, a group, a Zarr v2 zip, axes that are not t, c, z, y, x).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
