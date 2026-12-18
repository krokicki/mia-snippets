# png-jpeg-binary-masks-osf-folder-i1149

The binary masks of an OSF project (osf.io) that keeps them in a folder as PNG and JPEG files, one file per z
plane (`zyx`, `uint8`): a pixel is 1 where its grey sample is at least `threshold` of full scale (half by default,
128 of 255), else 0.

- **What a file is, is decided for each file by its first bytes, never by its name.** A PNG named `.jpg` is read
  as a PNG, and PNG and JPEG masks may lie in one folder and in one array.
- a **JPEG mask** has one component (grey) and 8 bits a sample. JPEG is lossy: a mask drawn as 0 and 255 comes
  back with greys beside both, and the threshold gives the two values it was drawn with.
- a **PNG mask** is grey, or RGB holding a grey (R = G = B on every pixel), 8 or 16 bits, with or without an
  opaque alpha.

The files are found through the OSF API's listing of the project's storage, which is a JSON:API document and not
an HTML index: `harness list` finds no entry in it, so no glob url can stand for the files, and the record of
such a dataset holds the urls of a sample only. The url bound is the page of the project's storage on osf.io, the
record's `download_url`; the snippet asks the API for the listing. A mask and its picture are paired by the stem
of their names (`Masks/<stem>.jpg` and `Images/<stem>.jpg`), and the planes are ordered by stem.

Written for `osf-uzxpc-al-wire-pitting-corrosion-xct` (issue #1149): X-ray CT slices of an aluminium wire,
`Images/<name>.jpg`, and the masks of its corrosion pits, `Masks/<name>.jpg`, 100 pairs from two scans. The 57
masks of scan `1f` are grey 8-bit PNG files named `.jpg` (1014x992), the 43 of scan `2g` are real JPEGs of one
component (1014x988). What the other snippets make of them: `png-binary-masks-tiff-osf-folder-i719` lists, pairs
and thresholds the same way (the listing, the pairing and the reading of a PNG here are its own, copied) but
reads PNG and TIFF only and raises on the first JPEG; `jpeg-binary-masks-url-i494` thresholds grey JPEGs at 128
but takes one url per mask or a glob over a zip or an HTTP directory index, and OSF gives no index;
`png-jpeg-osf-folder-class-masks-i691` reads the pictures of this project (the example binds its raw arrays with
it) but takes a mask only as a PNG with one colour per class.

## What it reads

- **url**: one, the page of a project's storage, `https://osf.io/<node>/files/<provider>` (`<provider>` is
  `osfstorage`): what a record of such a dataset gives as its `download_url`. The page lists nothing: it is the
  OSF web app, the same few kB for every project. So the snippet takes `<node>` and `<provider>` from the url and
  asks the API for `https://api.osf.io/v2/nodes/<node>/files/<provider>/`, the listing of the same storage. It
  fetches the page as well, once an open: the harness records the validators of a bound url as the array's
  source, and `harness verify` wants them. The API's address is taken as the url too, for a storage or for one
  folder (`.../<provider>/<folder id>/`). No `::`: the pattern for the files goes in `glob`, which also chooses
  a folder (`Masks/*.jpg`), so the storage page serves for any folder of it.
- **the listing**: every page of it is read (`links.next`), 100 entries a page; an API url is fetched as it is
  given, and the API sends 10 entries a page unasked, so a folder that holds many entries itself is bound with
  `?page[size]=100` at the end of such a url. A subfolder is listed through its `relationships.files` link when
  a file the array needs can lie in it: when its path begins as `glob`, or the partner side of `pair`, does
  before its first wildcard. A file's path is its names below the bound folder,
  `Masks/1100Al_s060_98RH03_29Jn20_2g_190.jpg`.
- **what a file is**: `\x89PNG\r\n\x1a\n` at its start is a PNG, `\xff\xd8\xff` a JPEG. Each file is asked by
  itself when its plane is read, the first one at open. A file that is neither raises and says how it starts
  (and that it is a TIFF, a BMP, a GIF, a zip, where the first bytes say so).
- **a JPEG mask**: one component, 8 bits a sample, by its frame header (the first SOF marker, read without
  decoding). It is decoded whole by `imagecodecs.jpeg_decode` (libjpeg-turbo) and a pixel is 1 where the decoded
  grey `g >= threshold x 255` (128 with the default 0.5), else 0. A JPEG of three or four components, or of 12
  or 16 bits, raises and gives its components, bits and size: a colour JPEG is a picture, or a mask whose
  colours the compression did not keep.
