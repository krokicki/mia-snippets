# png-binary-masks-tiff-osf-folder-i719

The images and the masks of an OSF project (osf.io) that keeps them in two folders, one file per z plane (`zyx`):

- a **PNG is a mask** drawn as white shapes on black whose edges hold greys in between. It is read as a binary
  mask, `uint8`: 1 where the grey sample is at least `threshold` of full scale (half by default), else 0. The
  masks of one array need not be of one PNG kind: grey files and RGB files that hold a grey are read alike.
- a **TIFF is an image** of one grey page, read as stored: its values and its dtype.

The files are found through the OSF API's listing of the project's storage, which is a JSON:API document and not
an HTML index: `harness list` finds no entry in it, so no glob url can stand for the files, and the record of
such a dataset holds the urls of a sample only. The url bound is the page of the project's storage on osf.io, the
record's `download_url`; the snippet asks the API for the listing. A file and its partner are paired by the stem
of their names, across folders and name endings (`Masks/<stem>.png` and `Images/<stem>.tiff`), and both arrays
are ordered by stem.

Written for `osf-b2wdg-afm-polymer-crystallites` (issue #719): atomic force microscopy images of polymer
crystallites, `Images/<stem>.tiff` (8-bit grey) and `Masks/<stem>.png`, 491 pairs of 512x512, beside `Models/`
(13 files, 4.78 GB) and `Scripts/*.py`. What the other snippets make of it: `png-osf-folder-glob-i470` lists and
pairs the same way (the listing and pairing here are its own, copied) but reads grey PNGs only and returns the
stored greys; `png-antialiased-masks-i430` thresholds a grey mask but takes plain urls, zip members and HTTP
directory globs, not an OSF folder, and reads an RGB file as an instance mask of coloured objects;
`tiff-osf-folder-canvas-krokicki-109` reads the TIFFs but pairs by name ending inside one folder only, so it
cannot say that `Images/<stem>.tiff` belongs to `Masks/<stem>.png`.

## What it reads

- **url**: one, the page of a project's storage, `https://osf.io/<node>/files/<provider>` (`<provider>` is
  `osfstorage`): what a record of such a dataset gives as its `download_url`. A binding's urls must be on the
  record's hosts, and for such a record that is `osf.io`, not `api.osf.io`. The page lists nothing: it is the OSF
  web app, the same few kB for every project, which asks the API for the files in the browser. So the snippet
  takes `<node>` and `<provider>` from the url and asks the API for
  `https://api.osf.io/v2/nodes/<node>/files/<provider>/`, the listing of the same storage. It fetches the page
  as well, once an open: the harness records the validators of a bound url as the array's source, and `harness
  verify` wants them. The API's address is taken as the url too, for a storage or for one folder
  (`.../<provider>/<folder id>/`). No `::`: the pattern for the files goes in `glob`, which also chooses a folder
  (`Masks/*.png`), so the storage page serves for any folder of it.
- **the listing**: every page of it is read (`links.next`), 100 entries a page; an API url is fetched as it is
  given, and the API sends 10 entries a page unasked, so a folder that holds many entries itself is bound with
  `?page[size]=100` at the end of such a url. A subfolder is listed through its `relationships.files` link, 100
  entries a page, when a file the array needs can lie in it: when its path begins as `glob`, or the partner side
  of `pair`, does before its first wildcard. A file's path is its names below the bound folder,
  `Masks/FKAA_001_50C_0650A.png`.
- **what a file is** is told by its first bytes, not by its name, and the first file of an array says what the
  array is: masks (PNG) or images (TIFF). A file of the other kind in the same array raises when its plane is
  read, and a file that is neither raises and says how it starts.
- **a mask (PNG)**: 8 or 16 bits a sample, grey (PNG colour type 0) or RGB (2), with or without alpha (4, 6).
  - The grey sample `g` of a pixel is its one sample, or for RGB the value that R, G and B share. The pixel is 1
    where `g >= threshold x full scale` (full scale is 255 or 65535, so 128 and 32768 with the default 0.5), and
    0 elsewhere.
  - An **RGB file must hold a grey**: R = G = B on every pixel. Such a file is a grey mask that its writer
    saved as colour, and it is read exactly as the grey file with the same values would be. A file where the
    three differ on any pixel raises, with the number of such pixels and the first one's position and colour: a
    colour is not a share of a shape, and a mask of coloured objects is another snippet's
    (`png-antialiased-masks-i430`, `png-colour-coded-instances-i324`).
  - An alpha sample must be opaque on every pixel and is then left out; a file where it is not raises and lists
    the alpha values with their pixel counts (a `tRNS` chunk decodes as such an alpha). A palette PNG and a PNG
    of 1, 2 or 4 bits raise, naming the colour type and bit depth.
  - Bit depth, colour and alpha may differ from file to file within one array: the array is `uint8` with the
    values 0 and 1 whatever its files are.
- **an image (TIFF)**: one page of one grey sample per pixel with black as 0 (PhotometricInterpretation
  MINISBLACK), any compression tifffile reads, classic or BigTIFF. Its values are returned as stored, in the
  first file's dtype. Several pages, colour, a palette, an inverted grey (MINISWHITE) and a dtype other than the
  first file's raise when the plane is read (the first file's at open), each naming the file and what it is.
- **the array**: `zyx`, `(files, height, width)`; height and width are the first file's. A file of another
  height or width raises when its plane is read, naming the file and the first one: nothing is padded, cropped
  or resampled. `access` is `plane`; `voxel_size_nm` is None (a PNG's pHYs chunk and a TIFF's resolution tags
  state a print density; of the files this was written for no PNG has a pHYs chunk, and the TIFFs have no
  resolution tag or a resolution of 1 with no unit).

`open_array` reads the page, the listing and the header of the first file (the file is fetched whole for it, so
that a job without the hosts can open the array from the dataset cache). `read` fetches the file of each plane it
is asked for, whole, decodes it whole and returns the region asked for: a PNG's rows are one deflate stream, each
filtered against the row above, and these are files of a few hundred kB at most, which cost the host one fetch
each however they are read. The last plane is kept, so the patches of one image cost one decoding.

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error says what the folder offers.

- `glob` (needed): fnmatch pattern over the file paths below the folder; `*` also crosses `/`. Bound without it,
  open fails and lists the folders with the number of files and the first names of each, e.g.
  `Images/ (491 files: FKAA_001_50C_0615A.tiff, FKAA_001_50C_0630A.tiff, FKAA_001_50C_0650A.tiff,
  FKAA_001_50C_0690A.tiff, ...), Masks/ (491 files: FKAA_001_50C_0615A.png, ...), Models/ (13 files:
  sam_vit_h_4b8939.pth, ...), Scripts/ (2 files: dataset.py, evaluate.py)`. Choose a pattern that takes one kind
  of file: `Masks/*.png` for the labels, `Images/*.tiff` for the raw. A glob that matches nothing (a misspelt
  folder), a `pair` that finds no partner and a wrong `count` get the same list, of every folder.
- `pair` (optional): `[this, other]`, the form of this array's files and that of their partners: two paths with
  one `*` each, which stands for the stem that a file and its partner share. `['Masks/*.png', 'Images/*.tiff']`
  on the masks and `['Images/*.tiff', 'Masks/*.png']` on the images pair across the two folders and the two name
  endings; `['*.tiff', '*_mask.png']` and its reverse pair by name ending inside one folder. Every file the glob
  matches must be of the form `this`; it is kept only when the listing holds `other` with the same stem, and the
  planes are ordered by stem. Give it on both arrays of a raw and its labels: they then hold the same stems in
  the same order, whatever else the folders hold. Without it every match of the glob is a plane, ordered by path,
  which is the order of the stems only while no stem holds a character that sorts before `.` (a space, `-`, `(`,
  `+`, `,`: `a-b.png` sorts before `a.png`, the stem `a-b` after `a`). A `pair` that fits no file, or finds no
  partner, says so with the first file and the partner it looked for.
- `count` (optional): the number of planes the array must have; open fails on another number and says how many
  files the glob matches and how many `pair` keeps. smoke's `shapes` gives it.
- `threshold` (optional, masks only): a number above 0 and at most 1, default 0.5; anything else raises and says
  so. It is the share of full scale from which a pixel is 1. How to choose it: leave it out. Half is where the
  edge of a shape drawn with smooth edges lies (the pixel the shape covers at least half of), and it is also the
  value furthest from both 0 and 255, which is what a mask that went through a lossy step needs (see the RGB
  files below). Set another value only when the dataset says where its edges lie, and say where it comes from in
  `reasons`. Nothing about the file has to be looked up to choose it. Given on an array of images it raises,
  since an image is read as stored.

## Known limits

- **One size.** The files of an array have one height and width. A folder of files of differing size needs a
  snippet that places them on a canvas (as `tiff-osf-folder-canvas-krokicki-109` does for TIFF).
- **Sizes and kinds are checked plane by plane.** Only the first file's header is read at open; another file's
  size, and whether an RGB mask holds a grey, is known when its plane is read. A label array is paired with its
  raw by the two arrays' shapes, so a pair whose image and mask both differ from their arrays' first files fails
  on whichever is read first.
- **A PNG is a mask and a TIFF is an image**, always: an image kept as PNG is thresholded without an error (bind
  it with `png-osf-folder-glob-i470`), and a mask kept as TIFF is returned with its stored values.
- **A grey file is thresholded whatever it shows.** The snippet does not judge whether a file looks like a mask.
  The background is black and the shapes white; an inverted mask is read inverted.
- **Binary only.** Every shape of a mask is 1: no instance ids, no classes. Shapes that touch are one region.
- **Rate limits.** A file costs files.osf.io two requests (the HEAD and the GET that `io.fetch` makes; the GET is
  redirected to the object storage), and the host allows a number of requests in a time, after which it answers
  429 for some minutes. The harness waits and asks again. A job that reads a few planes takes seconds; fetching
  all 982 files of the example one after another took about 35 minutes with the waits.
- **Where the files are read.** A file is read from the `links.upload` url of its listing entry (its storage
  url, `https://files.osf.io/v1/resources/<node>/providers/<provider>/<id>`), which is where `links.download`
  (`https://osf.io/download/<id>/`) redirects to; an entry without it is read from `links.download`. This spares
  osf.io a request per read. The job needs the hosts `osf.io` (the bound page, and a file whose entry has no
  `links.upload`), `api.osf.io`, `files.osf.io` and the storage host the latter redirects to.
- **Whole files.** Every file is fetched whole (`io.fetch`) and decoded whole, so it suits files of a few MB.
  The dataset cache keeps them, and a job without the hosts reads the listing and the files from there.
- **The source's validators are the page's.** The validators recorded for the bound url are those of the web
  app's page (its ETag changes when OSF deploys the app, not when the project's files do). What tells a changed
  folder is `count`, the listing itself, and the size and kind checks of each plane.
- **A changing listing.** The listing's JSON carries each file's download count and has no ETag, so its cache
  entry is told apart by its length alone; a count that gains a digit between the HEAD and the GET of a page
  fails that open with a length error, and a rerun reads it.
- One url, one folder tree; at most 200 listing pages. A partner is looked for in the same listing: in the bound
  folder's tree, not in another project or storage provider.
- 16-bit masks, masks with alpha, compressed and BigTIFF images and images of other dtypes were tested on files
  written for the test, not on a real dataset. Interlaced PNGs are whatever `imagecodecs.png_decode` makes of
  them and were not tested.

## Tested on

`examples/osf-b2wdg-afm-polymer-crystallites.yaml`: raw `zyx (491, 512, 512) uint8`, labels
`zyx (491, 512, 512) uint8` with the values 0 and 1, both on `https://osf.io/b2wdg/files/osfstorage`.

Every plane of both arrays was read through the harness loader and compared with a decoding that shares no code
with the snippet: each PNG inflated with zlib and unfiltered by hand, then cut at 128, and each TIFF's strip
bytes taken from its tags by hand. All 982 equal. The same run reads a region (`z 10:13, y 100:356, x 200:456`)
and finds it equal to that region of the whole planes. The run had no hosts: it read the page, the listing and
all 982 files from the dataset cache that an earlier job with the hosts had filled (0 bytes fetched), which is
how a re-stage reads them.

What the files hold:

- **Masks**: 491 PNGs of 512x512, 8 bits, no chunk but IHDR, IDAT and IEND, not interlaced. **441 are grey**
  (colour type 0) and **50 are RGB** (colour type 2): the 26 masks of `FKF_001_50C_*` and the 24 of
  `FKQ_35_50C_*`. Every RGB file holds a grey: R = G = B on all 262,144 pixels of each of the 50.
  - Of the grey masks 46 (all of `FKG_*`) hold 0 and 255 only. The other 395 are drawn with smooth edges, up to
    256 distinct values a file (median 255): 1.24% of the grey masks' pixels lie strictly between 0 and 255,
    spread evenly (345,643 in 1..63, 347,432 in 64..127, 357,071 in 128..191, 388,914 in 192..254).
  - The RGB masks hold 41 to 82 distinct values each, in 0..44 and 212..255 with none between: 2.98% of their
    pixels are neither 0 nor 255, which is what a lossy step leaves around an edge (as a JPEG does) and not an
    anti-aliased edge. Any threshold from 0.18 to 0.83 reads them the same.
  - Read: a plane's share of 1 is 0.03% to 95%, median 21%; no plane is empty or full.
  - The issue's two files, read one after the other: `Masks/FKAA_001_50C_0650A.png` (plane 2, grey; stored
    257,869 pixels of 0, 3,928 of 255 and 347 between, 157 distinct values, as the record says) reads as 4,157
    pixels of 1; `Masks/FKF_001_50C_0070A.png` (plane 49, RGB; stored 211,772 of 0, 42,128 of 255 and 8,244
    between, 77 distinct values) reads as 46,191 pixels of 1.
- **Images**: 491 TIFFs of one uncompressed grey page, 512x512, uint8, MINISBLACK, one strip. 442 carry nine
  tags (width, length, bits, compression, photometric, the strip's offset, rows and byte count, planar
  configuration) and nothing else; 49 were written by `tifffile.py` and carry an ImageDescription
  `{"shape": [512, 512]}` and XResolution = YResolution = 1 with ResolutionUnit none as well. Values 0 to 255, plane
  means 26.4 to 207.2.
- **Names**: the 491 stems are the same in both folders and hold letters, digits and `_` only, so here the order
  of the paths is the order of the stems.
- **Pairing, on the pixels of all 491 planes**: the image is brighter inside its mask than outside on 487
  planes, by 41.5 grey levels on average. The correlation of an image with its own mask is 0.44 on average
  (above 0.2 on 393 planes); with the mask 245 planes further on it is 0.03 (above 0.2 on none), and the own mask
  correlates better than the far one on 477 planes.

`harness smoke` on the example: ok, shapes raw `[491, 512, 512]`, labels `[491, 512, 512]`, no warning.
`harness describe --binding`: raw plane 245 min 0, p1 37, p50 88, p99 145, max 255 (what the match measured
through `tiff-osf-folder-canvas-krokicki-109` on the same plane); labels on planes 49, 147, 245, 343 and 441 one
id each (1), fraction nonzero 0.176, 0.311, 0.882, 0.242 and 0.335, with 7, 15, 17, 4 and 24 connected
components (the match found 251 to 255 ids on these planes through `png-osf-folder-glob-i470`, and an error on
an RGB file; plane 49 is the RGB file `FKF_001_50C_0070A.png`). `harness crop --n 4` and `harness verify` pass
on it (4 of 4; the record block of the issue carries no licence, which `verify` wants, so the test's copy of the
record was given a stand-in), and the overlays of `harness preview` show the mask outlines on the bright
crystallites of their images and along the dark seams between them.

Tests written for this snippet (not in the repository: a pull request adds one snippet directory only), run
through the harness loader with a stand-in for `io` that serves a made-up OSF listing in pages: one mask array
of a grey, an RGB, a grey-with-alpha, a 16-bit grey and a 16-bit RGBA file, an empty and a full mask, each read
as the pixels at or above the cut; thresholds 0.004 to 1 on 8 bits, with samples of 126 to 129 beside the cut,
and 0.25 on 16 bits; images of uint8, uint16 and float32, deflated and big-endian BigTIFF; stems of which one is the start of
another (`a`, `a-b`, `a_b`), where the order of the paths is not the order of the stems, with and without
`pair`; a file without a partner; the storage page, the API listing and the API listing with a page size as the
url; regions with whole numbers, slices, steps and an empty z range; and every error named above (an RGB file
whose samples differ, an alpha that is not opaque, a tRNS chunk, a palette, a 1-bit file, another size, the
other kind of file, a file that is neither, an empty and a cut file, an RGB, a two-page and an inverted TIFF,
another dtype, each wrong param, a misspelt folder, a wrong count, a pair without partners).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
