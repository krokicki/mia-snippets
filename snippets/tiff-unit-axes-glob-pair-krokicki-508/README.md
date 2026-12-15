# tiff-unit-axes-glob-pair-krokicki-508

Grey TIFF files of one page each, chosen by glob from an HTTP directory index or a zip, one file per z plane
(`zyx`), where the file's own metadata gives its one page further axes of length 1.

Written for `s-biad4044-pyrin-puncta-hek293-widefield` (issue #508): 233 widefield images and 234 Cellpose masks
in one BioStudies folder. Each file was saved by tifffile from an array of shape `(1, 2044, 2048)`, so its
ImageDescription says `{"shape": [1, 2044, 2048], "axes": "ZYX"}` and tifffile reads it back as a 'shaped' series
with axes `ZYX`, although the file holds one uncompressed uint16 page of 2044 x 2048 pixels. The glob readers
before this one look at the series axes and refuse such a file as a stack; the single-file readers take it but
take no glob.

## What it reads

- **urls**: any number, each a glob over an HTTP directory index (`<dir url>/::<glob>`), a glob over a zip's
  members (`<zip url>::<glob>`), a zip member or a plain file url. `io.expand` resolves a glob (`fnmatch`
  syntax; a directory glob lists one folder). Without `pair`, each url's files are ordered by name and the urls
  are taken in binding order; a file named twice raises.
- **a file**: a TIFF with one page (IFD) that has one sample per pixel (`YX`), and one series that is this page
  with axes of length 1 added, whatever they are called (`ZYX (1, H, W)`, `TZYX (1, 1, H, W)`, or plain `YX`). The
  page is read and the axes of length 1 are dropped. Any dtype tifffile gives a page; a 1-bit page is its stored
  0/1 as uint8. Refused, with the pages and the series stated in the error:
  - a file of several pages (a stack), or of several series;
  - a page with colour samples (`YXS`);
  - a series that holds more values than the page (an ImageJ stack behind one IFD);
  - a file that does not start as a TIFF (the error gives its first bytes: write the glob so that it leaves it out).
- **the array**: `zyx`, `(files, height, width)`, plane z being file z; `yx` when the urls stand for one file.
  All files of an array have the first file's height, width and dtype; one that differs raises when its plane is
  read, naming both. z is the order of the files, not a depth: the files are independent images.
- **voxel size**: `None`. The files of this dataset carry `XResolution 1/1` with no unit, a placeholder, and the
  resolution tags of a plain TIFF are a print size otherwise. Take it from the record.

## How it reads

`open_array` reads the listings (one request per directory or zip, kept by the harness) and the first file's
header. `read` opens the file of each plane it is asked for.

- **A file of at most 8 MiB is read whole**, header and pixels in one request (8 MiB is what the harness asks a
  server for in one request), and the last such plane is kept, so further regions of it cost nothing. `access`
  is `plane`. By range, a region of such a file is two requests after the harness's HEAD, the header's 1 MiB
  block and then the blocks of its rows, 2 to 3 MiB for a 256 x 256 box of a 2044 x 2048 uint16 file; the whole
  file is one request for 8 MiB, and the harness draws four crops on a plane of a `plane` array where it draws
  one on a plane of a `chunk` array. A 16-crop job on the example fetched 86 and 94 MB in 34 and 32 requests
  this way, and 133 MB in 153 requests by range (the snippet's first version), on a host that dropped one
  request in six (see the limits).
- A longer file whose page is stored uncompressed in one run of strips in row order is read **by range**: the
  bytes of the region's rows, first to last, and no others (the harness fetches them in 1 MiB blocks). `access`
  is `chunk`.
- Any other page of a longer file (compressed, tiled, with a predictor, 1-bit) is decoded whole by tifffile and
  the last one is kept; a deflated zip member or a file of a server without Range is fetched whole first.
  `access` is `plane`.

`access` is the first file's; the choice is made per file, so a compressed or a longer file among the others
still reads correctly.

## Params, and how each is chosen

Neither needs `harness describe`: `harness list <dir url>/` gives the names, and the snippet's errors say what a
url, `pair` or `count` did not fit.

- `pair` (optional): `[this, other]`, the name ending of this array's files and that of their partners:
  `['.tif', '_mask.tif']` on the images, `['_mask.tif', '.tif']` on the masks. A file `<stem><this>` is kept only
  when `<stem><other>` is in the same directory or zip, and the planes are ordered by `<stem>` (the file's url
  without the ending). Give it on both arrays of a raw and its labels when one kind has a file the other lacks,
  or when the names' order differs between the two (`a_1.tif` sorts before `a_11.tif`, `a_1_mask.tif` after
  `a_11_mask.tif`): both arrays then hold the same stems in the same order. How to tell: bound without `pair`,
  smoke reports the two arrays' plane counts (`label 0 zyx [234, ...] does not match raw 0 zyx [233, ...]`), and
  with `pair` and a `count` that does not fit, the error names the files without a partner. The urls must be glob
  or member urls (with `::`), since the partner is looked for in the listing; every file they stand for must end
  with `this`, and the error says which does not.
- `count` (optional): the number of planes the array must have. Open fails on another number, stating how many
  files the urls stand for, how many `pair` keeps and which have no partner. smoke's `shapes` gives the number.
  Set it when labels pair with the array, so a changed listing fails at open instead of shifting z.

A glob that matches nothing raises with the number of files in the directory or zip and its first names.

## Known limits

- Partners are told by name ending within one directory or zip, not across two (`images/` and `masks/`, or two
  zips): there `pair` cannot be used, and the arrays pair by position.
- One height, width and dtype per array; files of differing size need a canvas reader.
- No colour, no stacks, no channel axis: one grey page per file.
- A page that is not stored raw is decoded whole, so a very large compressed page costs its whole size in memory.
- With `pair`, the planes are ordered by stem over all urls, not by binding order.
- A region of a file of at most 8 MiB costs the whole file (see above); a job that wants one small box of each
  of many such files pays 8 MiB where a range read would pay 2 to 3.
- Requests that fail in transit are retried by the harness alone, three times; the snippet only keeps their
  number down. The route to `ftp.ebi.ac.uk` dropped 46 of the 269 requests of the test runs (the connection
  ended before an answer), three times in a row for three of them, and a fourth in a row ends the job with the
  crops made so far. The first version read every region by range, about ten requests a crop, and its crop job
  on the worker made 2 of the 8 crops it needed. Its report was not seen here: the bytes it fetched are those
  of whole blocks of a few files, and no file's header differs from the first's, which leaves a request that
  failed for good. One request a file leaves about two requests a crop.

## Tested on

`examples/s-biad4044-pyrin-puncta-hek293-widefield.yaml`: raw and labels `zyx (233, 2044, 2048) uint16`, `access`
`plane` (each file is 8,372,496 bytes). `harness smoke`: ok, 16,859,749 bytes fetched (the listing and the first
image and mask). The 233 image names and the 233 mask names were compared stem by stem
(`HEK293_Rep4_WT_Lo_UT13_mask.tif`, which has no image, is left out), and the first 272 bytes of all 467 files,
the header up to the pixels, are the same. Planes 0, 117 and 232 of both arrays were compared with tifffile's
own reading of the whole file, as a 256 x 256 box, a whole plane and a strided column: all equal. `harness crop
--n 16` was run twice with different seeds: 16 crops each, half of them placed on an annotation, 85,936,869 and
94,309,365 bytes; `harness verify` passed 16 of 16 with a licence in the record (the issue's record block has
none), and the overlays show the mask outlines on the cells. On synthetic files, short and long, raw, deflated,
tiled, big-endian and with zero to two axes of length 1, every region equalled numpy's indexing of the array
written.
