# png-region-i445

Reads one PNG file as one 2D array, **by region, without ever decoding the image whole**. It was written for
whole-slide pictures exported as single PNGs: 48844 x 49550 px RGB, 1.2-1.8 GB as stored and 7.3 GB decoded,
each a deflated member of a Zenodo zip. `png-image` and every other PNG snippet decode a file whole, which for
these is a `MemoryError` under the harness's memory cap. For PNGs that fit in memory `png-image` is the simpler
reader (it also reads 1-, 2- and 4-bit masks, which this one refuses).

- **URLs.** Exactly one file per array: `<zip url>::<member>` (stored or deflated) or a plain URL. A glob is
  accepted only when it matches one file; two files raise and the error lists them. Images of different sizes
  cannot share an array, so a binding lists each image as its own `raw` (or `labels`) entry.
- **Params.** None.
- **Axes and dtype.** Greyscale (PNG colour type 0) is `yx`. RGB, RGBA and grey+alpha are `cyx`, the samples
  in file order as the c axis, alpha included. 8-bit samples are `uint8`, 16-bit `uint16`. The values are the
  stored ones: a `tRNS` chunk (transparency) and `gAMA`/`sRGB` are not applied.
- **Refused, at open:** palette PNGs (colour type 3), 1-, 2- and 4-bit PNGs, interlaced (Adam7) PNGs, and a
  file that does not start with the PNG signature, whatever its name.
- **Open reads the header only.** `open_array` reads the first 33 bytes (signature and `IHDR`: width, height,
  bit depth, colour type, interlace). For a plain URL or a stored member that is one range read. For a deflated
  member `io.open` raises `NeedsFetch`, so the snippet opens the zip through `io.open(<zip url>)` and inflates
  just the start of the member: one 1 MiB block per file, plus the zip's directory.
- **Access.** `file`. The first `read` of an image gets its file: a deflated member through `io.fetch`, whole,
  which the dataset cache keeps for later jobs; a plain URL or a stored member through `io.open`, by range, only
  as far into the file as the rows asked for.
- **Voxel size.** `None`. A `pHYs` chunk is not read: it is a print density more often than a pixel size.
- **Rate limits.** `io` waits on a `429 Too Many Requests` itself. When it gives up and raises the 429, at open
  or at `read`, the snippet sleeps for the response's `Retry-After` seconds (60 s when it is absent or a date,
  120 s at most), makes the call again, and raises the 429 after three such waits. What `io` already holds
  (validators, a zip's directory, blocks, pieces of a fetch in the cache) is not asked for twice.

## How a region is read

A PNG has no index. Its pixels are one zlib stream (the `IDAT` chunks, concatenated) of filtered rows, each a
filter-type byte and the row's bytes, and a row is unfiltered from the unfiltered row above it. So a row cannot
be reached without inflating everything before it. The snippet does that once, and no more than that:

1. **Cells and marks.** The rows are divided into cells of whole rows, about 32 MB inflated each (226 rows for
   the example images; more rows per cell for an image so tall that its marks would pass 64 MB). The first read
   that reaches a cell inflates the stream up to it, cell by cell, and keeps a *mark* at the first row of each
   cell: the file offset of the next compressed byte, a copy of the zlib inflater in its state there
   (`decompressobj.copy()`), and the unfiltered row above. A later read of any row starts at the mark of its
   cell and inflates only that cell, and only as far as its last row. Marks live in memory, for the job: every
   job pays the pass again, as far as the lowest row it reads.
2. **Unfiltering by libpng.** The inflated rows of a cell are made into a small PNG of the same colour type:
   the row above with filter type 0, then the rows exactly as the file has them, stored (zlib level 0).
   `imagecodecs.png_decode` (libpng) unfilters it. That is exact for all five filter types, since each row
   needs only the unfiltered row above.
3. **No more rows and columns than needed.** A filtered byte depends on bytes to its left and above only, so
   the rows are cut at the last column the region needs before they are unfiltered. A row whose filter type is
   None (0) or Sub (1) does not look at the row above, so unfiltering starts at the last such row at or above
   the region's first row; cells passed only for their marks unfilter from the last such row of the cell.
   Where the encoder used neither filter, the cell is unfiltered from its mark.
4. **What is kept.** The marks of the last 4 files read (at most about 64 MB each), and the last decoded rows
   up to 128 MB, so the three channel reads of one box (the harness reads a `cyx` box channel by channel)
   decode it once. A region larger than a cell is filled cell by cell; memory holds the region asked for, one
   cell being decoded (about 5 x 32 MB at its peak) and the above.

Chunk CRCs and the stream's Adler-32 are not checked (the harness checks a zip member's CRC-32 when it fetches
it). A stream that ends before the header's rows do, a filter type above 4, or a file without `IDAT` raises.

