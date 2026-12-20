# tiff-zip-member-inflate-movie-i1644

Reads one multi-page grey TIFF **movie** that is a member of a zip, whole, as **one array with a t axis** (`tyx`),
**without staging the member**. It was written for 500 fps dark-field movies of sperm flagella kept as
`Movie.tif` members of a 24.7 GB zip on Zenodo: every member is deflated, 32 of the 44 are 2.2 to 3.9 GB files
(0.7 to 1.2 GB as stored) whose pages are PackBits strips, and the host answers many requests with 429. A reader
that inflates such a member at open does not finish. This one opens it for the zip's directory and the first MiB
of the member, and a read inflates the member in place only as far as the frame it wants.

- **URLs.** Exactly one file: `<zip url>::<member>` (deflated or stored), or a plain URL. A glob is accepted when
  it matches one file; more raise, and the error lists them. A member the zip does not have raises with the zip's
  TIFF members.
- **Axes.** `tyx`. Frame i is the file's i-th page, the i-th IFD of its chain: the order the frames were written,
  which for a camera's movie is the order they were taken. Nothing else in these files gives an order, and no name
  is sorted. That the pages are time and not depth is the record's statement (2D+t, a movie at 500 fps), not the
  file's: bind this snippet only to a file whose pages are frames. A file of one page is a movie of one frame.
- **dtype.** The file's: 8-, 16-, 32-, 64-bit unsigned or signed integers, 32- and 64-bit floats, either byte order.
- **Access.** `plane` for a deflated member (a read costs the member up to its frame, far more than the plane)
  and for pages of one compressed strip; `chunk` for a stored member or plain URL whose pages are several strips
  or uncompressed rows.
- **Voxel size.** `None`. The PackBits files carry XResolution 72/1 per inch, a writer's default and not a pixel
  size; the uncompressed ones carry none.

## Params

- **`frames`**: the number of frames, **left out unless an error asks for it**. The snippet counts the frames
  itself wherever it can (below). It asks for `frames` at open only for a large deflated member whose size does
  not give a whole number of evenly spaced pages; the error states the page size, the spacing of the first IFDs and
  the quotient. The count then comes from the record's documents. It is always the whole series: the read of the
  last frame raises unless the IFD chain ends there, a read past the file's last page raises with the count the
  file has, and a `frames` that differs from a count the snippet made itself raises with that count.

Nothing here needs `harness describe`: the errors of `harness smoke` say what the file offers.

## Two layouts, told apart from the first IFD

1. **A run**: uncompressed pages that follow each other from the first strip, the other IFDs behind the pixels
   (ImageJ stacks, plain multi-page writers; the dataset's 12 `Hyperactive vs Non Hyperactive` movies). The first
   IFD names the second, which lies where the pixels end, so the frame count is that distance over the bytes of a
   page: exact, from the first MiB. Frame k's rows are read where they lie; the IFDs behind the pixels are never
   read, so pages after the first are taken to be like it.
2. **A chain**: an IFD beside each page (libtiff: strips, then their IFD, as in the dataset's 32 PackBits movies;
   tifffile: the IFD, then its strips). Strips of LZW, Deflate, PackBits or uncompressed data, Predictor 1 or 2.
   The chain is followed as it is met, only as far as the highest frame read, each IFD's place remembered; a page
   is parsed when it is read and must have page 0's width, height and dtype; only the strips under the rows asked
   for are decoded.

## How the frames of a chain are counted

A chain's pages can only be counted by following it to the last IFD, and in a deflated member that is the whole
member. So:

- **A plain URL, a stored member, or a deflated member of at most 64 MiB as stored**: the chain is followed to
  its end at open. Exact.
- **A larger deflated member**: it is **not** inflated to be counted. Open follows the first 8 steps of the chain
  (about a MiB) and takes the count from sizes: `1 + (file size - first IFD - what of a page lies from its IFD
  on) / spacing of those IFDs`. This is used only where those IFDs are evenly spaced (within 16 bytes, or 1/512
  of the spacing) and the quotient is within a quarter of a page of a whole number; otherwise open raises and
  asks for `frames`. PackBits pages of camera noise are that even: a row of noise packs to its own bytes plus one
  per 128.
  **This count is derived, not read**, until a read reaches the file's end. Every read holds it to the chain as
  far as the read goes: a frame the chain does not reach raises with the number of frames the file has, and the
  read of the last frame checks that its IFD ends the chain (if it does not, the chain is followed up to 64
  pages further to say how many there are). In both cases the error says to set `frames` to that count. A read
  elsewhere does not check the end.

For the dataset's files the derived counts were checked once by following the whole chain (Tested, below).

## How it reads a deflated member

`io.open(<zip url>)` reads the zip by range. The snippet reads the zip's directory and the member's local header
and inflates the member's Deflate stream with zlib, in cells of 4 MiB of TIFF bytes (larger for a member of more
than 4 GiB, so about 1024 at most). When inflating first reaches a cell's start a *mark* is kept: the offset of
the next compressed byte and a copy of the inflater (its 32 KiB window and state). A later read of bytes already
passed inflates only the cells it touches, from their marks, and the compressed bytes come from `io`'s block
cache. The last 64 MiB of inflated cells and of decoded strips are kept. Before it walks to frame k the snippet
estimates where that frame ends and asks the zip for the compressed bytes up to there at once, 32 MiB at a time,
which `io` sends as up to 4 requests side by side.

**What a read costs**: frame k of a deflated member costs the member up to frame k, once per job. A crop at a
random frame of a 0.9 GB member costs 0.45 GB on average; frames near the start are cheap. Reads in rising
order of t never inflate twice.

## Other snippets for such files

