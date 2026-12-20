# tiff-zip-movie-patches-oneat-csv-points-i1583

Reads **a set of small multi-page TIFFs in one zip, each a short movie of its own**, as one array `tzyx`, and
the **one-row table beside each of them** as a point label on the same grid.

Written for `zenodo-6473586-hela-kyoto-mitosis-oneat-patches`
(`https://zenodo.org/records/6473586/files/Helacellsmodulartrainingpatches.zip`): training patches for oneat, an
action-event detector. Each patch is 5 frames of 64 x 64 float32 around one event of a HeLa time-lapse (2 frames
before it to 2 after), and beside it lies a `.csv` with its class and position.

```
Helacellsmodulartrainingpatches.zip          258.9 MB, 10,426 members; the TIFFs and tables are deflated
  Patch_ch_hela_<channel>/<name>.tif         868 per folder: tifffile shaped TIFF, 5 pages of 64 x 64 float32, 82,904 B
  Patch_ch_hela_<channel>/<name>.csv         868 per folder: one row, 34 B, e.g. 0.0,1.0,0.5,0.5,0.5,1.0,1.0,1.0
  Oneat_ch_hela_<channel>/Cellsplitcategorieshela<channel>.json    {"Normal": 0, "Division": 1}
  Oneat_ch_hela_<channel>/Cellsplitcordhela<channel>.json          {"x": 0, "y": 1, "t": 2, "h": 3, "w": 4, "c": 5}
```

`<channel>` is atub, brightfield, flou, hdpc, ldpc or mcherry (brightfield has no `Oneat_` folder); `<name>` is
like `20210904_TL2 - R05-C03-F0_ch_3Division0shift[0, 0]`.

## The arrays

| | axes, shape | values |
| --- | --- | --- |
| raw | `tzyx (pages, files, height, width)`, here `(5, 868, 64, 64)` | the files' own dtype, float32 here, unchanged |
| label | the same grid, `uint8` | 0, and the class id at the event's one voxel |

- **t is the pages of a file**: frame `i` of plane `z` is page `i` of file `z`. The order of the frames is the
  order of the pages in the file; nothing is taken from names.
- **z is the files**: one patch per z plane, in the order of the member names sorted as text. z is a list of
  independent patches, not depth: neighbouring planes are different cells, and the order means nothing. The
  patches are never joined end to end along t, and the frames are never z.
- `access` is `plane`: a read costs the file of each z plane it touches, which holds all frames of that plane.
- `voxel_size_nm` is `None`: the TIFFs state none.

## Binding

**urls**: `<zip url>::<pattern>` or `<zip url>::<member>`, all of one zip.

- A pattern is `fnmatch` over the member names (`*` also crosses `/`): `<zip url>::Patch_ch_hela_atub/*.tif`.
- **A member named in full is that file**, whatever its name holds. The names here have spaces, a comma and
  brackets (`...shift[0, 0].tif`); a url that is exactly a member's name is never read as a pattern. (`io.expand`
  would read `[0, 0]` as a set of characters and find nothing; this snippet lists the zip and matches itself.)
  In a pattern a literal `[` is written `[[]`.
- A raw's urls name TIFFs (`.tif`, `.tiff`). **A label's urls are its raw's and the pattern of the tables**
  (`.csv`): `[<zip url>::Patch_ch_hela_atub/*.tif, <zip url>::Patch_ch_hela_atub/*.csv]`. Urls that name tables
  are what makes the array a label.
- A patch and its table **pair by name**: the table of `<folder>/<name>.tif` is `<folder>/<name>.csv`. Every TIFF
  of a label needs its table among the urls' files and every table its TIFF, else open raises with the first
  one that is alone. So plane `z` of a label is plane `z` of the raw with the same TIFF urls.
- Nothing matched raises with the zip's folders and the number of files of each extension in them.

**params**, neither needing `harness describe`:

| param | chosen from |
| --- | --- |
| `pages: t` | Needed, `t` its only value: it states that the pages of each file are frames of one movie. This comes from the record's documents (here: "tminus = 2, tplus = 2", patches of 5 x 64 x 64 `tyx`, dimensionality 2D+t), never from the file: the shaped description `{"shape": [5, 64, 64]}` names no axis. Without it open raises with the number of files, the first file's page count, page size and dtype, and the array `pages: t` gives. Where the pages are planes or separate images, this is not the snippet. |
| `classes` | Label only, needed there: the class names in the order of the one-hot numbers that start a row, here `[Normal, Division]`. It fixes how a row is read (`len(classes)` one-hot numbers, then x, y, t, h, w, c), and a class's place in it is the id the label holds. Without it open raises with the first table's row, the number of classes it implies, and every name -> number mapping the zip's `.json` files hold (`{"Normal": 0, "Division": 1} (Oneat_ch_hela_atub/Cellsplitcategorieshelaatub.json, ...)`), which is where the names are read from. |

## The label

