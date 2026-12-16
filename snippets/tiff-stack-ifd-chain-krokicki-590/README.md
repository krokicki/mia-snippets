# tiff-stack-ifd-chain-krokicki-590

Reads **one multi-page grey TIFF at a plain HTTP(S) URL** as one `zyx` array, one page per z plane (`yx` for a
single page), compressed or not and of any length. It follows the file's chain of page directories (IFDs) **only
as far as a read needs**, and reads only the strips that hold the rows it is asked for.

## Why it exists

A TIFF's pages are a linked list: each IFD names the next, and nothing says where page k's is. The existing
readers of a stack over HTTP either walk the whole chain at open or do not walk at all:

- `tiff-series-glob` and the `tiff-zip-member` family let tifffile visit every IFD at open. For a deflated stack
  that is the whole file, for every array of a binding, before a pixel is asked for.
- `tiff-stack-ifd-stride-krokicki-568` and `tiff-pages-fixed-stride-krokicki-551` compute where an IFD lies from a
  constant stride, which only uncompressed pages have. -568 reads a compressed stack whole, up to 64 MiB, and
  refuses a larger one.

The dataset this was written for (BioStudies S-BIAD4303, synchrotron micro-CT of human placenta) has both kinds
of file, written by tifffile, and neither group reads its masks at a bearable cost:

```
CROP/DAPHNE-72_167918-CROP.tif          4,169,386,894 B, float32, uncompressed, 600 pages of 860 x 2020
  8 B header | IFD of page 0 at byte 8 | the pixels of all 600 pages as one block from byte 272
  (600 x 6,948,800 B) | the IFDs of pages 1..599 from byte 4,169,280,272, 178 B each
VILLI_SEGMENTATION/DAPHNE-72_167918-CROP_VILLI.tif    72,553,479 B, int64, deflate, 600 pages of 860 x 2020
  8 B header | IFD of page 0 (2 kB with its strip tables) | its 215 strips of 4 rows | IFD of page 1 at byte
  119,940 | its strips | IFD of page 2 at byte 240,014 | ...
```

The 79 crops are 3.9 to 35 GB (BigTIFF above 4 GB, the same layout), the 79 villi masks 36 to 322 MB, the 20
vasculature masks 29 to 151 MB. Here the chain is cheap to follow lazily: the IFDs of a crop are all in its last
megabyte, and those of a mask are passed on the way to the page.

## What it does

