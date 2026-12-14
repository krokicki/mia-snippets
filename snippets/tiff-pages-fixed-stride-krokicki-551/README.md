# tiff-pages-fixed-stride-krokicki-551

Reads one uncompressed, untiled, multi-page grey TIFF at a plain URL as `zyx`, one page per z plane, **without
visiting the page directories between the first and the last**. A y range of a plane is one range read at an
offset the snippet computes.

It exists for a large stack on a slow host. A TIFF's pages are a linked list: each page directory (IFD) points at
the next, and a writer that appends page after page (libtiff, and MATLAB and MIB through it) puts each directory
behind its page's pixels. Listing the pages of `Pony_Placenta_microCT.tif` (2,360,566,502 B, 363 pages of 6.5 MB)
therefore touches one 1 MiB block per page, about 1 GB from `ftp.ebi.ac.uk` at 0.2 MB/s with dropped connections,
and `tiff-series-glob` and `tiff-zip-member-krokicki-17`, which let tifffile make that walk at open, never
finished it. Such a file is regular, and this snippet reads it by arithmetic:

```
8 B header | page 0: 6,502,032 B pixels, 906 B directory | page 1: the same | ... | page 362
first directory at 6502040, its next pointer 13004978: stride 6,502,938 B; 8 + 363 x 6,502,938 = the file size
```

## What it reads

- **URL.** Exactly one plain file URL (no glob, no zip member). More or fewer URLs raise.
- **File.** A classic TIFF or a BigTIFF, either byte order, whose pages are grey (1 sample per pixel, photometric
  0 or 1), uncompressed (compression 1, fill order 1, no predictor), in strips that follow each other, of 8, 16,
  32 or 64 bit integers or 16, 32 or 64 bit floats. A page that is anything else is refused at open with what it
  is: `compression 5 (lzw)`, `3 sample(s) per pixel, photometric 2`, `the pages are tiled`, `1 bits per sample`.
  The tags are parsed by the snippet itself; tifffile is not used, so nothing walks the file.
- **Regular layout, checked at open.** With the first directory at `F`, its pixels at `D` and its pointer to the
  second directory at `N`:
  - the stride is `N - F`, and one stride must hold one page's pixels and its directory without overlap, in
    either order (pixels first, as libtiff appends them, or the directory first);
  - the page count is `(file size - min(F, D)) / stride`, which must divide exactly and be at least 2;
  - the directory of the last page must lie at `F + (count - 1) x stride`: the same tags with the same values as
    the first, its strips `count - 1` strides behind the first page's, and its next pointer 0.

  Then page `k`'s pixels start at `D + k x stride`. A file that fails any of these raises at open, with the
  offsets it found: tifffile's own stacks (the first page carries a description the others lack, or ImageJ's
  layout of one pixel block and the directories behind it), a file with a different description per page, a file
  cut short or with anything appended. `tiff-series-glob` reads those by visiting every directory.
- **`params.count`** (optional): the number of pages the file must have. The snippet derives the count from the
  file size and the stride; open fails on another number and the error gives the file's:
  `... has 363 pages of 3132 x 2076 uint8 (2360566502 bytes = 8 + 363 x 6502938, last directory found at
  2360565596); params.count says 360`. **How to choose it:** from the record's shape or the writer's note in the
  file; no other tool is needed, since a wrong or missing value is answered by that error or by the shape of the
  opened array. Set it whenever a label array pairs with the stack, and say where the number comes from in the
  binding's `reasons`.
- **Axes** `zyx`, z = page index. A file with one page raises (`one page directory only`): an ImageJ stack over
  4 GB has one directory for all its planes and must not be mistaken for a single plane.
- **Values** are the stored samples, unchanged. **dtype:** the file's, in native byte order.
- **Voxel size:** `None`. The example's file gives `XResolution = YResolution = 4294967295/29122245` per inch
  (172.2 µm a pixel, which agrees with the record's 172 µm), but resolution tags per inch describe print size by
  TIFF convention, and the z step is only in MIB's `BoundingBox` note, which names no unit. Take it from the record.
- **Access.** `chunk`. `open_array` makes one HEAD and three small reads through `io.open` (header, first
  directory, last directory): at most 3 MiB, since `io` reads in 1 MiB blocks. `read` asks, per plane, for the
  bytes from the first to the last row of the region in one read (full rows; the columns are cut after), so a
  256 x 256 crop of the example costs 1 or 2 blocks. A z range is one such read per plane. A server that does
  not answer Range (`NeedsFetch`) gets the file staged whole with `io.fetch`, and `access` is then `file`.
- **Retries.** The harness asks each request up to 4 times (1, 4 and 16 s apart). On top of that every step of
  this snippet that makes requests (the open, each plane's row read) is tried up to 6 times, 5, 10, 20, 40 and
  80 s apart, when it fails with one of the client's transport errors (a timeout, a connection dropped or cut
  inside a body, a proxy error such as `ProxyError: 502 Bad Gateway`), an HTTP 5xx or 429 status, or the
  harness's error for a body shorter than promised. The errors are told by class name, as a snippet may not
  import the client. `BudgetExceeded`, `HostNotAllowed`, a 404 and every error of the snippet itself are raised
  at once. Blocks already in the job's cache are not asked for again.

## Known limits

- **The pages between the first and the last are not checked one by one.** What stands for them is the exact
  division of the file size by the stride and the last directory lying where the stride puts it, with the first
  page's tags. A file in which two pages in the middle differ in length by amounts that cancel would pass and
  read shifted pixels in between; a writer that appends equal pages with equal tags does not produce one.
- Only the tags the layout depends on are compared between the first and the last directory (size, bits, sample
  format, compression, photometric, samples, fill order, predictor, rows per strip, strip byte counts) and the
  set of tags present. Descriptions and resolutions are not read.
- No colour, palette, bilevel, compressed or tiled pages, no pages of differing shape, no single-page file, no
  zip member or glob. `tiff-series-glob` (compressed or irregular stacks), `tiff-tiled-http` (tiled pages) and
  `tiff-zip-member` (stacks in a zip, hyperstacks) read those.
- A read of whole rows: a region that is narrow in x still fetches the full width of its rows.
- Planes of a z range are read one after the other.

## Tested on

`s-biad1130-pony-placenta-microct-labels` (BioImage Archive S-BIAD1130): the raw `Pony_Placenta_microCT.tif`
through this snippet, `zyx` 363 x 3132 x 2076 `uint8`, paired with `Pony_Placenta_Labels.tif` (LZW, 47 MB) through
`tiff-series-glob`.
