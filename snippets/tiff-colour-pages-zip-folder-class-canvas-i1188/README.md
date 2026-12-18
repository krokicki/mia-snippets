# tiff-colour-pages-zip-folder-class-canvas-i1188

Reads **multi-page colour TIFFs of differing height and width that are members of a zip**, every file a glob
chooses, as one `zcyx` array with every page of every file as a z plane; and, with `classes`, **the class that a
file's folder stands for** as a label on the same planes (`zyx`).

Written for `zenodo-10462310-birch-pollen-flat-selection` (Zenodo 10462310): two zips hold 1612 deflated TIFFs of
single pollen grains, 13 pages each (8 bit, JPEG-compressed YCbCr, 3 samples a pixel), 76 to 302 pixels high and
88 to 340 wide, sorted into the folders `Betula_flat_*` and `Betula_nonflat_*`. The snippets that read colour
pictures of differing size from a zip take one page per file, and those that read multi-page TIFFs take grey
pages of one size; none gives a folder's class on such planes.

## Binding

- **URLs.** Each url is a zip that holds the TIFFs (a plain file url, no `::`). Several zips make one array, their
  files in the order of the urls.
- **`glob`** (always needed). An fnmatch pattern over the zip's member names (`*` also crosses `/`, letters match
  in their own case only): `birch_pollen_selection_training_data/Betula_*_train/*.tif`. Left out, or matching
  nothing, the error lists the zip's folders with the number of files of each extension and a first file; the
  glob is read off that list. macOS sidecars (`__MACOSX/`, `._*`) are never taken.
- **`pages`** and **`canvas`** (always needed). The number of pages each file has, and `[height, width]` of every
  plane. **Bind once without them**: open then takes each zip whole, reads every file the glob chooses and fails
  with a statement of what they are, for example

  > All 1086 files that params.glob chooses were read to measure them, their zips taken whole. Page counts: 13
  > pages in 1086 files. Their pages are 77 to 302 pixels high and 88 to 340 wide (height x width; 1 fit 128x128,
  > 1033 fit 256x256, 1086 fit 512x512); the tallest file is '…/41-LiBPA 13.18-13.19 x6000 y6500-0.tif'
  > (302x267), the widest '…/69-LiBPA 13.18-13.19 x5200 y1000-0.tif' (278x340). The smallest canvas that holds
  > them all is canvas: [302, 340], of which 60% would be 0 around the pages. The files' folders, which
  > params.classes maps to ids for the label, are 'Betula_flat_train' (456 files), 'Betula_nonflat_train' (630
  > files)

  Copy `pages` and `canvas` from it. Files with another page count are named there, and files that are not
  colour TIFFs make that open fail with each one's name and what it is.
- **`classes`** (the label). A mapping of folder names to ids from 0 to 255; the array is then the label of the
  image array that has the same urls and other params. A file's folder is the last folder of its member name.
  Every folder of the chosen files needs an entry; a mapping that lacks one fails at open, before any file is
  read, with the folder names and their numbers of files. Names that no file has are allowed, so one mapping
  serves the arrays of several zips.
- **`exclude`**. A list of member names, or patterns over them, of files that match `glob` and are left out: for
  the files the statement names (another page count, not a colour TIFF). An entry that matches nothing raises.
- **`count`**. The number of files the array must have, checked against the zips' directories at open.
- **`staged`**. `true` takes each zip whole at open and reads every file from that copy.

No param needs `harness describe`: the errors above state what the zips and the files offer.

## The arrays

- **Images: `zcyx (files x pages, 3, height, width)` uint8.** The files are in the order of the urls and, within
  a zip, of their full member names compared as strings; a file's pages are in file order. Plane `z` is page
  `z % pages` of file `z // pages`. c is red, green, blue.
- **z is a page index, not a depth.** The snippet does not know what a file's pages are (a focus series, time
  points, repeats); it gives them as consecutive planes and gives no spacing. The last page of a file is
  followed by the first page of the next file. Say in the binding what z is.
- **Canvas.** A page's pixels are unchanged in the centre of its plane, at row `(height - h) // 2` and column
  `(width - w) // 2`; the rest of the plane is 0. Nothing is cropped or resampled. The 0 is fill, not data.
- **Label: `zyx (files x pages, height, width)` uint8.** Plane `z` holds the id of its file's folder on the
  pixels the file's pages occupy on the canvas, and 0 around them. The class belongs to the file, so all its
  planes carry it; it covers the whole picture and is not an outline of what the picture shows.
