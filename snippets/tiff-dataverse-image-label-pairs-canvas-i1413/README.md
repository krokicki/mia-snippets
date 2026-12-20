# tiff-dataverse-image-label-pairs-canvas-i1413

The picture and label TIFFs of a Dataverse dataset that holds them as loose files, a pair per region: an 8-bit
RGB picture `<stem>.tif` and its integer label `<stem>-1.tif`, of a height and width that differ from pair to
pair. One pair is one z plane on a canvas: the pictures as `zcyx` `uint8`, their labels as `zyx` on the same
planes. A Dataverse dataset has no zip and no HTTP directory index, only a JSON file listing; `open_array`
fetches that listing and the first pair's file, and a plane costs its own file when it is read.

Written for `harvarddv-jgeqps-dab-mouse-brain-cells-stardist` (issue #1413): 127 regions of DAB-stained mouse
brain sections on Harvard Dataverse (doi:10.7910/DVN/JGEQPS), 254 files, 140,808,685 bytes, named
`<uuid>_r<N>.tif` (the picture) and `<uuid>_r<N>-1.tif` (its cell instance label), of 127 different sizes from
154 to 858 pixels high and 182 to 1393 wide. `tiff-imagej-points` reads one such pair by its two file urls;
`tiff-dataverse-folder-class-canvas-lazy-i1281`, which this one is modelled on, reads a Dataverse listing but
grey pictures and the class of a folder, not RGB pictures with label files.

## What it reads

- **url**: one, the dataset's JSON file listing, on any Dataverse host:
  `https://<host>/api/datasets/:persistentId/?persistentId=<doi>` (the latest version; the files are at
  `data.latestVersion.files`), `.../versions/<n.m>?persistentId=<doi>` (one version, `data.files`) or
  `.../versions/<n.m>/files?persistentId=<doi>` (`data`). It is fetched whole with `io.fetch`, once per job: the
  API states no length for it, so it cannot be read by range (here 162,317 bytes).
- **the files**: each entry of the listing gives a file's name (`label`), its folder (`directoryLabel`, absent
  here), its id (`dataFile.id`) and its length (`dataFile.filesize`). File `<id>` is read from
  `https://<host>/api/access/datafile/<id>` of the listing's host, which redirects to a signed storage link
  (here on `dvn-cloud-iqss.s3.amazonaws.com`; the job needs both hosts).
- **the pairs**: the files named `.tif` or `.tiff` (any case) take part, by `folder/name` without the ending.
  One whose name ends in `label_suffix` (`-1`) is a label and its picture is the file named without the suffix;
  every other TIFF is a picture and must have a label. A picture without a label, a label without a picture, two
  TIFFs of one name and a `restricted` file each raise at open and are named. Files with other endings take no
  part. The pairs are in the order of the pictures' names **as text**, and pair k is plane k of both arrays, so
  plane k of the label is the label of plane k of the raw. z is a pair's place in that order, not a depth and
  not a time: the planes are separate regions.
- **role `image`**: `zcyx`, `(pairs, 3, canvas height, canvas width)`, `uint8`, red, green and blue as c. A
  picture is a TIFF of a single page of three unsigned 8-bit samples per pixel, photometric RGB.
- **role `label`**: `zyx`, `(pairs, canvas height, canvas width)`, in the integer type of the first pair's
  label (`uint16` here). A label is a TIFF of a single page of one integer sample per pixel (8, 16 or 32 bits),
  photometric MINISBLACK; its values are returned as they are (here instance ids: 0 = background, 1..N the cells
  of that region). Every label of the array must be of that type, and label k must have the height and width of
  picture k: the label read looks at its picture's header once per plane and raises if they differ.
- **the canvas**: every plane is `canvas` [height, width]. A file lies unchanged at the top left of its plane
  (file pixel (y, x) is plane pixel (y, x)) and the plane is 0 beyond it: black in the raw, background in the
  label. Nothing is cut or scaled. The sizes of the files are not read at open, so a picture higher or wider
  than the canvas raises when its plane is read, with its name, its size and the canvas that holds it.
