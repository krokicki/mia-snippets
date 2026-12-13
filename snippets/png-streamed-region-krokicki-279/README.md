# png-streamed-region-krokicki-279

Reads one PNG file as one 2D array, by region, without ever holding the decoded image. It was written for
whole-slide images saved as single PNGs (pairs of H&E and Ki67 sections, 48844 x 49550 RGB, 1.2 to 1.8 GB a
file and 6.76 GiB decoded), which `png-image` and every other PNG snippet decode whole and the harness memory
limit refuses.

- **URLs.** Exactly one file per array: `<zip url>::<member>` (stored or deflated) or a plain URL. A glob is
  accepted only when it matches one file; more files raise, listing them. Images of different sizes cannot share
  an array, so a binding lists each image as its own `raw` (or `labels`) entry.
- **Axes.** Greyscale is `yx`. A file with samples (RGB, RGBA, grey + alpha) is `cyx`, the samples in file order
  as the c axis, alpha included. 8-bit files are `uint8`, 16-bit files `uint16`. Values are the stored samples:
  no gamma, no transparency key (`tRNS`) and no background is applied.
- **Params.** None. The header decides everything, and a file the snippet does not read raises at open saying
  why.
- **Refused, at open.** Interlaced (Adam7) PNGs: their rows are stored in seven passes, so no region can be had
  without the whole image. Palette PNGs and 1-, 2- and 4-bit greyscale. A file that does not start with the PNG
  signature, whatever its name.
- **Open reads the header only.** `open_array` reads the first 33 bytes (signature and `IHDR`: width, height,
  bit depth, colour type, interlace). For a plain URL or a stored member that is one range read. For a deflated
  member `io.open` raises `NeedsFetch`, so the snippet opens the zip through `io.open(<zip url>)` and inflates
  just the start of the member: one 1 MiB block per file, plus the zip's directory. Only a server without Range
  makes it stage the file at open.
- **Voxel size.** `None`. A `pHYs` chunk is not read: it is a print density more often than a pixel size.

## How a region is read

A PNG's pixels are one zlib stream, cut into `IDAT` chunks, of scanlines: a filter byte and the row's samples,
filtered against the pixel to the left and the row above. Neither the stream nor the filtering can be entered in
the middle, so the format makes a reader inflate from the first row to the region's last row, and unfilter the
rows above the region for the sake of the one row above it. It does not make a reader keep them.

`read` therefore

1. opens the file (`io.open` for a plain URL or a stored member, which then costs only the range blocks down to
   the region's last row; `io.fetch` for a deflated member, staged whole once and kept by the dataset cache);
2. inflates the `IDAT` data with `zlib.decompressobj`, 32 KiB of file at a time, a **band** of rows at a time
   (8 MiB of scanlines, or 1/256 of the image's rows when that is more: 191 rows of the example's files), checking
   each chunk's CRC before its last bytes are used;
3. unfilters each band with the unfiltered row above it and keeps the rows and columns of the region. Above the
   region only the band's last row is kept; in the region's bands the scanlines are cut at the region's last
   column first, since a filter never reads to the right;
4. leaves a **mark** at the start of each band it passes for the first time: the inflater's state (a copy of the
   `decompressobj`, with its 32 KiB window), the file position and the row above. A later read starts at the mark
   at or above its first row, so only the first read that reaches a row pays for the rows above it.

The unfiltering is libpng's, not Python arithmetic (the Paeth and Average filters run pixel by pixel): the
band's scanlines are wrapped as they are into a small PNG of the same colour type, as stored deflate blocks
(`zlib.compress` at level 0, a copy and a checksum), with the row above as its first scanline (filter None),
and `imagecodecs.png_decode` decodes it. A band whose wanted rows follow a row with filter None or Sub starts at
that row, without the row above.

The last block read is kept (64 MiB at most), so the three reads the harness makes of one crop, a channel each,
are one decode. `read` returns a copy.

**Access** is `file`: a deflated member is staged whole, and reads of one file share its marks, so the sampler's
draws are best spent file by file.

**Memory.** A read holds a few copies of one band (about 30 MB each for the example's files) and its result. A
file's marks hold a row and about 64 KiB each, 256 marks at most: about 55 MB for a 48844 x 49550 RGB file read
to its end. Over all arrays of a job the marks are kept under 1 GiB: past that the least recently read file
loses its marks, and its next read starts from the top again. Marks live in the process, not in the cache.

## What it costs on the example

Pair 77 of the example (`39.zip`), each file 48844 x 49550 RGB, on one core:

- open: 1 MiB fetched for both files (the zip's directory and the members' first block were one request);
- staging: 1,786,256,538 bytes for the H&E member and 1,192,724,203 for the Ki67 member, once, 25 minutes
  from zenodo.org for the two;
- a pass over a file's 7.26 GB of scanlines, which the first read that reaches its last row pays: 22 s for the
  H&E file (11.5 s to its middle) and 47 s for the Ki67 file, leaving 255 marks each;
- every read after that: 0.04 to 0.3 s for a 256 x 256 box, three channels;
- peak memory of the process: under 300 MB through 30 such reads of a file (its whole decode takes 6.76 GiB);
- `harness crop --n 4` on the staged files: 81 s and 275 MB peak, 4 crops made and 8 boxes of slide
  background rejected by the content filter.

For each file, 30 boxes of 256 x 256 (the corners, the middle and 25 drawn at random) and a strip read with
steps were compared with `imagecodecs.png_decode` of the whole file, run outside the harness's memory limit:
all equal.

## Known limits

- The first read that reaches a row inflates the file from the last mark above it, from the top when there is
  none: a crop job's first crop of each file costs up to a pass over the file. A job that reads many large files
  in turn pays that once per file while their marks fit the budget, and again for a file that lost them.
- A deflated zip member is staged whole before its first read, whatever the region: the zip's own deflate stream
  cannot be entered in the middle either. The example's files are 1.2 to 1.8 GB each, and zenodo.org limits
  requests, so the example binds one pair.
- The trailing checks of a file are made only on what a read passes: chunk CRCs up to the region's last row; the
  zlib stream's Adler-32 and whatever follows the last row are not looked at. (A zip member's own CRC is checked
  by the harness when it is staged.)
- A region read with a step (`slice(0, 40000, 100)`) decodes every row and column between its first and its last
  and holds that block; the harness asks for contiguous boxes.
- 16-bit, greyscale, alpha, stored-member and plain-URL files were tested on synthetic files only; the example
  exercises 8-bit RGB deflated zip members.
- Interlaced PNGs are refused, not decoded whole: `png-image` decodes one when it fits the memory limit.
