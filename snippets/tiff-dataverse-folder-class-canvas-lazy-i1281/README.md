# tiff-dataverse-folder-class-canvas-lazy-i1281

The grey TIFF files of a Dataverse dataset, chosen by a glob over `folder/name`, of differing height and width,
one single-page file per z plane on a canvas (`zyx`, `uint8`), and the class that the folder directly above each
file stands for as a label on the same planes (`zyx`, `uint8`). It is for deposits of thousands of loose files:
a Dataverse dataset has no zip and no HTTP directory index, only a JSON file listing. `open_array` fetches that
listing and asks for no file; a plane costs its own file when it is read.

Written for `dataverse-5o0sf7-tem-carbon-nanomaterial-classes` (issue #1281): 5,323 TEM images on Harvard
Dataverse (doi:10.7910/DVN/5O0SF7), 6,675,754,200 bytes, in five folders that are the classes (`CNT-Cluster` 725,
`CNT-Fiber` 442, `CNT-Matrix` 1702, `CNT-MatrixSurface` 1259, `NonCNT` 1195), of 13 sizes from 510 x 512 to
2048 x 2048. The files are single-page PALETTE `uint8` TIFFs whose colormap is a rising grey scale.
`tiff-grey-or-palette-stored-glob-i932` reads such a file but takes zip members, a directory glob or plain urls
and files of one size; `tiff-folder-class-zip-canvas-lazy-i1187`, which this one is modelled on, reads the
members of one zip and grey pages only.

## What it reads

- **url**: one, the dataset's JSON file listing, on any Dataverse host:
  `https://<host>/api/datasets/:persistentId/?persistentId=<doi>` (the latest version; the files are at
  `data.latestVersion.files`), `.../versions/<n.m>?persistentId=<doi>` (one version, `data.files`) or
  `.../versions/<n.m>/files?persistentId=<doi>` (`data`). It is fetched whole with `io.fetch`, once per job: the
  API states no length for it, so it cannot be read by range (here 3,412,756 bytes, about 1.2 s).
- **the files**: each entry of the listing gives a file's name (`label`), its folder (`directoryLabel`, absent
  for a file in no folder) and its id (`dataFile.id`). The entries that `glob` matches by `folder/name` are
  sorted by that name with runs of digits as numbers (`a/2.tif` before `a/10.tif`); file k is plane k. File
  `<id>` is read from `https://<host>/api/access/datafile/<id>` of the listing's host, which redirects to a
  signed storage link (here on `dvn-cloud-iqss.s3.amazonaws.com`; the job needs both hosts). At open a file is
  known by its name only, so every match must end in `.tif` or `.tiff` (any case) and must not be `restricted`;
  either raises at open and names the files. `count`, when given, is how many files the glob must match.
- **a picture**: a TIFF of a single page with one unsigned 8-bit sample per pixel, in any compression
  `tifffile` decodes, that is grey with 0 as black (photometric MINISBLACK) or a palette file (photometric
  PALETTE) whose ColorMap is a grey scale that does not fall as the stored value rises. The stored values are
  returned and no colormap is applied: a TEM camera's software writes its grey image this way, and the stored
  value is the image (here entry i of the colormap is 255 * i of 65535, so the displayed grey is the stored
  value to within 1). A file that is something else raises when its plane is read, with its name and what it
  is: not a TIFF, several pages, RGB, MINISWHITE, 16 bits, a palette of colours (its stored values name
  colours) or a grey scale that falls (its stored values are not its greys).
- **the raw** (no `classes`): `zyx`, `(files, canvas height, canvas width)`, `uint8`. Plane k is picture k
  unchanged at the top left of its plane, 0 beyond it.
- **the label** (`classes`): `zyx`, the same shape, `uint8`. Plane k is the id of the folder directly above
  file k over the picture's own height x width (which its TIFF header states), 0 beyond.
- **the canvas**: every plane is `canvas` [height, width]. The sizes of the pictures are not read at open, so a
  picture higher or wider than the canvas raises when its plane is read, with its name, its size and the canvas
  that holds it. Nothing is cut or scaled.