## Tested

- **The example** (`zenodo-11218961-he-ki67-seminoma-pairs`, pair 77 of `39.zip`, both 48844 x 49550 RGB),
  under the harness's default memory cap of 10000 MB:
  - `harness smoke`: ok, both arrays `cyx` `[3, 48844, 49550]` `uint8`, 1,765,658,951 bytes fetched (the H&E
    member), peak resident memory 293 MB. It took 18 minutes, nearly all of it Zenodo's rate limit: most
    requests were answered 429 and waited out by `io`.
  - `harness crop --n 4` on the same cache: 4 crops made, no errors, 1,182,043,339 bytes fetched (the Ki67
    member; the sampler drew all four from it), peak resident memory 512 MB.
  - Against `imagecodecs.png_decode` of the whole file, run outside the cap: for the H&E image 15 boxes of
    256 x 256 x 3 (the first and last rows and columns among them), an overview of every 64th row and column
    and a 3000-row strip, for the Ki67 image 6 boxes (the crop job's four among them): all equal.
  - Time, on the fetched files: reaching the last rows of the H&E image for the first time took 25 s in all
    (217 cells), of the Ki67 image 48 s; a box in rows already passed took 0.2 s for its three channels. The
    Ki67 file's rows are filtered Paeth (37054), Up (11370) and Sub (420), so few of its rows let unfiltering
    start below a mark.
- **Synthetic files** through a fake `io` (not in the repository; CI admits only the snippet's directory): 160
  files covering grey, grey+alpha, RGB and RGBA at 8 and 16 bits, rows filtered with each of the five types
  alone, with a random type per row and with none of the two "free" types, `IDAT` chunks of 1, 13 and 8192
  bytes and a single one, chunks before and after the image data, cells of a few rows, and input pieces of 97
  bytes; about 27 random regions per file (int and slice indices, steps, negative steps, empty slices) compared
  with `imagecodecs.png_decode` of the whole file. Also: a blank image whose rows inflate from a few bytes; a
  read of early rows after a read of the last (one cell inflated, to the last row wanted; the other channels
  from the kept rows); truncated files, a bad filter type, and the refusals above; the wait on a 429
  (`Retry-After` as seconds, absent, three waits then the error, other errors raised at once).

## Known limits

- **Every job inflates each image once**, up to the lowest row it reads: 7.3 GB for one example image when a
  crop falls in its last rows. Marks are not written to disk, since a snippet writes nothing outside `io`.
- **More than 4 images read in turn** lose their marks to each other (the fifth file drops the first's). The
  sampler draws 8 crops per file before it moves on (`access: file`), which bounds this, but a job that visits
  many images pays one pass per visit. The rest of the dataset (38 more zips, 152 more images of 1.2-1.8 GB
  each) binds the same way, one entry per image; the job's byte cap and Zenodo's rate limit (133 requests a
  minute, an 8 MiB piece each) are what limit how many a job can fetch.
- A plain URL or stored member is read through `io.open` in the job's block cache, which is not kept between
  jobs. That path, 16-bit samples, grey, alpha and the 429 wait were tested on synthetic files only; the example
  exercises 8-bit RGB deflated members.
- Interlaced PNGs and PNGs of fewer than 8 bits are refused rather than read whole: a file this snippet is
  bound to is one that cannot be decoded whole.
