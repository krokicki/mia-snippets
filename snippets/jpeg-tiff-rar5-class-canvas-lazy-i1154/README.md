# jpeg-tiff-rar5-class-canvas-lazy-i1154

The pictures of one RAR 5 archive at a plain URL that globs over the member names choose, JPEG files and TIFF
files mixed and of differing height and width, one file per z plane on a canvas (`zcyx`, R, G, B as c), and the
class that each file's folder stands for as a label on the same planes (`zyx`). It is for archives of very many
pictures: `open_array` reads the archive's headers and nothing of any picture, so it takes seconds whatever the
globs match.

Written for `seanoe-86411-indian-ocean-planktonic-foraminifera` (issue #1154): `91729.rar`, 14.59 GB, 185,222
files in 36 taxon folders, 163,278 `.jpg`, 21,943 `.tiff` and one `.lnk`, JPEG and TIFF mixed inside the
folders, with the folder's name as the only label. `png-jpeg-bmp-rar5-class-canvas-i1096` reads such folders
but refuses the TIFF members and reads the header of every matched member at open; one read of the archive
costs a 1 MiB block of it (`io` reads by blocks), so that open took 10 min 44 s for one folder of 3797 files and
would take hours, and the whole archive, for all of them. Here the full glob opens in 6.9 s with 27 MB fetched
(measured), and a plane costs its own member when it is read.

## What it reads

- **url**: one, the archive's plain url. No `::` (`<url>::<member>` is a zip member's address).
- **the archive**: RAR 5, read by the snippet's own reader, since no dependency on the allowlist reads RAR (the
  reader of `png-jpeg-bmp-rar5-class-canvas-i1096`, unchanged): the headers from the copies RAR keeps at the
  archive's end (the quick open record) or by walking it header to header, stored members as they are,
  compressed members unpacked (LZ77 with Huffman codes, the delta, x86 and ARM filters; compression version
  0). Every member read whole is checked against the CRC-32 of its header. Refused, with the reason: RAR 1.5 to
  4 archives, encrypted headers or members, multi-volume archives, solid members, RAR 7 dictionaries
  (compression version 1). An archive of at most 256 MiB is fetched whole, once (`io.fetch`); a larger one is
  read by range (`io.open`): its headers at open, a member's bytes when its plane is read; a host that serves
  no ranges has it fetched whole.
- **the files**: the members `members` matches, sorted by name with runs of digits as numbers (`cell_2` before
  `cell_10`); file k is plane k. macOS sidecars (`__MACOSX/`, `._x`) are never matched by a glob. At open a file
  is known by its name only, so every match must end in `.jpg`, `.jpeg`, `.jpe`, `.jfif`, `.tif` or `.tiff` (any
  case); a match of another ending (the `.lnk` here) raises at open and names it, and `members` is then given
  as the globs of the pictures. When its plane is read, a file is what its first bytes say:
  - a JPEG of 8 bits, grey or colour (3 components), as the decoder gives it (libjpeg-turbo; EXIF orientation
    is not applied);
  - a TIFF (classic or BigTIFF), of which one page is read, `page` (0 when left out): 8-bit samples, grey
    (MINISBLACK), RGB or YCbCr, in any compression `tifffile` decodes; extra samples (alpha) are left out.

  Anything else raises at that read and says what the file is (a 12-bit JPEG, a 16-bit or palette TIFF page,
  a file that is neither).
- **the raw** (no `classes`): `zcyx`, `(files, 3, canvas height, canvas width)`, `uint8`, c = R, G, B. A grey
  picture gives its one sample as R, G and B.
- **the label** (`classes`): `zyx`, `(files, canvas height, canvas width)`, `uint8`. Plane k is the class id of
  the folder file k lies in over the file's own height x width, 0 beyond. Only the file's header is read for it
  (the JPEG frame header, the first IFD of a TIFF; the whole file for a later page or a BigTIFF), and a raw read
  checks that the decoded picture has the size its header states, so a label lies where its picture does.
- **the canvas**: every plane is `canvas` [height, width]. A picture lies at the top left of its plane,
  unchanged, with 0 beyond it. A picture higher or wider than the canvas is not left out (which pictures are
  larger is not known at open): its plane holds the part of it that lies on the canvas, from the top left, and
  its label covers the same part.
