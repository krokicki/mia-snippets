# tiff-zip-volume-per-timepoint-i1532

A time series kept as **one multi-page TIFF per time point**, the files members of one zip, presented as **one
array with a `t` axis**: a file per frame. Written for `zenodo-20079286-biodiverse4d-2psam-sparse-view`
(BioDiverse4D, Zenodo 20079286): each zip holds `gt/vol_N.tif` (a 64-plane target volume per time point N) and
`input/inp_N.tif` (the 13 views measured at that time point), plain multi-page TIFFs with Deflate, PackBits or
uncompressed pages, every member deflated in the zip.

## What it reads

- **urls**: `<zip url>::<glob>` over the zip's member names (fnmatch; `*` also crosses `/`), e.g.
  `.../Bead_tube_seq_group1.zip::gt/vol_*.tif`, or members by name; one or several urls, all in the same zip. The
  snippet resolves a glob itself from the zip's directory. macOS sidecars (`__MACOSX/`, `._*`) are never taken.
  One series is one array: `gt/` and `input/` are two arrays, and so are two folders of one zip
  (`delbg/gt/vol_*.tif`, `delsoma/gt/vol_*.tif`).
- **files**: single-channel TIFFs (grey, any integer or float dtype, either byte order) with one IFD per page.
  The pages are found through the IFD chain, so any layout is read: libtiff's (the strips of a page, then its
  IFD, page after page: the files here), tifffile's, ImageJ's. Pages may be uncompressed or compressed (Deflate,
  PackBits, LZW, whatever tifffile decodes).
- **the array**, by `params.axes`:

  | `axes` | the pages of a file are | array |
  |---|---|---|
  | `zyx` | the planes of one volume | `tzyx (files, pages, ny, nx)` |
  | `cyx` | channels or views of one time point, not depths | `tcyx (files, pages, ny, nx)` |

  The dtype is the file's, in native byte order. `access` is `frame`. `voxel_size_nm` is always `None` (see
  Limits).

## Frame order and pairing

- Frame `i` is the file with the **i-th smallest number in its name, read as a number**: `vol_2` before `vol_10`,
  and `vol_31` .. `vol_40` are frames 0 .. 9. The number is the one run of digits that differs from file to file.
  A zip lists its members by name as text (`vol_1`, `vol_10`, `vol_11`, ...); that order is never used. Files
  whose names differ in anything but one number (other text, two numbers, `01` beside `1`) do not say their
  order and are refused with the name patterns the urls match.
- The numbers are on the opened array as `numbers`, in frame order, and are quoted in the error for a `t`
  outside the array. Frame `i` is the i-th file, not the time point numbered `i`: a glob that leaves numbers
  out, or a zip that lacks some, gives frames that are not consecutive in time.