A table is one headerless row of numbers separated by commas (these end in `\r\r\n`; blank lines are passed
over): **a one-hot class, then `x, y, t, h, w, c`**, as the zip's `Cellsplitcord*.json` orders them, the position
normalised to the patch. The label is 0 everywhere but one voxel per patch, which holds the class id:

- **class id**: the place of the 1 in the one-hot part, the number `Cellsplitcategories*.json` gives the name:
  Normal 0, Division 1.
- **column** `x * width`, **row** `y * height`, each rounded to the nearest whole number.
- **frame** `t * (frames - 1)`, rounded. The files do not say how t is normalised. Every row here has t = 0.5,
  and the record says 2 frames before the event and 2 after it: read as the frames before the event over the
  frames around it, 2 / (2 + 2), that is frame 2 of 5, the middle one, counted from 0 to `frames - 1`.
  `t * frames` would be 2.5, no frame. The pixels agree (below). A set with another t was not met.
- **Class id 0 is the label's 0.** A patch of the first class holds no mark: here a Normal patch is an empty
  plane stack, and a Division patch has a 1 at frame 2, row 32, column 32. A Normal row has a position as well
  (the patch's centre, a cell that does not divide); it is not marked, because the label's values are the class
  ids and 0 is the background. Bind the label as `segmentation_type: semantic`.
- `h`, `w` and `c` are read and not used. Here `h = w = 1` (the whole patch: the patches were made without a
  segmentation) and `c = 1` in every row, Normal ones too. The label is a position, with no extent.

A row of another length than `len(classes) + 6`, one whose first numbers are not a single 1 among zeros, one
that is not numbers, a table of several rows, and a position outside the patch raise, with the file and the row.
Nothing is clipped. The first table is read at open; the others when their planes are read, and tables that
hold the same bytes are read once (below).

## What a read costs

What counts here is requests, not bytes: Zenodo limits the requests of an address and answers 429 past the
limit (while this was written it served 4 to 5 requests a minute, and the harness waits out the rest).

- **Open**: the zip's directory (1.3 MB here, 2 MB as `io` reads it in whole blocks, 2 requests; once per job for
  all arrays of the zip), the first TIFF and, for a label, the first table.