- **a PNG mask**: 8 or 16 bits a sample, grey (PNG colour type 0) or RGB (2), with or without alpha (4, 6).
  - The grey sample `g` of a pixel is its one sample, or for RGB the value that R, G and B share. The pixel is 1
    where `g >= threshold x full scale` (full scale is 255 or 65535, so 128 and 32768 with the default 0.5).
  - An RGB file must hold a grey, R = G = B on every pixel; a file where the three differ on any pixel raises,
    with the number of such pixels and the first one's position and colour.
  - An alpha sample must be opaque on every pixel and is then left out; a file where it is not raises and lists
    the alpha values with their pixel counts (a `tRNS` chunk decodes as such an alpha). A palette PNG and a PNG
    of 1, 2 or 4 bits raise, naming the colour type and bit depth.
- **the array**: `zyx`, `(files, height, width)`, `uint8` with the values 0 and 1 whatever its files are; height
  and width are the first file's. A file of another height or width raises when its plane is read, naming the
  file, its kind and the first one: nothing is padded, cropped or resampled, so masks of two sizes are two
  arrays, each with a `glob` of its own. `access` is `plane`; `voxel_size_nm` is None (a PNG's pHYs chunk and a
  JPEG's JFIF density state a print density; the PNGs this was written for have no pHYs chunk and the JPEGs a
  density of 1:1 with no unit).

`open_array` reads the page, the listing and the header of the first file (the file is fetched whole for it, so
that a job without the hosts can open the array from the dataset cache). `read` fetches the file of each plane it
is asked for, whole, decodes it whole and returns the region asked for. Neither format can be entered at a row: a
PNG's rows are one deflate stream, each filtered against the row above, and a JPEG's blocks are one entropy-coded
stream in which each block's mean is coded against the one before. These are files of 1 to 13 kB. The last plane
is kept, so the patches of one mask cost one decoding.

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error says what the folder offers.

- `glob` (needed): fnmatch pattern over the file paths below the folder; `*` also crosses `/`. Bound without it,
  open fails and lists the folders with the number of files and the first names of each, e.g.
  `Images/ (100 files: 1100Al_s060_98RH03_02Jy20_1f_165.jpg, 1100Al_s060_98RH03_02Jy20_1f_166.jpg, ...), Masks/
  (100 files: 1100Al_s060_98RH03_02Jy20_1f_165.jpg, ...), Models/ (2 files: unet_seresnext101.h5,
  unet_standard.h5), Scripts/ (3 files: get_evaluation_metrics.py, ...)`. Choose a pattern that takes the masks
  of one size: `Masks/*.jpg`, or `Masks/*29Jn20_2g_*.jpg` for one scan. The name ending is no guide to the
  format and need not be: every file is read as what it is. A glob that matches nothing (a misspelt folder), a
  `pair` that finds no partner and a wrong `count` get the same list, of every folder.
- `pair` (optional): `[this, other]`, the form of the mask files and that of their pictures: two paths with one
  `*` each, which stands for the stem that a mask and its picture share. `['Masks/*.jpg', 'Images/*.jpg']` pairs
  across two folders; `['*_mask.png', '*.tif']` pairs by name ending inside one. Every file the glob matches
  must be of the form `this`; it is kept only when the listing holds `other` with the same stem, and the planes
  are ordered by stem (as strings). That is the order in which a reader of the pictures that orders by stem
  gives them (`png-jpeg-osf-folder-class-masks-i691` with its `masks` pattern,
  `png-binary-masks-tiff-osf-folder-i719` with its `pair`), so plane z of the labels is the mask of plane z of
  the raw. The partner is looked up in the listing and never fetched. Without `pair` every match of the glob is
  a plane, ordered by path, which is the order of the stems only while no stem holds a character that sorts
  before `.` (a space, `-`, `(`, `+`, `,`: `a-b.png` sorts before `a.png`, the stem `a-b` after `a`). A `pair`
  that fits no file, or finds no partner, says so with the first file and the partner it looked for.
- `count` (optional): the number of planes the array must have; open fails on another number and says how many
  files the glob matches and how many `pair` keeps. smoke's `shapes` gives it.
- `threshold` (optional): a number above 0 and at most 1, default 0.5; anything else raises and says so. It is
  the share of full scale from which a pixel is 1. How to choose it: leave it out. Half is the value furthest
  from both 0 and 255, which is what a mask that went through JPEG needs (its greys stay near the two ends), and
  it is where the edge of a shape drawn with smooth edges lies (the pixel the shape covers at least half of).
  Set another value only when the dataset says where its edges lie, and say where it comes from in `reasons`.
  Nothing about the file has to be looked up to choose it.