- `access` is `plane`: a picture is one compressed stream inside one RAR member, so any region of a plane costs
  its member whole. The plane built last is kept. `voxel_size_nm` is None: the JPEGs' JFIF density is a print
  density and the TIFFs state a resolution of 0.

## The TIFF files of the SEANOE archive

Each `.tiff` looked at (25 files of 13 folders, 99 KB to 8.8 MB) has 15 pages of one size, all JPEG-compressed
YCbCr, with the IFD of the first page at byte 8. What the pages show was looked at in one file
(`Turborotalita quinqueloba/G_11493_MD98-2165_0-1_(MD98-2165)_rz23HCOPDoEmJ84FLfFam1w.tiff`); the mean values of
the pages follow the same pattern in the 7 files where they were compared:

| page | what it shows |
|---|---|
| 0 | the fused full-focus colour picture: what the `.jpg` files are |
| 1 | the same in grey |
| 2 | a depth map (which focal plane is sharpest) |
| 3 | the background without the specimen |
| 4 | the specimen's mask, white on black (JPEG-compressed, so its edge has values between) |
| 5 to 14 | the 10 focal planes |

So `page` is left out for this dataset. The mask of page 4 exists for the TIFF files only; this snippet does not
make a label of it.

## Choosing the params

No param needs `harness describe`: each error lists what the archive offers.

- `members`: leave it out (or match nothing) and the error lists the folders as ready globs with their file
  counts and the name endings with their counts. Give the globs of the picture endings, e.g.
  `['*.jpg', '*.tiff']`, or of one folder, `'Globigerinita uvula/*'`. `*` also crosses `/`.
- `canvas`: leave it out (or give `'sizes'`) and the error states the sizes of up to 32 of the matched pictures,
  evenly spaced in name order: the range, the sizes that hold half and 90%, how many lie whole on canvases of
  128, 256, 512, ... and the largest. That error costs about 1 MiB and 0.7 s per picture measured. Take a canvas
  that holds nearly all whole; one that holds the very largest puts the typical picture in a corner of a plane
  of zeros. For a closer look, ask again with `members` on one folder.
- `classes`: give any mapping that misses a folder (`{x: 1}`) and the error lists the folders of the matched
  files with their counts. Ids are 1 to 255.
- `page`: a number the TIFF does not have raises, when a plane is read, with the file's pages.

## Limits

- The size of a picture is not known before its plane is read, so `shape` does not say how many pictures lie
  whole on the canvas, and a file that is not a picture despite its name fails only when its plane is read.
- A picture larger than the canvas is cut at the canvas's bottom and right edges.
- Open lists every header of the archive: 6.9 s and 27 MB for 185,222 members here, for the raw and again
  (from the block cache) for the label.
- A random plane costs one or more 1 MiB blocks of the archive (about 0.7 s from www.seanoe.org); the
  unpacking is pure Python, about 0.03 s for a 250 KB member; the largest (8.8 MB) took 2.5 s with its fetch.
- The label is the class over the whole picture, not the outline of the specimen.
- Solid, encrypted and multi-volume archives, RAR 4 and RAR 7 compression are refused.

## Tested on

`examples/seanoe-86411-indian-ocean-planktonic-foraminifera.yaml`: one raw of all 185,221 pictures on
[1024, 1024] with its class label. `harness smoke` ok in 12 s with 26,980,763 bytes; `harness crop --n 6` made 6
crops in 15 s with 31 MB. Read by hand: a `.jpg` and then the `.tiff`
`Globigerinita uvula/G_05374_BARP9441_0-1_(BARP9441)_XtA46Wz0z29ESDOS8ANHmV4w.tiff` (279 x 279) of one array with
their labels, 16 `.tiff` and 15 `.jpg` evenly spaced through the archive, the largest `.tiff` (2048 x 2286,
8.8 MB), the largest and the smallest `.jpg`, stored and compressed members; `Globigerinoides_ruber/*` (57,582
files) is refused for its `.lnk` in 2 s and opens as `['Globigerinoides_ruber/*.jpg',
'Globigerinoides_ruber/*.tiff']`.
