# tiff-folder-class-zip-canvas-lazy-i1187

The grey TIFF members of one zip at a plain URL that a glob over the full member names chooses, of differing
height and width, one single-page file per z plane on a canvas (`zyx`, `uint8` or `uint16`), and the class that
the folder directly above each file stands for as a label on the same planes (`zyx`, `uint8`). It is for zips of
very many small pictures: `open_array` reads the zip's directory and one member, never one request per matched
member, and a plane costs its own member when it is read.

Written for `zenodo-10810199-microfluidic-droplet-cell-count-brightfield` (issue #1187): `ImageDatasets.zip`,
903,437,703 bytes, 184,500 deflated TIFF members, of which 61,500 are raw droplet crops under
`Image datasets/{Training datasets,Validation dataset}/{With beadlines,Without beadlines}/Raw images/{0,1,2}/`,
with the folder (0 empty, 1 single cell, 2 multiple cells) as the only annotation. The folder-class snippets of
the catalog read JPEG or PNG headers or RAR archives; `tiff-grey-lut-zip-canvas-glob-i493` reads the raw only,
with one request per matched member at open (2 min 24 s per 1,000 files) and a base-name key that raises on names
repeated across folders. Modelled on `jpeg-tiff-rar5-class-canvas-lazy-i1154`, for a zip.

## What it reads

- **url**: one, the zip's plain url. No `::` (the harness expands `<zip>::<glob>` to one url per member; this
  snippet reads the zip's directory itself).
- **the zip**: read through `io.open` by range with the standard library's `zipfile`: the directory at open, a
  member's local header and bytes when its plane is read (`io` caches the zip in 1 MiB blocks, so members that
  lie in one block cost one request). Stored and deflated members; every member read is checked against the
  CRC-32 of the directory. Where the zip lies whole in the dataset cache it is read from there, and a host that
  serves no ranges has it fetched whole, once (`io.fetch`). Encrypted members are refused at open.
- **the files**: the members `glob` matches, sorted by their full names with runs of digits as numbers
  (`0/2.tif` before `0/10.tif`); file k is plane k. The key is the full name, so base names that repeat across
  folders (`1.tif` in two sets) do no harm. Directories and macOS sidecars (`__MACOSX/`, `._x`) are never matched
  by a glob. At open a file is known by its name only, so every match must end in `.tif` or `.tiff` (any case);
  a match of another ending raises at open and names it. `count`, when given, is how many members the glob must
  match.
- **a picture**: a TIFF (classic or BigTIFF, either byte order) of a single page with one unsigned sample of 8
  or 16 bits per pixel, photometric MINISBLACK, in any compression `tifffile` decodes. The first matched file is
  read at open and gives the array's dtype; every other file is read when its plane is. A file that is something
  else (not a TIFF, several pages, RGB, palette, MINISWHITE, float, another dtype than the first file's) raises
  at that read, with its name and what it is.
- **the raw** (no `classes`): `zyx`, `(files, canvas height, canvas width)`, the files' dtype. Plane k is
  picture k unchanged at the top left of its plane, 0 beyond it.
- **the label** (`classes`): `zyx`, `(files, canvas height, canvas width)`, `uint8`. Plane k is the id of the
  folder directly above file k over the picture's own height x width (which its TIFF header states), 0 beyond.
  A raw read checks that the decoded pixels have the height and width of the header, so a label lies where its
  picture does.
- **the canvas**: every plane is `canvas` [height, width]. The sizes of the pictures are not read at open, so a
  picture higher or wider than the canvas raises when its plane is read, with its name, its size and the canvas
  that holds it. Nothing is cut or scaled.
- `access` is `plane`: a picture is one zip member, so any region of a plane costs its member whole. The plane
  built last is kept. `voxel_size_nm` is None: a file's resolution tags are not read (here they are 1/1 with no
  unit).

## Choosing the params

No param needs `harness describe`: each error lists what the zip offers.

- `glob`: leave it out (or match nothing) and the error lists the zip's folders as ready globs with their file
  counts, the globs that span the folders of one parent, and the name endings. `*` also crosses `/`, and
  `[012]` is one of those characters: `.../Raw images/[012]/*` takes three class folders.
- `count`: the number of files the glob should match, from that listing; another number raises with the count
  found and the matched folders.