- **A raw read** takes the TIFFs of the z planes it touches, each whole with `io.fetch`: one request per file
  (the member's local header and its deflated bytes together), 13 to 67 kB a patch here (49 kB on average). The
  frames of a plane then cost nothing more, and a file once taken is in the dataset cache for later jobs.
  Members may be deflated or stored.
- **A label read** takes the tables of its z planes, and **tables that hold the same bytes are read once**. The
  zip's directory gives every member's size and CRC-32; a label reads it (`zipfile` over `io.open` of the zip,
  the blocks `io.list` has already taken in the job) and reads, for each table, the first member of the zip, by
  name, with the table's size and CRC-32. That member holds the table's bytes, and `io.fetch` checks what it
  hands over against the same size and CRC-32. Here the 5208 tables are two rows (2808 and 2400 members, two
  CRC-32s), so **every label of the zip costs two table requests between them**, about 1 kB each, where one per
  table would be up to 868 a folder: a job that looks for the planes with a mark reads the table of every plane
  it tries, and nine in ten planes have none.
- Where the zip cannot be read by range (a job that reads from its cache alone, where `harness fetch` has put
  every table; a zip without a length) the directory is not read and each table is read as itself.
- A file is checked against the first when it is read: another page count, page size or dtype raises with both.

## Limits

- **No c axis.** The six folders here hold the same 868 patches in six channels: the names of two folders agree
  but for the channel number (`_ch_3` in atub, `_ch_2` in brightfield), so they sort alike and plane `k` of the
  six arrays is the same event. Each folder is bound as an array of its own with its own label (the tables of the
  six folders are the same, plane for plane).
- **A label is one voxel in a patch.** A crop of one frame of a Division patch holds the mark only at frame 2;
  the 400 Normal patches of a folder, and four of five frames of the others, are empty. 0 is "no division marked
  here", and the event has no extent in the files.
- One request per TIFF read: a job that reads thousands of raw planes makes thousands of requests of Zenodo. The
  files are meant to be small; a zip of large movies is another snippet's (`tiff-zip-member-movie-or-page-lazy-i1549`).
- Tables of one size and one CRC-32 are taken to be the same bytes. Two rows that differ and still agree in both
  would be read as one: one chance in 2^32 for a pair, and none for rows that differ in a single run of
  characters up to 4 bytes long, which CRC-32 always tells apart. A set where every table has its own row gains
  nothing and loses nothing: each is read as itself.
- One zip per array, no zip inside a zip. TIFFs whose pages are single-channel images of one size and type and
  nothing else: RGB pages, hyperstacks (channels or planes beside the frames) and files of several series raise
  with what was found. Compressed pages are left to `tifffile` (LZW was tried on a synthetic file; the files here
  are uncompressed).
- All files of an array have one page count, page size and dtype; only the first is looked at when the array is
  opened (the zip's directory gives no sizes through `io.list`), the others when read. Here all 5208 are alike.
- No voxel size: the TIFFs give none, and the record's source acquisition is not shown to be theirs.

## What was checked

The zip was downloaded and compared, member by member, with what the snippet returns through the harness's
loader and `io` (a local range server); the example binding was run against Zenodo.

- **Every plane.** For each of the six folders, all 868 x 5 raw planes equal the member decoded with `tifffile`
  after `zipfile` took it out (CRC checked), and all 868 x 5 label planes equal a plane painted from the row
  read separately: 468 marks of class 1 per folder, each at `[2, k, 32, 32]`, none in the 400 Normal patches.
  Boxes several planes deep, with a step, and single rows read the same.
- **The files.** All 5208 TIFFs: 82,904 B, little-endian, one series `(5, 64, 64)` float32, description
  `{"shape": [5, 64, 64]}`, 5 pages of one uncompressed strip. All 5208 tables are one of two rows:
  `0.0,1.0,0.5,0.5,0.5,1.0,1.0,1.0` (2808, the files named `...Division...`) and
  `1.0,0.0,0.5,0.5,0.5,1.0,1.0,1.0` (2400, `...Normal...`). All names end `shift[0, 0]`.
- **Frame order and the event's frame.** In the Division patches the centre 16 x 16 changes most between pages
  1 and 2 (mean absolute difference per step 0.070, 0.096, 0.055, 0.028 in mcherry; 0.032, 0.050, 0.037, 0.021 in
  atub), and in the Normal patches every step alike (0.014 in mcherry). In a montage of eight mcherry Division
  patches the chromatin is one plate on pages 0 and 1, two masses on page 2 and two nuclei on pages 3 and 4, with
  row 32, column 32 between the two masses. So the pages are in the order they were taken and the event is on
  page 2 at the centre, as the rows say.
- **The folders are channels of the same patches.** Frame 2 of a plane correlates with the same plane of another
  folder (0.99 hdpc to ldpc, 0.63 mcherry to flou, 0.43 atub to mcherry) and not with another plane (0.19, 0.13,
  0.14), over 200 planes.
- **Tables read once.** Against the downloaded zip, with the tables read as above: the event of every one of the
  5208 patches equals the row parsed from that patch's own table, the label planes of the six folders are the
  468 marks each as before, and the six labels cost 11 requests in all: 1 HEAD, 2 for the directory, 6 first
  TIFFs and 2 tables. With `io.open` of the zip refused (a job on its cache) each table is read as itself, with
  the same events.
- `harness smoke` of the example binding: ok; six raws and six labels of `[5, 868, 64, 64]`; 2.3 MB fetched in
  10 requests. Its six warnings `label N: dtype uint8 is not the record's ['float32']` are expected: the record
  gives the type of the tables' numbers, and the label painted from them holds class ids.
- `harness crop --n 8` from an empty cache: eight crops of 64 x 64 (a whole patch frame each; a raw smaller than
  the crop size is cropped whole) in 3 min 24 s, 2.65 MB fetched in 19 requests (1 HEAD, 2 for the directory, 6
  first TIFFs, 2 tables, 8 patches), no errors, the same six warnings; Zenodo answered 55 more requests with
  429, which the harness waited out. Before the tables were read once the same job had written 3 crops when it
  was stopped after 9 minutes: it had asked for the table of each plane it tried. With that seed the 20 planes
  the harness tried for an annotation hold none (one seed in ten: a plane has a mark in 468 of 868 x 5 cases),
  so the eight are placed at random and their labels are empty, as they should be. A second job with another
  seed, on the first one's cache (the directory read again by the label, 2 requests; 11 in all, 1 min 44 s):
  eight crops, three of them aimed at an annotation (frame 2 of planes 27, 183 and 482 of the brightfield, hdpc
  and atub folders), each label PNG one pixel of value 1 at row 32, column 32, and the five at random empty.
  `harness verify` reports one error per crop, `crop.json has no licence`: the record block of the issue
  carries no `license`, which is the record's matter and not this reader's.
- **Synthetic zips**, deflated and stored: reads by frame, plane box, step and single index against the arrays
  written; names sorted as text; a member with `[0, 0]` named in full, two members, a pattern with `[[]`; a
  third class and an event off the centre (`x 0.25, y 0.75, t 0.25` on 5 x 8 x 8: frame 1, row 6, column 2), an
  event on the last frame; uint16, big-endian, LZW and ImageJ files, a file of one page; one request and under
  90 kB for a patch, no bytes for its other frames, one request for its table; and the errors: `pages` missing or
  not `t`, `classes` missing (with the row and the zip's mappings), too many classes, `classes` on a raw, tables
  without TIFFs, a TIFF without a table and a table without a TIFF, another kind of file, a url without `::`,
  two zips, nothing matched (with the folders), a position outside the patch, a row that is not a one-hot, two
  rows, text, a bad second table (at its read), a file of other pages, size or dtype (at its read), a hyperstack,
  RGB, and a member that is not a TIFF. Two folders of six tables with three rows between them: three table
  requests, each plane its own row; a bad row shared by two tables raises for each, naming the plane's table and
  the member read in its place.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