- **voxel size**: the image array reports `y` and `x` in nm where the first picture is an ImageJ file with a
  calibrated unit (nm, µm, mm, cm; ImageJ writes the micro sign as `\u00B5`) and resolution tags, which count
  pixels per that unit: here unit µm and 1955798/1000000 pixels per µm, 511.3 nm. Every other picture must
  state the same when it is read, or it raises: the array reports one size. A file without such a unit states a
  print density at most, and the array reports None. The label array reports None (the label files state no
  pixel size; the harness takes the raw's). z has no size.
- **what a read costs**: `access` is `plane`. A file of up to 8 MiB (every file here; the longest is 1,973,067
  bytes) is staged whole with `io.fetch` when its plane is first asked for, whatever the box, and stays in the
  dataset cache. A longer file is read by range: its header, and of a box the rows it covers where the pixels
  are stored uncompressed in one run, else the strips or tiles those rows lie in (RGB stored as three planes is
  decoded whole). A host that serves no ranges has the file staged whole. A label plane's first read also
  stages its picture, for the header; the raw of the same plane then costs nothing more.
- **a file that is not the file**: the bytes must be as many as the listing states. The Dataverse gateway
  answers with an HTML page and status 200 while it is under maintenance, for a file as for the listing; such a
  body raises and says so, instead of being read as a broken TIFF.

## Choosing the params

No param needs `harness describe`: each error lists what the listing offers.

- `role`: `image` for the raw, `label` for its label, both with the same url, `canvas`, `count` and
  `label_suffix`. Left out, the error states how many pairs the listing holds and names the first two.
- `label_suffix`: leave it out for `a.tif` / `a-1.tif`. For another naming, any suffix that does not pair the
  files raises with the pictures and labels left without a partner and with the suffixes by which one TIFF's
  name continues another's, each with the number of such files (here `'-1' (127)`): the suffix is the one whose
  count is the number of pairs.
- `count`: the number of pairs, from the `role` error or the record; another number raises with the count found.
  A listing url without a version follows the dataset's latest version, so `count` is what notices a new one.
- `canvas`: leave it out (or give `'sizes'`) and the error states measured sizes: the pictures of the 16 longest
  files and of 16 spaced through the rest (every picture where there are 32 or fewer) are staged and listed as
  height x width with their plane, name and length, longest first, with the canvas that holds them. The listing
  gives each file's length, and an uncompressed picture is as long as its pixels and a header, so the longest
  files are the largest pictures, but a length does not say how high a picture is: a picture that was not
  measured and is larger raises with its name and the canvas it needs when its plane is read. Here the error
  gives [858, 1393], which is also what all 127 pictures measure.

## Limits

- **The Dataverse gateway limits requests.** Every request for a file goes to the Dataverse host, which
  redirects it to storage, and a file's first use is three such requests through the harness transport: its
  HEAD (the signed link refuses it), its one-byte GET for the file's size, and the file. While this snippet was
  written, `dataverse.harvard.edu` answered 403 (naming no wait) after about 300 requests at 100 a minute and
  kept doing so for some three minutes, which ends a job (SPEC §0: a 4xx that names no wait is asked once
  more). So a job that reads many planes in quick succession can be refused, whatever the snippet does: it
  sends the fewest requests the transport allows for a file. Reading all 127 pairs is 762 requests where the
  cache is empty.
- The size of a picture is not known before its plane is read. A canvas smaller than some file fails at that
  file's plane, not at open.
- Most of a plane can be fill: here the canvas that holds the largest picture is 81% fill over the 127 planes,
  and 28 pictures are under 256 pixels high or wide. A raw pixel of 0 beyond a picture is fill; inside a
  picture the label says where cells are, and a label of 0 is background in the picture and beyond it alike.
- Complete pairs only: a listing with a picture that has no label (or a label without its picture) is not read,
  and there is no param that leaves files out.
- Pictures are 8-bit RGB only, labels one integer sample; a grey picture, 16-bit RGB, a float mask, a palette
  file or a multi-page file raises when its plane is read, with its name and what it holds.
- The pictures of one array state one pixel size (or none); a deposit whose pictures differ in it is not read.
- Label ids are per file: the same id on two planes is two objects.
- The listing has no ETag and no length, so the transport cannot tell a changed listing from the cached one;
  `count`, or a url that names the version, pins what is read. A draft or deaccessioned version is not served
  to an anonymous job.

## Tested on

`examples/harvarddv-jgeqps-dab-mouse-brain-cells-stardist.yaml`: the 127 pictures on [858, 1393] (`zcyx`
`uint8`) with their instance labels (`zyx` `uint16`).

- `harness smoke`: ok in 3.1 s from a cold cache, 2,717,312 bytes fetched (the listing, 162,317, and the first
  pair's two files, 1,533,131 and 1,021,864); raw `[127, 3, 858, 1393]`, label `[127, 858, 1393]`, no warnings.
  `harness crop --n 4` made 4 crops in 4.8 s (7,522,161 bytes; planes 57 and 91, two of them placed on an
  annotation; 1 draw rejected by the content filter, which is the empty canvas beside a picture, and 1 for
  overlap), each with a voxel size of 511.3 nm, and `harness verify` faults them only for `crop.json has no
  licence` (the record block of the issue states none). Two smokes before that one failed on the listing:
  Harvard Dataverse was under maintenance and answered every url with an HTML page and status 200, which the
  snippet's error names.
- Every file: all 254 files were fetched through the harness `io` from `dataverse.harvard.edu` (140,808,685
  bytes; each file's MD5 is the one the listing states) and every plane was then read through the loader and
  this snippet from those bytes, raw and label, whole and as a 256 x 256 box over the picture's lower right
  corner (with and without a single c): each equals an independent decode of its file (`tifffile.imread`) at
  the top left of the plane and 0 beyond. All 127 pictures are single-page uncompressed big-endian RGB `uint8`
  ImageJ files (1.53a) stating 1955798/1000000 pixels per µm; all 127 labels are single-page uncompressed
  big-endian `uint16` with consecutive ids from 0 (16 to 252 values a file, 12,298 cells in all, 2% to 23% of a
  picture's pixels labelled); every label has its picture's height and width. During that sweep the gateway
  twice refused requests (403, Limits) and once sent its maintenance page with status 200 in place of a file,
  which is why the read checks a file's length against the listing.
- The errors on the real listing: a missing `role`, `count: 126`, `label_suffix: _mask` (lists `'-1' (127)`), a
  missing `canvas` (32 pictures measured, 33 files asked for, `[858, 1393]`), and a canvas of [800, 1393], on
  which plane 68 (`769d59a2-c15d-4eed-933e-0d54f7bddc49_r2.tif`, 858 x 482) raises with `at least [858, 1393]`.
- On synthetic files through a stand-in `io` (not in the repository; CI admits one new directory): big- and
  little-endian files, single and several raw strips, deflate strips with a predictor, LZW tiles and RGB stored
  as three planes, in folders and without, through the three listing forms; whole planes and boxes with steps,
  negative indices and single indices against numpy, and IndexError beyond the array; the by-range path of a
  file longer than 8 MiB (the header and the box's rows only) and a host without ranges; what open and a read
  ask for (open: the listing and the first pair's file of the role; a label plane: its label and, once, its
  picture); and that a picture without a label, a label without a picture, two TIFFs of one name, a restricted
  file, a listing that is not JSON or not a Dataverse listing, two urls, a label of another size or type than
  its picture's or the first label's, a float label, a grey or 16-bit picture, several pages, a file that is no
  TIFF, a body of another length than the listing states and a picture with another pixel size each raise and
  say what they are.