- **Open** makes one HEAD and reads the block that holds the first IFD (1 MiB, `io`'s unit), nothing else. The
  page size, dtype, compression and strip layout are the first page's. The **number of pages** is what the file
  states about itself in the first page's description: tifffile's `{"shape": [z, y, x]}`, or ImageJ's
  `images=`. A file that states none has its chain walked at open to count the pages (for a compressed stack
  that is the file's length in bytes, once).
- **Read** walks the chain from the last IFD it knows to the page asked for, and remembers every IFD it passes
  (its offset and its strip tables), so no part of the chain is walked twice by one array.
  - Where the IFDs lie less than 1 MiB apart (an IFD in front of every compressed page; the IFDs behind the
    pixel block), the walk takes the file in runs, as long as the pages still to pass are expected to be and 32
    MiB at most. `io` asks for a run in requests of 8 MiB, four at once. So page k of a mask costs the bytes in
    front of it, in few requests: page 150 of the 30 MB vasculature mask cost 8.4 MB and 1.9 s, page 599 the
    rest of the file.
  - Where they lie further apart (an IFD after every uncompressed page of megabytes), each IFD is one small
    read, one block of `io`. That is the walk tifffile makes; `tiff-stack-ifd-stride-krokicki-568` reads such a
    file without it.
  - Every IFD the walk reaches is checked before a pixel is taken from it: it must describe a page like the
    first (size, bits, sample format, compression, predictor, rows per strip, strips not tiles), with the
    right number of strips inside the file, and it must end the chain exactly when it is the last page the file
    states. A chain that ends early, goes on after the last page (a second image in the file) or points
    backwards at an IFD already visited raises, naming the page and the byte.
- **Pixels.** Of an uncompressed page whose strips follow each other, the rows asked for are one byte range (a
  256 x 256 box of a 2020-wide float32 page: 2 MB, the 2 or 3 blocks its rows lie in). Of a compressed page, the
  strips that hold the rows asked for are read in one request and inflated; the others are not decoded.
  Compressions: none, deflate (8 and 32946), LZW (5), zstd (50000), packbits (32773); horizontal differencing
  (predictor 2) of integers. Classic TIFF and BigTIFF, either byte order.
- **Retries.** The harness asks a request that fails in transit four times. Each step of this snippet that makes
  requests (the HEAD, an IFD, a run of the walk, a run of rows or strips) is tried again on top of that: up to
  12 times, waiting 1, 2, 4, 8, 16 and then 30 s, and not again once a step has been failing for 10 minutes.
  Tried again are the HTTP client's transport errors (a refused or dropped connection, `ProxyError: 502 Bad
  Gateway`, a timeout, a body cut short), 5xx answers and the harness's error for a body of the wrong length,
  told by class name since a snippet may not import the client. `BudgetExceeded`, `HostNotAllowed`, a 404, a
  429 and the snippet's own errors are raised at once. This is the retry of
  `tiff-stack-ifd-stride-krokicki-568`, which was written against the same host (ftp.ebi.ac.uk).

## What it reports

- **axes** `zyx`, z the page index; `yx` for a file of one page. There is no axis param: a page is a z plane.
- **dtype**: the file's, in native byte order: 8, 16, 32 and 64-bit integers, 16, 32 and 64-bit floats. A mask
  stored as `int64` is `int64`. Values are the stored samples; a min-is-white page is not inverted.
- **voxel_size_nm**: `None`. Plain TIFF resolution tags describe print size (these files say 1/1, no unit).
  Take it from the record.
- **access**: `chunk` for uncompressed pages (rows by range), `plane` for compressed pages (a page's strips lie
  together and come in one request; the harness then looks at a whole label plane when it places a crop on an
  annotation), `file` when the server does not answer Range requests and the file was staged whole with
  `io.fetch`.

## Params

- **`count`** (optional): the number of pages (z planes) the file must have. **How to choose it:** from the
  record's shape for the array (`technical.arrays[].shape[0]`), when that shape is this file's. Open fails on
  another number and the error names the file's own (`params.count says 601 page(s); its first page's
  description states 600`), so no other tool is needed to find it. Without `count` the shape is what the file
  states. It adds a check, never a choice: nothing else about the file is a param.

One URL per array, a plain file URL (no glob, no zip member): several files are several arrays of the binding.

## Known limits

- **The page count of a file that states it is the file's word until the walk reaches the last page.** Open
  checks only that the second IFD lies inside the file. A file cut short, or one whose chain has another number
  of pages than its description, raises at the read that reaches the place, not at open. Each page that is
  read comes from its own IFD, reached through the chain from the first, so a page index is never guessed.
- **A page deep in a compressed stack costs the bytes in front of it**, once per array: half the file on
  average for one crop, the whole file for a job that reads its last pages. That is less than reading the
  file at open and more than a format with an index would cost; the chain allows nothing better.
- A stack of uncompressed pages with an IFD between them is walked with one request per page passed; use
  `tiff-stack-ifd-stride-krokicki-568` for it.
- Grey pages in strips only. Refused at open, with what the file is: colour or several samples, tiled pages
  (`tiff-tiled-http`), 1-bit pages, JPEG and other compressions, a floating point predictor, an Orientation
  other than top-left, fill order 2.
- Pages are z. Refused at open: a tifffile description with more than one axis in front of y and x or with
  named axes other than z (`{"shape": [3, 2, 64, 64]}`, `"axes": "TYX"`), an ImageJ hyperstack with channels or
  frames, an OME-TIFF (its XML is not read), and a file whose description states several planes behind one IFD
  (tifffile's `truncate`, ImageJ over 4 GB). `tiff-zip-member-krokicki-577`, `tiff-zip-member-channel` and
  `tiff-zip-member-timepoint` read those.
- All pages must be like the first; a pyramid's reduced pages or a second image of another size raise when the
  walk reaches them.
- The IFDs passed are kept in memory: 16 B a strip, 3.4 kB a page of 215 strips, 7 MB for a stack of 2,000
  such pages read to its end.
- The planes of a z range are read one after the other, and a decoded page is not kept: the same plane asked
  for twice is inflated twice (its bytes are in the job's block cache).

## Example

`examples/s-biad4303-placenta-synchrotron-microct-villous-tree.yaml`: three of the 79 crops, each with its villi
and its vasculature mask, all nine arrays through this snippet:

| volume | crop | shape (z, y, x) | villi mask | vasculature mask |
| --- | --- | --- | --- | --- |
| DAPHNE-72_167918 | 4.17 GB, classic TIFF | 600 x 860 x 2020 | 72.6 MB | 30.3 MB |
| DAPHNE-72_167915 | 7.16 GB, BigTIFF | 1300 x 840 x 1640 | 128 MB | 60 MB |
| DAPHNE-61_167971 | 26.0 GB, BigTIFF | 2010 x 1610 x 2010 | 321 MB | 120 MB |

The other crops bind the same way, one raw per `CROP/<stem>-CROP.tif` with
`VILLI_SEGMENTATION/<stem>-CROP_VILLI.tif` and, for 20 of them, `VASCULATURE_SEGMENTATION/<stem>-CROP_VASCULATURE.tif`.
The example holds three so that a test job touches a classic TIFF and BigTIFFs of two sizes without opening 178
files on a host that drops connections. `VILLI_SEGMENTATION/` also holds `158025-RAW_VILLI.tif`, which belongs to
no crop and is not bound.

What was checked:

- `harness smoke` of the example binding: `ok`, no warnings, the nine shapes of the table (each mask with its
  crop's), 10,485,760 bytes fetched: one block per file to open it and the patch.
- `harness crop --n 4` of the example binding: 4 crops made, none rejected, no errors, 602,365,220 bytes in 111
  s. The four fell into DAPHNE-61_167971 at z 1797, 1651, 1717 and 154, so nearly all of its two masks (321 and
  120 MB) was walked; the crop itself cost a few MB. `harness verify` of them found one thing, `crop.json has
  no licence`, which is the record block of the issue (it has no `license`), and `harness preview` shows the
  mask outlines on the tissue's edges.

- Against tifffile on the real files (`tifffile` decoding the same page from the IFD it finds itself): pages 0,
  300 and 599 of the DAPHNE-72_167918 crop, pages 0, 150 and 599 of its vasculature mask and pages 1 and 2009
  of the DAPHNE-61_167971 crop, a 256 x 256 patch and the whole plane each, all equal. Opening cost 1 MiB a
  file; a patch of a crop page 3.1 to 4.2 MB (the tail the first time, and the blocks of its 256 rows).
- On files written for the test, through the harness loader over a local range server: deflate with strips
  of 4 rows, of the whole page and of more rows than the page has, LZW, zstd, packbits, predictor 2, BigTIFF and
  big-endian files; uncompressed `float32`, `uint8`, `int16` and `float64` stacks, contiguous and not, in
  strips of 4 and 9 rows; regions with negative steps, single rows and columns, empty selections; pages
  appended without a description (counted at open, `count` right and wrong); an ImageJ stack; one page (`yx`);
  the refusals listed above; a file cut short, a file of two images, a file of unequal pages and a chain that loops; a server
  that ignores Range (`file`); nine 503 answers in a row; that open fetches one block, that a read of page 10
  of a 60-page deflated stack fetches no more than the blocks up to that page, that pages already passed
  cost nothing again and that the whole walk takes at most 6 requests; that a patch deep in a 128 MiB
  uncompressed stack costs the first block, the tail and the blocks of its rows.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