## Known limits

- **One size.** The files of an array have one height and width; the files of another size go in an array of
  their own, by `glob`. Only the first file's header is read at open, so a file of another size is found when
  its plane is read: bound as one array, the 100 masks of the example open as `(100, 1014, 992)` and plane 57
  raises `Masks/1100Al_s060_98RH03_29Jn20_2g_190.jpg (a JPEG) is 1014x988 (height x width), the first file of
  the array (Masks/1100Al_s060_98RH03_02Jy20_1f_165.jpg) 1014x992`.
- **A grey file is thresholded whatever it shows.** The snippet does not judge whether a file looks like a mask:
  a `glob` that names the pictures (grey JPEGs, in the example under the masks' own file names in `Images/`)
  gives their pixels at or above 128, without an error. `harness describe --binding` shows it (a
  `fraction_nonzero` of a picture, not of a mask). The background is black and the shapes white; an inverted
  mask is read inverted.
- **Masks only.** A picture is another snippet's (`png-jpeg-osf-folder-class-masks-i691` for PNG and JPEG
  pictures of an OSF folder, `png-binary-masks-tiff-osf-folder-i719` for TIFF ones). A TIFF raises here.
- **Binary only.** Every shape of a mask is 1: no instance ids, no classes. Shapes that touch are one region.
- **A JPEG's pixels are read as stored.** An Exif orientation is not applied (the JPEGs this was written for
  carry a JFIF header and no Exif).
- **Rate limits.** A file costs files.osf.io two requests (the HEAD and the GET that `io.fetch` makes; the GET
  is redirected to the object storage), and the host allows a number of requests in a time, after which it
  answers 429 for some minutes. The harness waits and asks again.
- **Where the files are read.** A file is read from the `links.upload` url of its listing entry (its storage
  url, `https://files.osf.io/v1/resources/<node>/providers/<provider>/<id>`), which is where `links.download`
  (`https://osf.io/download/<id>/`) redirects to; an entry without it is read from `links.download`. The job
  needs the hosts `osf.io` (the bound page, and a file whose entry has no `links.upload`), `api.osf.io`,
  `files.osf.io` and the storage host the latter redirects to.
- **Whole files.** Every file is fetched whole (`io.fetch`) and decoded whole, so it suits files of a few MB.
  The dataset cache keeps them, and a job without the hosts reads the listing and the files from there.
- **The source's validators are the page's.** The validators recorded for the bound url are those of the web
  app's page (its ETag changes when OSF deploys the app, not when the project's files do). What tells a changed
  folder is `count`, the listing itself, and the size and kind checks of each plane.
- **A changing listing.** The listing's JSON carries each file's download count and has no ETag, so its cache
  entry is told apart by its length alone; a count that gains a digit between the HEAD and the GET of a page
  fails that open with a length error, and a rerun reads it.
- One url, one folder tree; at most 200 listing pages. A partner is looked for in the same listing.
- **Tested on real data**: baseline one-component JPEGs and grey 8-bit PNGs. Lossless and optimised-Huffman
  JPEGs, RGB and 16-bit PNGs and PNGs with alpha were tested on files written for the test. A progressive JPEG
  is whatever `imagecodecs.jpeg_decode` makes of it and was not tested (the test environment writes none), nor
  was an interlaced PNG.

## Tested on

`examples/osf-uzxpc-al-wire-pitting-corrosion-xct.yaml`: two raw arrays (through
`png-jpeg-osf-folder-class-masks-i691`) and two label arrays through this snippet, all on
`https://osf.io/uzxpc/files/osfstorage`: scan 1f `zyx (57, 1014, 992) uint8` and scan 2g
`zyx (43, 1014, 988) uint8`, the labels with the values 0 and 1.

Every plane of both label arrays was read through the harness loader and compared with a decoding that shares no
code with the snippet, and all 100 are equal:

- each **PNG** inflated with zlib and unfiltered by hand, then cut at 128: 57 of 57 equal;
- each **JPEG** through a baseline decoder written for the test (Huffman decoding, dequantisation, a
  floating-point inverse DCT), then cut at 127.5: 43 of 43 equal on every pixel. libjpeg's integer inverse DCT
  can differ from the exact one by 1, which could move a pixel only where the exact value is within 1 of the
  cut; no pixel of the 43 files is.

