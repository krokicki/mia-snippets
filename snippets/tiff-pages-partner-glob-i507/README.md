# tiff-pages-partner-glob-i507

Reads a set of small multi-page TIFFs, one 2D field per file, as one array stacked along `z`, and the **partner
file** of each (`<stem>_thr.tif` beside `<stem>.tif`) as a label array with the same planes.

```
R7852_20180328/Tb427.01.2670_4_C_1.tif        ImageJ CYX 3x2160x2560 uint16   phase, mNeonGreen, Hoechst
R7852_20180328/Tb427.01.2670_4_C_1_thr.tif    ImageJ ZYX 2x2160x2560 uint8    page 0 cells, page 1 DNA
R7852_20180328/Tb427.01.2670_4_C_10.tif
R7852_20180328/Tb427.01.2670_4_C_10_thr.tif
```

It was written for a deposit with three things no catalog snippet read together:

- the mask files' ImageJ header calls their two pages slices (tifffile axes `ZYX`), though they are two masks of
  one 2D field. `tiff-channels-glob` and `tiff-pages-glob-txt-points` refuse a `Z` axis;
- sorted by their own names, the masks are in another order than the images (`X_C_1.tif` < `X_C_10.tif`, but
  `X_C_10_thr.tif` < `X_C_1_thr.tif`), so a glob over the masks pairs plane k with another field;
- a few images have another dtype than the rest (25 float32 among 1,811 uint16) and no glob tells them apart.

## urls

Each url is a plain file, a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>` or a glob
over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax). A glob is expanded with `io.expand` and
sorted by name; several urls are concatenated in binding order; a file named twice raises.

**A label array is given the urls of its raw**, not those of the mask files, and `suffix`. The snippet works out
the raw's file list as it does for the raw (same urls, same `exclude`) and replaces each file by its partner.
Plane k of the label is then the partner of plane k of the raw whatever the partners' names sort like.

## Params

| param | what it does | how it is chosen |
|---|---|---|
| `page` | Reads one page (index from 0) of every file as a plane; the array has no `c`. | From what the pages are, which the deposit's documentation says. It is needed when the file names its pages z or time (`ZYX`, `TYX`): open without it and the error says so and lists the pages (`pages 0..1 (the file's 'Z' axis)`). A page the file does not have raises with the same list. |
| `suffix` | Reads each file's partner: the name with this text before its extension (`_thr`: `a/x_1.tif` -> `a/x_1_thr.tif`). | From the file names in the listing (`harness list <dir url>/`). For a glob url every partner must be in the same listing; if some are not, open raises with their names. |
| `exclude` | File names, or `fnmatch` patterns over the file name alone, left out of the array. A name is what follows the last `/` of the url, before `suffix` is applied (the image's name, also in a label array). | For the files that differ from the first in dtype, page count or yx shape. A read of such a file raises a `ValueError` that names it. To find them all at once, compare file sizes: these files are uncompressed, so a file of another dtype or shape has another size (here 66.4 MB instead of 33.2 MB; the directory's index page and the deposit's file list state sizes). An entry that matches no file raises, with a few of the names there are. |

None is required. Without `page` the pages of a file are its channels: file axes `CYX` (or `QYX`/`IYX`, pages the
file does not name), or `YX` for one page.

`exclude` is given identically to an array and to every array paired with it; the excluded files are bound as
their own array (plain urls, or a glob if one fits), with their own labels.

## The array

- **Axes.** `zcyx`: `z` is the file (position in the file list), `c` the file's page order. One file drops `z`;
  one page per file, or `page`, drops `c`. `z` is a stack of independent 2D fields, not depth.
- **dtype and values.** The file's, unchanged (also the byte order: ImageJ writes big-endian, the array is
  native). A mask's 0/255 stays 0/255.
- **Voxel size.** For an ImageJ TIFF whose header names a unit of length (`unit=` nm, um, µm also written
  `µm`, micron, mm, cm, m, inch): y and x from `YResolution`/`XResolution`, which ImageJ writes as pixels per
  that unit. Otherwise `None` (no ImageJ header, or its unit is `pixel` or absent: the tags then describe print
  size). No z size.
- **One array is files of one kind.** `open_array` lists the files and reads the first file's header only. Each
  other file is checked against the first when `read` opens it: page axis, page count, yx shape, dtype and pixel
  size must agree, or `read` raises a `ValueError` naming the file (see `exclude`).
- **Access.** `chunk` when the first file's pages are uncompressed strips of whole-byte samples: `read` asks
  `io` for the rows the region covers and nothing else of the page. `plane` when a page must be decoded whole
  (compressed or tiled pages). `file` when the first file had to be staged with `io.fetch` (a deflated zip
  member). The last file opened stays open, so the channels of one field are read from one parsed header.
- **ImageJ stacks are read from their first IFD**, as ImageJ reads its own files. ImageJ writes the planes of a
  stack one after another behind the first IFD, whose description states their number (`images=3 channels=3`),
  and puts the IFDs of planes 1.. after the last plane, at the end of the file; reading, it ignores them and
  takes plane i at the first data offset + i x plane size. tifffile reads such a file the same way, but first
  looks at the second IFD, which over HTTP is one more request and the file's last block (0.6 MB of these
  files) for every file opened. The snippet makes tifffile's check from the first IFD alone, which holds the
  second one's position: the description names more than one plane along exactly one of channels, slices or
  frames, the first page is one uncompressed strip, and all planes lie before the next IFD and inside the file.
  A file that fails any of these (one plane, a hyperstack, compressed pages, an IFD among the planes, no ImageJ
  description) is read by its tifffile series, every page by its own IFD.