- **Colour.** Pages stored as RGB are returned as stored. Pages stored as JPEG-compressed YCbCr (photometric 6)
  are returned as the RGB the JPEG decoder (libjpeg, through tifffile and imagecodecs) converts them to, chroma
  upsampled. On the example file the result equals the JFIF conversion of the decoder's own YCbCr output on
  every pixel of the three pages compared.
- **`voxel_size_nm`** is None: only one file's header is read at a time, and the files here state none
  (resolution 1/1 without a unit).
- **`access`** is `plane`: a region that meets the page costs its file and the decoding of that page.

## What files it reads

Classic or BigTIFF files whose pages (every IFD of the file) are full-resolution colour pages of 8 bits a
sample with 3 samples a pixel stored together (`YXS`), photometric RGB, or YCbCr with JPEG compression, all of
one height and width within a file, in any strip or tile layout and compression that tifffile decodes. Refused,
each with what the file is: grey or palette pages, 16 bit samples, a fourth sample, samples in separate planes,
uncompressed YCbCr, reduced-resolution pages, pages of several sizes in one file, and files that do not start as
a TIFF.

## How it reads

- **Opening with `canvas` and `pages`** reads each zip's directory (the tail of the zip) and no file: the planes
  are counted from the member names. The four arrays of the example opened and read one patch each for 2.1 MB.
- **A file is read when a plane of it is first asked for**, whole: one zip member, inflated and CRC-checked by
  `io.fetch` in one request (29 to 232 KB a file here) and kept in the job's cache, so the label of a plane
  costs nothing more than its image did. A whole member is the least a page costs: the members are deflated, the
  IFD of a page lies in front of its strips throughout the file, and the label needs the page size too.
- **A file is checked at that first read**: it must be a TIFF as described above, with `pages` pages no larger
  than the canvas. Otherwise the read fails and names the file, its page count and its size. A file with another
  page count would shift every plane after it, and nothing is cropped to fit a canvas.
- **Decoding** is one page at a time; the last page decoded and the last 8 files parsed are kept, so the
  channels and patches of a plane, and the planes of a box several planes deep, cost one read of the file.
- **Measuring** (opening without `canvas` or without `pages`) takes each zip whole with `io.fetch` and reads
  every chosen file: 116.4 MB and 85 s for the 1086 training files, 47.1 MB and 49 s for the 526 test files on
  the example host. It is how a binding is written and is not paid again by the binding it produces.

## Limits

- **A canvas or page count that was guessed can pass a smoke test and fail later**: they are checked file by
  file as files are read, not at open, which is what keeps the open at the cost of the zip directories. Take
  both from the measuring statement, which covers every file.
- The share of 0 on the planes is the price of one array for files of many sizes (60% and 33% in the example).
  There is no way here to bind size classes as separate arrays other than by `glob` and `exclude`.
- One class per file, from its folder's name only; two folders of the same name under different parents share
  an entry of `classes`.
- A job that reads most files makes a request a file unless `staged` is true (the example host limits the rate
  of requests; `io` waits as it asks).
- Zips inside zips, and TIFFs outside a zip, are not read.

## Tested on

`examples/zenodo-10462310-birch-pollen-flat-selection.yaml`: the training zip as `zcyx (14118, 3, 302, 340)` and
the test zip as `(6838, 3, 206, 224)`, each with its class label; `harness smoke` ok for 2.1 MB. The planes and
labels of 28 files were compared, on every pixel of all 13 planes and on boxes with steps, single rows and
fill-only regions, with `tifffile.imread` of the members placed on the canvas by hand: the three files the issue
names (`Betula_flat_train/51-LiBPA 13.12-13.13 x3200 y6750-3.tif` 242x260, `Betula_flat_train/52-LiBPA
13.30-13.31 x6800 y10250-0.tif` 217x240, `Betula_nonflat_test/20-KM23B 600-700 61-62 Axioskop 40 Greifswald 0.63
Adapter x2400 y9250-3.tif` 178x173), the tallest and the widest training file, and 23 drawn at random, with
`staged` and without. The sizes the measuring statement gives agree with a separate pass of tifffile over all
1612 files. `harness crop --n 4` made its four crops for 2.3 MB and `harness verify` passed them.