The same run reads a region (`z 3:6, y 100:356, x 200:456`) of each array and finds it equal to that region of
the whole planes. It had no hosts: it read the page, the listing and the files from the dataset cache that an
earlier job with the hosts had filled, which is how a re-stage reads them.

What the files hold:

- **Masks of scan 1f** (`Masks/*02Jy20_1f_*.jpg`, 57 files of 1,246 to 1,610 bytes): PNG, 1014x992, 8-bit grey
  (colour type 0), not interlaced, no chunk but IHDR, IDAT and IEND. 57,308,660 pixels are 0 and 19,298 are 255;
  7,658 lie strictly between, spread evenly (1,647 in 1..63, 2,036 in 64..127, 1,945 in 128..191, 2,030 in
  192..254, with 127 and 128 both present): the edges of shapes drawn smooth, which the cut at 128 decides.
- **Masks of scan 2g** (`Masks/*29Jn20_2g_*.jpg`, 43 files of 12,284 to 12,787 bytes): baseline JPEG (SOF0), one
  component, 8 bits, 1014x988, a JFIF header with a density of 1:1 and no unit, one quantisation and two Huffman
  tables, no Exif, no restart markers. Decoded they hold 0..41 and 219..255 and nothing between, the greys JPEG
  leaves beside 0 and 255: any threshold from 0.17 to 0.85 reads them the same.
- **Read**: a plane has 174 to 812 pixels of 1 in scan 1f (median 396, of 1,005,888) and 78 to 328 in scan 2g
  (median 244, of 1,001,832); no plane is empty.
- **The issue's two files**, read one after the other in one process: `Masks/1100Al_s060_98RH03_02Jy20_1f_165.jpg`
  (plane 0 of the first array, PNG; stored 1,005,358 pixels of 0, 337 of 255, 106 in 1..127 and 87 in 128..254,
  45 distinct values, as the record says) reads as 424 pixels of 1, and
  `Masks/1100Al_s060_98RH03_29Jn20_2g_190.jpg` (plane 0 of the second, JPEG, the file that failed; decoded
  1,001,641 pixels of 0, 37 of 255, 113 in 1..27 and 41 in 228..254) as 78.
- **Names**: the 100 names of `Masks/` are those of `Images/`. Each stem ends in a slice number of three digits
  (165 to 502 in scan 1f, 190 to 910 in scan 2g), so the order of the stems is the order of the slices.
- **Pairing, on the pixels**: drawn on its picture, the outline of the mask lies on the dark pits at the rim of
  the wire's bright cross-section, on planes 0 and 28 of scan 1f and on planes 0 and 21 of scan 2g; the
  overlays of `harness preview` show the same on crops of both scans.

`harness smoke` on the example: ok, shapes raw `[57, 1014, 992]` and `[43, 1014, 988]`, labels the same, no
warning, no error. `harness describe --binding`: each label array has one id (1) on its five planes,
`fraction_nonzero` 0.0002 to 0.0006 in scan 1f and 0.0001 to 0.0003 in scan 2g, in 1 to 4 connected components.
`harness crop` and `harness verify` pass on it (6 of 6 crops, from both scans; the record block of the issue
carries no licence, which `verify` wants, so the test's copy of the record was given a stand-in).

Tests written for this snippet (not in the repository: a pull request adds one snippet directory only), run
through the harness loader with a stand-in for `io` that serves a made-up OSF listing in pages: one array of
PNG files named `.jpg` and JPEGs, read in stem order, a JPEG after a PNG and a PNG after a JPEG; baseline,
lossless and optimised-Huffman JPEGs, one with fill bytes and a comment before its frame header, an all-black
and an all-white one; a lossy JPEG giving the mask it was drawn with; grey, RGB, grey-with-alpha, 16-bit grey
and 16-bit RGBA PNGs; thresholds 0.000001 to 1 on 8 bits, with samples of 126 to 129 beside the cut, and 0.25 on
16 bits; stems of which one is the start of another (`a`, `a-b`, `a_b`), with and without `pair`; a file
without a partner; the storage page, the API listing and the API listing with a page size as the url; regions
with whole numbers, slices, steps and an empty z range; that open fetches the first file only and that a
picture is never fetched; and every error named above (a JPEG of three components, of 12 bits, without a frame
header, with a cut scan; an RGB PNG whose samples differ, an alpha that is not opaque, a tRNS chunk, a palette,
a 1-bit file; another size of either kind; a TIFF, an empty file and a text file; each wrong param, a misspelt
folder, a wrong count, a pair without partners, a url that is no listing).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
