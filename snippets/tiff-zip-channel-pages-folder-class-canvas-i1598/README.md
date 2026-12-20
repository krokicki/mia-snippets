# tiff-zip-channel-pages-folder-class-canvas-i1598

The multi-page grey TIFF members of one zip at a plain URL that a glob over the full member names chooses, of
differing height and width: one file per z plane on a canvas with the pages of a file as its channels (`zcyx`, the
files' dtype), and the class that the folder directly above each file stands for as a label on the same planes
(`zyx`, `uint8`). It is for zips of very many small stacks: `open_array` reads the zip's directory and one member,
never one request per matched member, and a plane costs its own member when it is read.

Written for `zenodo-8070003-yeast-vacuole-fusion-classes` (issue #1598): one zip of 372,967,179 bytes with 18,362
deflated two-page `uint16` ROIs in the class folders `fully-fused/`, `partially-fused/` and `rejected/`, the
folder being the only annotation. `tiff-zip-channel-pages-canvas-krokicki-137` reads such files as `zcyx` but has
no label and reads the start of every member at open (the whole 373 MB zip, about 7 minutes a smoke);
`tiff-folder-class-zip-canvas-lazy-i1187` gives a folder class lazily but reads single-page files only, and could
not pair with krokicki-137 anyway (another file order, another place on the canvas). Here **one snippet gives both
arrays**: the raw and the label of a binding come from the same list of members, the same parse of a file's
header and the same placement, so they cannot differ in order or place. Modelled on i1187.

## What it reads

- **url**: one, the zip's plain url. No `::` (the harness expands `<zip>::<glob>` to one url per member; this
  snippet reads the zip's directory itself).
- **the zip**: read through `io.open` by range with the standard library's `zipfile`: the directory at open, a
  member's local header and bytes when its plane is read (`io` caches the zip in 1 MiB blocks, so members that
  lie in one block cost one request). Stored and deflated members; every member read is checked against the
  CRC-32 of the directory. Where the zip lies whole in the dataset cache it is read from there, and a host that
  serves no ranges has it fetched whole, once (`io.fetch`). Encrypted members are refused at open.
- **the files**: the members `glob` matches, sorted by their full names with runs of digits as numbers
  (`..._roi2.tif` before `..._roi10.tif`); file k is plane k. The key is the full name, so the planes of one class
  folder are consecutive and base names that repeat across folders do no harm. Directories and macOS sidecars
  (`__MACOSX/`, `._x`) are never matched by a glob. At open a file is known by its name only, so every match must
  end in `.tif` or `.tiff` (any case); a match of another ending raises at open and names it. `count`, when
  given, is how many members the glob must match.
- **a file**: a TIFF (classic or BigTIFF, either byte order) of one series whose pages are grey planes of one
  size: tifffile axes `QYX`, `IYX` or `CYX` (several pages), or `YX` (one page, an array with one channel); one
  sample per pixel, photometric MINISBLACK, `uint8/16/32`, `int8/16/32`, `float32` or `float64`, in any
  compression `tifffile` decodes. A file that is something else (not a TIFF, pages of differing size, RGB,
  palette, MINISWHITE, pages that an ImageJ or OME file calls Z or T) raises with its name and what it is.
- **pages are channels.** That is this snippet's reading, not something such files state: tifffile calls the
  first axis of a stack saved without metadata `Q` (unnamed). Bind it only where the record or the dataset's
  documentation says the pages of a file are what was measured at one pixel, and say so in `reasons`. The order
  of the channels is the order of the pages.
- **the raw** (no `classes`): `zcyx`, `(files, pages, canvas height, canvas width)`, the files' dtype in native
  byte order, stored values as they are. Plane k is the pages of file k unchanged at the top left of its plane
  (file pixel (row, column) is plane pixel (row, column)), 0 beyond them. `c` is there for one page too.
- **the label** (`classes`): `zyx`, `(files, canvas height, canvas width)`, `uint8`. Plane k is the id of the
  folder directly above file k over the file's own height x width (which its TIFF header states), 0 beyond. A
  raw read checks that the decoded pixels have the shape the header states, so a label lies where its picture
  does.
- **the canvas**: every plane is `canvas` [height, width]. **These are pixels the files do not hold**: an array
  has one shape, so a file smaller than the canvas is followed by 0 to the right and below. Nothing is cut or
  scaled. The sizes of the files are not read at open: a file higher or wider than the canvas raises when its
  plane is read (the longest member already at open), with its name, its size and the canvas that holds it.
- **one member is read at open**: the first of the matched members with the longest unpacked length. It gives
  the array's number of pages and dtype, shows that the glob names such stacks at all, and must fit the canvas;
  uncompressed pages are as long as their pixels, so it is the file with the most pixels. Every other file is
  read when its plane is, and one with another number of pages or another dtype raises there, naming both files.
  The label makes the same checks as the raw, so a label plane that reads is one whose raw plane reads.
- `access` is `plane`: a file is one zip member, so any region of a plane costs its member whole (here 10 to 40
  KB unpacked). The plane built last is kept, so the channels and patches of one plane cost one member.
  `voxel_size_nm` is None: a file's resolution tags are not read (here they are 1/1 with no unit), and z is a
  stack of independent files in name order, not depth.

## Choosing the params

No param needs `harness describe`: each error lists what the zip offers.

- `glob`: leave it out (or match nothing) and the error lists the zip's folders as ready globs with their file
  counts, the globs that span the folders of one parent, and the name endings. `*` also crosses `/`:
  `data/*/*.tif` takes the files of every class folder, `data/*/nikon_*.tif` those of one name prefix in every
  class folder.
- `count`: the number of files the glob should match, from that listing or from smoke's `shapes`; another number
  raises with the count found and the matched folders.
- `canvas`: leave it out (or give `'sizes'`) and the error states measured sizes. The zip's directory gives each
  member's unpacked length, and an uncompressed TIFF is as long as its pixels and a header, so the longest files
  are the largest: one file of each of the 12 longest lengths and of 12 lengths spaced through the rest is
  measured (at most 24 files, about 1 MiB fetched for each), listed longest first with its pages, height x width
  and dtype and how many files are that long. For the example's whole set: `2 pages of 100 x 100 uint16
  ('.../fully-fused/nikon_18042023_BPS_NCR1_slice0_roi114.tif'; 17451 of 40422 bytes); 2 pages of 72 x 72 uint16
  ('.../rejected/leica_20230417_Myriocin_WT_img_10_roi7.tif'; 1 of 21158 bytes); 2 pages of 50 x 50 uint16
  ('.../fully-fused/leica_20230417_Myriocin_NCR1_img_01_roi18.tif'; 910 of 10422 bytes)`. Take the canvas that
  holds the largest. Where the lengths fall into groups by name, as here, bind one array per group with its own
  glob and canvas: the harness's content filter drops a plane of which more than 95% is one value, and the fill
  is one value. Files of one length need not be of one size (55 x 59 and 59 x 55 are as long), and compressed
  pages break the rule, so the read still checks every file and names one that is larger.
- `classes`: give any mapping that misses a folder (`{x: 1}`) and the error lists the folders of the matched
  files with their counts. Ids are 1 to 255; 0 is "no class" to the harness and marks the canvas beyond a file.
  A folder named by a number may be written quoted or not.
- A label takes the `glob`, `count` and `canvas` of its raw, and `classes` besides.

## Limits

- The size of a file is not known before its plane is read. A canvas smaller than some file fails at that
  file's plane, not at open, unless it is the longest member; the canvas error's measurement guards against it,
  and where the files are uncompressed stacks of one page count and dtype, as here, the longest member has the
  most pixels (a file of fewer pixels can still be wider than a canvas that is not square).
- A file that is not a stack of grey pages despite its name, or has another page count or dtype than the member
  read at open, fails when its plane is read.
- The fill is 0 and is not data. A file may hold 0 too, so the raw alone does not tell the fill from data; the
  label says where the file lies (it is nonzero exactly there).
- The label is the class over the whole file, not the outline of anything in it.
- Open parses the whole directory of the zip for each array: here 18,366 entries in 3.3 MB, 0.2 s for an array
  once its blocks are cached and about 5 MB fetched the first time. Zenodo answered slowly in the tests (about
  11 s for a block): in a fresh job the first array opened in 28 s.
- A plane read by range costs the 1 MiB block (or two) its member lies in. Reading every plane fetches the
  zip's blocks once each; a job that needs all planes is cheaper with the zip whole in the dataset cache.
- No size classes (krokicki-137's `skip_larger`, `skip_fitting`): which files fit a size is not known at open.
  Groups are made by `glob`. A file of 3 or 4 pixels' width that tifffile stored as one RGB page raises.
- One zip per array; several zips, or a zip nested in a zip, are not read.

## Tested on

`examples/zenodo-8070003-yeast-vacuole-fusion-classes.yaml`: Zenodo record 8070003,
`fluorescence_vacuole_fusion_training_data.zip`. Two raws with their class labels: the 17,451 ROIs named
`nikon_*` on [100, 100] (every one is 100 x 100: no fill) and the 911 named `leica_*` on [72, 72] (910 of
50 x 50 and one of 72 x 72).

What the zip holds, measured on every file (the zip fetched whole once for this):

- 18,362 TIFF members, all deflated, all written by tifffile as an array `[2, height, width]` of `uint16`
  (uncompressed pages, tifffile axes `QYX`, the description `{"shape": [2, h, w]}`, resolution 1/1 with no unit).
- Three unpacked lengths, which follow the name prefix: all 17,451 `nikon_*` files are 40,422 bytes and
  2 x 100 x 100; 910 `leica_*` files are 10,422 bytes and 2 x 50 x 50, and one,
  `rejected/leica_20230417_Myriocin_WT_img_10_roi7.tif`, is 21,158 bytes and 2 x 72 x 72.
- By class folder: `nikon_*` fully-fused 7,200, partially-fused 2,849, rejected 7,402; `leica_*` 138, 159 and
  614 (7,338 + 3,008 + 8,016 in all, the record's counts).
- No file holds a pixel of 0, so in these arrays the raw is 0 exactly on the fill. The largest value of a file is
  below 2,048 in every `nikon_*` file and below 16,384 in every `leica_*` one.
- The record describes the Leica DMIRBE acquisition only; the `nikon_*` files, 95% of the deposit, are not
  mentioned in it. The names carry dates: `leica_*` 20230417 to 20230419, `nikon_*` 20230417 to 20230421 and
  18042023.
- **Which page is which stain is not stated** by the files or the record. Page 0 is the brighter one (mean 392
  against 189 over the `nikon_*` files, 320 against 141 over the `leica_*` ones). In the 8 ROIs looked at, page 0
  shows a few bright dots and page 1 a ring, where a ring is visible: the patterns of lipid droplets (BODIPY
  493/503) and of a vacuole membrane (FM4-64). That is an observation on 8 ROIs, the reverse of the order in
  which the Zenodo description names the stains, and for a human to confirm; the binding names no channel.

Tests:

- `harness smoke`: ok in 31 s from a cold cache, 5,965,579 bytes fetched (the directory's blocks and two
  members), shapes raw `[17451, 2, 100, 100]` and `[911, 2, 72, 72]`, labels `[17451, 100, 100]` and
  `[911, 72, 72]`; the two warnings are `label N: record has no dtype for role 'label'`. The draft binding's
  smoke read the whole zip in about 7 minutes.
- By range, through the harness `io`: the four arrays open in 0.7 s together once the directory's blocks are
  cached (0.2 s for 17,451 files). 106 planes spread through the four arrays (every 25th part, the first and the
  last of each) were read by range, 30 blocks of 1 MiB in 332 s, and equal the same planes
  read from the whole zip.
- Every plane: with the zip fetched whole into the cache (193 s), all 18,362 raw planes equal an independent
  decode of their member (`zipfile` on the local copy, `tifffile.imread`, the names sorted by a separate key) at
  the top left with 0 beyond, and all 18,362 label planes hold their folder's id over the same height x width
  and 0 beyond: 0 mismatches in 36,724 planes. A patch of every 97th plane (`c`, `y` and `x` given) equals the
  same cut of that plane.
- `harness crop --n 4` (seed 1): 4 of 4 crops in 1 min 58 s, 10,159,883 bytes fetched, 0 draws rejected for
  content and 9 for overlap (a plane no larger than the crop is cropped whole, so two draws of one plane are the
  same crop). `harness verify` faults each crop only for `crop.json has no licence` (the record block of the
  issue states none).
- Synthetic zips over the harness's range server, through the loader (12 tests, not part of this PR, which may
  add its directory only): stored and deflated members; file order and placement of raw and label, and that the
  label is nonzero exactly where the file lies; regions as numpy indexes them; open asking for at most 3 GETs
  of a 300-member zip and the label of a plane already read asking for none; a server without Range (fetched
  whole); a list of globs and a single name; one-page and big-endian float32 files; zlib-compressed pages; ImageJ
  files with a C axis; every error of open with what it lists (glob, count, canvas with measured sizes, classes,
  a `::` url, a file that is no zip, an undeclared param); a wider file that is not the longest raising at its
  plane, for raw and label; another page count or dtype raising at its plane; ImageJ Z and T stacks, RGB,
  MINISWHITE, two series and a non-TIFF refused by name; a corrupted stored member failing its CRC-32.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