- `tiff-zip-member-inflate-planes-i922` reads a run of pages the same way as `zyx`, for a stack; this snippet is
  its reading of a member with the pages as frames, and with the uncompressed-run layout added.
- `tiff-zip-member-movie-or-page-lazy-i1549` (`pages: t`) reads uncompressed pages in one run only, and one-IFD
  ImageJ stacks over 4 GB, which this snippet refuses (their pages are counted in the description alone).
- `tiff-movie-zip-member-i1275` stages the member whole: the reader for a small member, and for layouts refused
  here.

`supersedes` is null: both of the first two read things this one does not (a bounded run as `zyx` and one class
of a class-id map; one page as a `yx` plane), so their bindings stay valid.

## Refused, each with what the file has

- A first IFD, or a step from one IFD to the next, that lies more than 256 MiB of stored bytes into a deflated
  member (compressed pages with all IFDs at the end): the layout forces the whole member.
- One IFD and room for more pages behind it (ImageJ over 4 GB, tifffile `truncate`).
- A header whose first-IFD offset is 0 or outside the file; a member that is not a TIFF.
- Tiles, RGB and other multi-sample pages, JPEG and other compressions, 1- and 4-bit pages, FillOrder 2, pages
  that differ from page 0, Deflate64 and encrypted members.

## Tested

- **The example** (`zenodo-884626-sperm-flagellum-darkfield-centerlines`), three movies, one of each kind, all
  deflated members of `collected_data.zip`:
  - `Hyperactive vs Non Hyperactive/Hyperactive/Cell3/Movie.tif` (36,655,180 B stored, 121,279,235 B): a run,
    big-endian uint16, ImageJ; `[1001, 246, 246]`, the record's shape.
  - `Other/Cell1/Movie.tif` (903,693,747 B stored, 2,657,916,826 B): a chain, 231x231 uint16, 7 PackBits strips
    of 35 rows a page, IFDs 107,892 B apart; derived count 24,635.
  - `Progesterone Release/Donor#1/Cell1/Movie.tif` (694,322,906 B stored, 2,320,083,690 B): a chain, 273x273
    uint16, 10 PackBits strips of 30 rows, IFDs 150,694 B apart; derived count 15,396.
  - `harness smoke`: ok, shapes `[1001, 246, 246]`, `[24635, 231, 231]`, `[15396, 273, 273]`, no warnings,
    7,355,098 bytes fetched, 48 s.
  - **The derived counts against the files**: each PackBits member's whole IFD chain was followed once (with
    the page walker of `tiff-zip-member-inflate-planes-i922`, the whole member inflated, 15 and 7 minutes).
    `Other/Cell1` has 24,635 pages, its IFDs 107,886 to 107,894 B apart, the last at byte 2,657,916,580;
    `Progesterone Release/Donor#1/Cell1` has 15,396, 150,690 to 150,694 B apart, the last at byte
    2,320,083,420. Both are the derived counts.
  - **Pixels against tifffile**: the first 30 MiB of each member inflated with plain zlib (no cells, no marks)
    and decoded by tifffile (PackBits) or numpy (the run), compared with frames 0, 1, 100 and one of 190 to 270
    of each array, whole and as a strided, reversed box: equal.
  - `harness crop --n 4`: 4 crops made, no errors or warnings, all of the Progesterone movie, frames 801,
    1359, 7851 and 14855 of 15,396 (so the member was inflated to within 4 % of its end), 677,395,162 bytes
    fetched, 7 min 55 s. The crops show the tethered head and the flagellum, bright on dark. `harness verify`
    passed every check of the PNGs and boxes; its one finding, `crop.json has no licence`, comes from the
    record excerpt the test was run with (the issue's Record block), which has no licence block.
- **Synthetic files** through a fake `io` (not in the repository; CI admits only the snippet's directory): 1,728
  files written strips-then-IFD, IFD-then-strips and as a run with the IFDs behind, both byte orders, uint8,
  uint16, int16 and float32, uncompressed, LZW, Deflate and PackBits, Predictor 1 and 2, one and several strips
  a page, each as a deflated member, a stored member and a plain URL (member names with `#` and spaces, a zip
  url with a query), with cells of 4 MiB and of 3,000 bytes and the kept cells cut to two. Each file was first
  read back with tifffile, then whole frames and random boxes (steps, negative steps, empty slices, an int row,
  a slice of t) were compared. With the counting limit set to 0: evenly spaced PackBits pages give the right
  count (400), unevenly spaced ones raise and ask for `frames`; `frames` of 398, 399 and 405 on a file of 400
  raise at the read of their last frame with "the file has 400 frames", 300 with "more than 364"; a `frames`
  against a counted file raises with the count. Also: files written by tifffile (ImageJ, PackBits and zlib
  pages, its default multi-page file), a file of one page, a member the zip does not have, a member that is not
  a TIFF, two urls, a one-IFD stack.

## Known limits

- **A derived frame count is checked only by the reads** (above). A file whose pages shrink or grow by more than
  a quarter of a page in total while its first nine are evenly spaced would open with a count that is off, and
  the error comes at the read of the last frames, not at open.
- **Every job inflates again**, up to the highest frame it reads; marks live in memory and nothing is written
  outside `io`. Each array inflates on its own.
- **The member's CRC-32 is not checked**: it covers the whole member, and the point is not to read it. A stream
  that ends early, a strip outside the file or one that decodes short raises.
- **In a run, only the first IFD is read**: the frames after the first are taken to have its size and dtype.
- A chain in a plain URL or stored member is followed to its end at open, one block of `io` per MiB of the file:
  the whole file where pages are smaller than that.
- One file per array; no channels, no z; a time series kept as a file per frame is another snippet's.