- **what a read costs**: `access` is `plane`. A file of up to 8 MiB (every file here) is read through in one
  request when its plane is first asked for, whatever the box, and the label of the same plane then costs
  nothing more (the job's block cache holds the file). A longer file is read by range: its header, and of a box
  the rows it covers where the pixels are stored raw in one run, else the strips or tiles the box meets; a
  whole plane of it is the file read through. A host that serves no ranges has the file staged whole
  (`io.fetch`). The file opened last stays open.
- `voxel_size_nm` is None: no file is read at open, and the files of one array need not agree on a pixel size
  (here the magnification varies, and the files state a print resolution of 72 per inch only).

## Choosing the params

No param needs `harness describe`: each error lists what the listing offers.

- `glob`: leave it out (or match nothing) and the error lists the listing's folders as ready globs with their
  file counts, the globs that span the folders of one parent, and the name endings. `*` also crosses `/`:
  `*/*.tif` takes the TIFFs of every folder, `CNT-Cluster/*.tif` those of one. A list of globs takes their
  matches together.
- `count`: the number of files the glob should match, from that listing; another number raises with the count
  found and the matched folders. A listing url without a version follows the dataset's latest version, so
  `count` is what notices a new one.
- `canvas`: leave it out (or give `'sizes'`) and the error states measured sizes. The listing gives each file's
  length, and an uncompressed TIFF is as long as its pixels and a header, so the longest files are the largest
  pictures: one file of each of the 16 longest lengths and of 16 lengths spaced through the rest is measured (at
  most 32 files, each read as a plane's file is; here 32 lengths, so 32 files, about 36 MB and 15 s), listed
  longest first with how many files are that long. Take the canvas that
  holds the largest. Files of one length need not be of one size, and compressed TIFFs break the rule, so the
  read still checks every file and names one that is larger.
- `classes`: give any mapping that misses a folder (`{x: 1}`) and the error lists the folders of the matched
  files with their counts. Ids are 1 to 255; 0 is "no class" to the harness and marks the canvas beyond a
  picture. The class is the last folder of a file's `directoryLabel`; a folder named by a number may be written
  quoted or not.

## Limits

- **The Dataverse gateway limits requests.** Every request for a file goes to the Dataverse host, which
  redirects it to storage, and a plane's first read is three such requests through the harness transport: its
  HEAD (the signed link refuses it), its one-byte GET for the file's size, and the file. While this snippet was
  tested, `dataverse.harvard.edu` answered 403 (naming no wait) after about 250 requests within a minute, and
  once more 16 s later, which ends a job (SPEC §2: a 4xx that names no wait is asked once more); a smoke that
  followed a burst of requests met two such 403s on the listing and passed on the transport's retry. So a job
  that reads many planes in quick succession (some 80 a minute) can be refused, whatever the snippet does: it
  already sends the fewest requests the transport allows for a file. Reading every plane needs the files in
  the dataset cache, or a pace the host accepts.
- The size of a picture is not known before its plane is read. A canvas smaller than some file fails at that
  file's plane, not at open; the canvas error's measurement guards against it.
- A file that is not a grey single-page 8-bit TIFF despite its name fails when its plane is read.
- 16-bit pictures are not read (the array is `uint8` without a file being asked for at open).
- The listing has no ETag and no length, so the transport cannot tell a changed listing from the cached one;
  `count`, or a url that names the version, pins what is read. A draft or deaccessioned version is not served
  to an anonymous job.
- Files that Dataverse ingested as tables are served converted under their id; this snippet reads pictures.
- The label is the class over the whole picture, not the outline of anything in it. A raw pixel of 0 inside a
  picture is not told apart from the canvas by the raw alone; the label says where the picture lies.

## Tested on

`examples/dataverse-5o0sf7-tem-carbon-nanomaterial-classes.yaml`: one raw array of all 5,323 files on
[2048, 2048] (`uint8`) with its class label.

- `harness smoke`: ok in 3.0 s from a cold cache, 4,820,610 bytes fetched (the listing, 3,412,756, and the file
  of plane 0, 1,407,854), 5 requests to `dataverse.harvard.edu`; raw and label `[5323, 2048, 2048]`, one
  warning (`label 0: record has no dtype for role 'label'`). `harness crop --n 4` made 4 crops in 3.8 s
  (4,201,246 bytes; 5 draws rejected by the content filter, which is the empty canvas beside a picture), and
  `harness verify` faults them only for `crop.json has no licence` (the record block of the issue states none).
- Through the loader and the harness `io`, 37 planes read whole, raw and label: the first and the last plane,
  the record's sample (`CNT-Cluster/CNT-Cluster-0545.tif`, 510 x 512), one file of each of the 32 file lengths
  and four more. Each raw plane equals an independent decode of the file's bytes (`tifffile.imread`) at the top
  left with 0 beyond, the bytes have the MD5 the listing states, and each label plane holds its folder's id
  over the same height x width and 0 beyond. A plane costs its file's length, once: the label after the raw,
  the raw after the label and a whole plane after a box of it cost 0 bytes more, and 3 requests to the
  gateway.
- Boxes: a box over the edge of a 510 x 512 picture is the picture's part and 0 beyond, raw and label; a box
  beyond the picture is 0. On a canvas of [1040, 1350] a 2048 x 2048 file raises with its name and
  `at least [2048, 2048]`.
- The three listing urls (latest, `versions/1.0`, `versions/1.0/files`) give the same 5,323 names and ids. The
  errors of a missing glob, a wrong count, a `classes` that misses the folders and a missing canvas list what
  is quoted in the example binding's reasons (5 folders with their counts; 32 lengths, 13 sizes).
- On synthetic files through a stand-in `io` (not in the repository; CI admits one new directory): grey and
  grey-palette pages, raw strips, deflate strips and LZW tiles, in name order with digit runs as numbers,
  whole planes and boxes with steps, negative indices and single indices against numpy; the by-range path of
  a file longer than one transport piece (header and the box's rows only), and a host without ranges; and
  that a palette of colours, a falling grey scale, 16 bits, RGB, several pages, MINISWHITE, a file that is no
  TIFF, a restricted file, a file in no folder under `classes`, and a listing that is not JSON or not a
  Dataverse listing each raise and say what they are.
- Not done: every file. Sizes were measured on one file of each of the 32 lengths the listing states, and 5 of
  the 122 files of the longest length were opened (all 2048 x 2048); a sweep of more headers was ended by the
  gateway's 403 (Limits).