## Known limits

- A file must have exactly one tifffile series, of single-sample `YX` pages with at most one axis before them.
  A file with several series (pyramid levels, a thumbnail), RGB samples or two leading axes (`ZCYX`) raises; so
  does a series not stored as one page per plane.
- The pages of a `ZYX` or `TYX` file are never stacked as depth or time: this snippet reads one page of each, or
  refuses. Use a stack reader (`tiff-zip-member-i396`) for real stacks.
- The partner is found by name only, and for plain (non-glob) urls its existence is not checked before `read`.
- Only the first file's header is read at open, so a file of another kind is found when it is read, not before.
  Reading every header would cost 1 MiB per file through `io`.
- Over HTTP each file opened costs one HEAD and its first 1 MiB block (the header), and a crop the blocks its
  rows lie in: for 256 rows of a 2560-wide uint16 page 2 or 3 blocks per channel, 1 or 2 per mask. A 256x256
  crop of the example with all three channels and both masks is 9 to 15 MiB in 8 or 9 requests; the image and
  mask file of one field are 44 MB.
- In an ImageJ stack the IFDs of pages 1.. are not read (see above), so a file whose later IFDs said something
  else than the first (another size or dtype for one page) would be read as the first IFD describes it, as
  ImageJ does.
- A tiled page is decoded whole, not tile by tile.

## Example

`examples/s-biad1932-t-brucei-bloodstream-protein-localisation.yaml`: BioImage Archive S-BIAD1932, bloodstream
form *Trypanosoma brucei* with mNeonGreen-tagged proteins, 1,836 fields in four plate folders, each a 3-channel
ImageJ TIFF (phase contrast, mNeonGreen, Hoechst) with a two-page mask file (cells; kinetoplasts and nuclei).

The binding covers all 1,836 fields in 5 raw arrays (one per folder, and one for the 25 float32 images of
`R1566_20180201`, listed as plain urls and excluded by name from that folder's glob) and 10 label arrays (two
per raw, `page: 0` and `page: 1` of the partners).

Tested on it: `harness smoke` (ok, 14.3 MB, 30 requests); `harness crop --n 8` with `preview`, on whose
overlays the cell mask follows the cell bodies in phase contrast and the DNA mask the bright spots of the
Hoechst channel; and, read through the snippet over HTTP and compared with the same files fetched whole and
decoded by tifffile, two 256x256 regions of all three channels and both masks of an ordinary field
(`R1566_20180201/Tb427.01.2670_4_C_1`), of a float32 field with its partner (`Tb427.02.3340_4_C_1`) and of
`R7852_20180328/Tb427.01.2670_4_C_1` and `_C_10` (planes 0 and 1 of that array, each mask plane equal to the
`_thr` file of its own stem, and the two differ). Read from local copies with every read logged, the image and
mask file of one field equal their tifffile decode on whole planes, windows, steps and single rows, and no read
goes past the last plane. The paths other files take were run on files written for the test: ImageJ stacks of
both byte orders and three dtypes, an ImageJ description on pages that are not one run (read by its series),
a hyperstack (refused), plain, multi-strip, deflated and tiled pages, and a file of another dtype or cut short
among the files of an array (refused by name).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