- `canvas`: leave it out (or give `'sizes'`) and the error states measured sizes. The zip's directory gives each
  member's unpacked length, and an uncompressed TIFF is as long as its pixels and a header, so the longest files
  are the largest pictures: one file of each of the 12 longest lengths and of 12 lengths spaced through the rest
  is measured (at most 24 files, about 1 MiB fetched for each; 61 s on Zenodo for the 61,500 raw files, whose 60
  lengths gave 119 x 119 as the largest), listed longest first with how many files are that long. Take the
  canvas that holds the largest. Files of one length need not be of one size (55 x 59 and 59 x 55 are as long;
  the deposit has both), and compressed TIFFs break the rule, so the read still checks every file and names one
  that is larger.
- `classes`: give any mapping that misses a folder (`{x: 1}`) and the error lists the folders of the matched
  files with their counts. Ids are 1 to 255; 0 is "no class" to the harness and marks the canvas beyond a
  picture, so a folder named `0` takes another id. A folder named by a number may be written quoted or not.

## Limits

- The size of a picture is not known before its plane is read. A canvas smaller than some file fails at that
  file's plane, not at open; the canvas error's measurement, or a measurement of every file as in the example
  binding, guards against it.
- A file that is not a grey single-page TIFF despite its name fails when its plane is read (the first matched
  file at open).
- One array has one dtype, the first matched file's.
- Open parses the whole directory of the zip for each array: here 184,554 entries in 30,290,061 bytes, 1.2 s
  for an array once its blocks are cached and about 30 MB fetched the first time (most of the 36 MB of a smoke
  of the example binding, which took 2 min 20 s from Zenodo with a cold cache). The first request of a job may
  also wait for Zenodo's rate limit window (up to a minute, in `io`).
- A plane read by range costs the 1 MiB block (or two) its member lies in. Reading every plane fetches the
  zip's blocks once each; a job that needs all planes is cheaper with the zip whole in the dataset cache.
- The label is the class over the whole picture, not the outline of anything in it. A raw pixel of 0 inside a
  picture is not told apart from the canvas by the raw alone (34 of the `Without beadlines` files have such
  pixels); the label says where the picture lies.

## Tested on

`examples/zenodo-10810199-microfluidic-droplet-cell-count-brightfield.yaml`: four raw arrays, one per split and
condition (48,000 / 7,500 / 3,000 / 3,000 planes on [119, 119], `uint16`), each with its class label.

- `harness smoke`: ok in 2 min 20 s from a cold cache, 36,265,351 bytes fetched; `harness crop --n 6` made 6
  crops (42,556,807 bytes), which `harness verify` faults only for `crop.json has no licence` (the record block
  of the issue states none).
- By range, through the harness `io`: the glob over one 16,000-file class folder opens in 0.8 s and the glob
  over 48,000 files in 1.2 s (raw or label) once the directory's blocks are cached. In one array of three named
  members, `Validation dataset/With beadlines/Raw images/2/20210825 WV A_100.tiff` (76 x 76, id 3) and then
  `Training datasets/Without beadlines/Raw images/0/1.tif` and `Validation dataset/Without beadlines/Raw
  images/0/1.tif` (60 x 60, id 1) read as the files' own pixels and their label. The largest file (119 x 119)
  fills its plane, and on a canvas of [88, 88] its raw and its label raise with its name and [119, 119].
- Every plane: with the zip fetched whole into the cache, all 61,500 planes of the four raws equal an
  independent decode of their member (`zipfile` on the local copy, `tifffile.imread`) at the top left with 0
  beyond, and all 61,500 label planes hold their folder's id over the same height x width and 0 beyond.
- The sizes, measured on every raw file: 48 x 48 to 119 x 119, 24 files not square; the largest per set are
  119 x 119 (Training With beadlines), 102 x 102 (Training Without), 88 x 88 (Validation With) and 102 x 102
  (Validation Without). All 61,500 are single-page uncompressed `uint16` MINISBLACK.
- Found on the way: 2,962 of the 3,000 raw files of `Validation dataset/Without beadlines` have the class
  folder, name and CRC-32 of a file of `Training datasets/Without beadlines` (the two `0/1.tif` above are the
  same picture), so that validation set is almost wholly a copy of training files. The binding keeps the four
  sets as the deposit has them and says so in its reasons.