- **Frame `i` of `input/inp_N` is frame `i` of `gt/vol_N`** when both globs match the same numbers, because
  both arrays are ordered by N. The snippet does not check one array against another; compare the two arrays'
  `numbers` (or the two lists the zip's directory gives) when binding a pair.
- Within a file, the planes (or channels) are its pages in the order of the IFD chain.

## Params

- `axes` (`zyx` or `cyx`): the axes of **one file**, pages first. It says what the pages are, and is chosen from
  the record's documents, not from a tool:
  - `zyx` where a file is a volume (the record's "3D volume per time point");
  - `cyx` where the pages of a file are several images of one time point that are not depths: channels, or the
    views of a multi-view measurement (the 13 pages of `input/inp_N.tif` here). `z` there would claim a depth
    in the specimen that a crop along z then reads as real;
  - left out, the file's own description decides where it names the axis: ImageJ `slices=N` (z) or
    `channels=N` (c), a tifffile description with `axes`. A file that says nothing (a plain multi-page TIFF, as
    here) makes the open raise with the number of files, the page count, page size and dtype of the first file,
    and both choices;
  - a header that calls the pages frames (ImageJ `frames=N`) is refused when `axes` is left out: a file that
    holds the time points itself is another reader's. Set `axes` against a header only where the header is
    wrong, and give the reason in the binding.

A url that matches nothing, names no member, or matches files that are not TIFFs raises with what the zip
holds: its TIFF files by name pattern (every number as `#`) with their count, sizes and an example, and its
other members. The globs are read off that. No param needs `harness describe`.

## What a read costs

A deflated member can only be read from its beginning, and in these files the IFD of a page lies behind its
strips, so reaching page `p` of a file means inflating the file up to it.

- **Opening** reads the zip's directory and the **first file's member whole**: its IFD chain is walked to the
  end to count the pages (libtiff's layout puts the last IFD at the end of the file), and the member's length
  and CRC are checked there. Here that is 0.6 MB (bead `gt`) to 65 MB (Microglia `gt`) of packed bytes.
- **Every other file is taken to be laid out like the first** (page count, page size, dtype) and is checked
  against it when a frame of it is read: each page read is compared with the first file's, a page the file
  lacks raises with the file's page count, and reading a file's last page checks that no page follows it. A
  file with more pages than the first is found only there.
- **A read** of frame `t` costs that file's packed bytes from its beginning up to the last page under the box
  (the whole member for its last plane; `access` is `frame`), the first time. The bytes are asked for in one
  long read, the member's local header with them, sized by the member's own ratio: `io` makes that one range
  request per 8 MiB, four side by side, which matters on a host that limits requests (Zenodo). A later read of
  the same file starts from a kept inflater state (one every 8 MiB of inflated data, or 1/256 of the member),
  fetches nothing that was fetched, and inflates at most one step. The 4 files read last stay open.
- Of a page in strips only the strips that hold the rows of the box are decoded (16 rows a strip here); of an
  uncompressed page only those rows are read. A tiled or JPEG page is decoded whole.
- Neither the packed nor the inflated member is held whole, in memory or on disk. A pass that reaches a
  member's end checks its length and CRC against the zip directory.
- A **stored** member is read by range instead: the blocks that hold its IFDs up to the page and the strips
  under the box. `access` is `frame` all the same, the most a read can cost.

## Limits

- No voxel size. The files here carry libtiff's default resolution (72 dpi), which is a print size, and the
  record found none elsewhere. ImageJ's calibration is not read either; a dataset whose headers state a real
  voxel size needs another reader.
- One axis of pages per file: a hyperstack (ImageJ `frames`, `slices` or `channels` together above 1 in one
  file; several axes in a tifffile shape), RGB pages and OME-TIFF are refused with the reason. A stack written
  behind a single IFD (ImageJ over 4 GB, tifffile's contiguous series) is refused: its header counts more pages
  than the IFD chain holds.
- Every file of an array has the first file's page count, page size and dtype. Sets of other sizes are other
  arrays (here 512 x 512 beads, 492 x 492 `*_single`, 924 x 924 Microglia): one zip, one series.
- Zip members packed with a method other than Deflate or Stored (Deflate64, zstd) are refused by name. A zip in
  a zip is not read.
- Supersedes nothing. `tiff-timelapse-nested-zip-glob-i887` (files end to end along z, nested zips) and
  `tiff-zip-time-series-inflate-i1285` (uncompressed pages in one run, also behind a single IFD; `pages: t`)
  read layouts this one does not; for a record with time whose files are one compressed or libtiff-written
  volume per time point in a zip, this is the reader.

## Tested on

`examples/zenodo-20079286-biodiverse4d-2psam-sparse-view.yaml`: `Microglia_single.zip`, `gt/vol_*.tif` as
`tzyx (32, 64, 492, 492)` uint16 (uncompressed pages) and `input/inp_*.tif` as `tcyx (32, 13, 492, 492)` uint16
(PackBits pages). `harness smoke` passes (25.7 MB fetched: the directory and the first member of each set) and
`harness crop --n 4` makes 4 crops of 4.

Whole frames were compared with `tifffile.imread` of the member as Python's `zipfile` inflates it, a decode that
shares nothing with this snippet's inflater or strip reads:

| zip | set | pages | frames compared |
|---|---|---|---|
| `Bead_tube_seq_group1.zip` | `gt/vol_*.tif`, `tzyx (8, 64, 512, 512)` | Deflate | 0, 3, 7 |
| `Bead_tube_seq_group1.zip` | `input/inp_*.tif`, `tcyx (8, 13, 512, 512)` | PackBits | 0, 5 |
| `Microglia_single.zip` | `input/inp_*.tif`, `tcyx (32, 13, 492, 492)` | PackBits | 1 (`inp_2`), 9 (`inp_10`), 31 (`inp_32`) |
| `Microglia_single.zip` | `gt/vol_*.tif`, `tzyx (32, 64, 492, 492)` | none | 0 |
| `Neutrophil.zip` | `input/inp_*.tif`, `tcyx (10, 13, 824, 824)` | PackBits | 0 (`inp_31`), 9 (`inp_40`) |

All equal. Frames 1 and 9 of Microglia_single are `inp_2` and `inp_10`, where the zip's own order has `inp_10`
second.

The bead targets read correctly but are 98 to 99.6 % zeros on every plane, so the harness's content filter
refuses every crop drawn from them (a crop job with `Bead_tube_seq_group1.zip` bound made 0 crops of 40 draws);
the example binds Microglia_single for that reason.
