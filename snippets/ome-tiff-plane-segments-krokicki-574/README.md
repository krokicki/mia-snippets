# ome-tiff-plane-segments-krokicki-574

Reads **one single-image OME-TIFF at a plain HTTP(S) URL**, stored with **one grey page per plane**, as one
array whose axes are the file's own: `cyx` (one page per channel), `zcyx`, `zyx` or `yx`. It is written for
files of hundreds of megabytes to gigabytes on a host that drops connections: it opens from the first IFD
alone, fetches only the strips (or tiles) a region overlaps, and tries every read of the file again patiently.

`tiff-channels-glob` and `tiff-zip-member-krokicki-17` read the same files, but they visit every IFD at open
(in a file written page after page the IFDs lie megabytes apart: one request per page), fetch a channel's page
whole, and leave a failed request to tifffile, which reports it as `corrupted tag list` or takes it for the
end of the IFD chain. `tiff-tiled-http` retries but refuses pages in strips; `tiff-series-glob` retries but
presents pages as z.

## What it reads

- A TIFF or BigTIFF whose first page carries OME-XML (ImageDescription) with **one image** (one `Pixels`
  element), `SizeT` 1, and channels of one sample each. The planes are pages of the file's main IFD chain, each
  a grey page (tifffile axes `YX`) of `SizeY` x `SizeX` and of the first page's dtype.
- **Which page is which plane** comes from the OME-XML: `DimensionOrder` (`XYCZT`: c runs fastest, as tifffile
  writes `ZCYX`) and the `TiffData` elements (`IFD`, `PlaneCount`, `FirstZ`, `FirstC`, `FirstT`, with the
  schema's defaults; none at all means the pages in order). Every plane must have a page in this file.
- **Axes**: `z` when `SizeZ` > 1, `c` when more than one channel is kept, then `yx`. **dtype**: the pages'.
- **Segments**: strips or tiles, in any compression tifffile decodes (the files it was written for are
  deflate strips of 16 and 26 rows). Reduced copies in SubIFDs (a pyramid per page) are not read.
- **voxel_size_nm**: `PhysicalSizeX/Y/Z` with their units, for the spatial axes the array has and the file
  gives; `None` when it gives none.
- **access**: `chunk` when a page has several segments (a y/x box costs the segments it overlaps), `plane` when
  each page is one segment (a small page, or a file written with one strip per page): such a segment is
  fetched and decoded whole, as its compression makes it.

### What a read costs

`open_array` reads the header, the first IFD and the OME-XML: the file's first 1 MiB block and, where the
OME-XML was written at the end of the file (tifffile does), its last. No other page is visited, so opening does
not depend on the number of pages.

`read` needs the IFD of each page it is asked for. A TIFF names an IFD only in the IFD before it, so the chain
is walked from the first page to that page, once, and remembered: two short reads per IFD, which the harness
serves from the 1 MiB block they lie in. Where the pages are over 1 MiB each, reaching page k costs about k MiB
the first time (plane z, c of a `zcyx` file is page `z * SizeC + c`), and then the segments of the box.
Each page is checked when it is first read: a grey page of the first page's shape and dtype, with as many
segment offsets and byte counts as its strips or tiles make. A chain that ends before a page the OME-XML names
raises, with the number of pages the file has.

## Params

- **`drop_channels`** (optional): a list of channel names to leave out of the c axis, each exactly as the file's
  OME-XML writes it (`Channel/@Name`). Every channel of that name is left out; the others keep their order,
  and with one channel left the array has no c axis. Use it for channels that are not images: an imaging mass
  cytometry export (steinbock, MCD export) carries the acquisition's coordinate columns as its first three
  channels, named `X`, `Y` and `Z` (the column index of each pixel, its row index, and its running number), so
  such a file is bound with `drop_channels: [X, Y, Z]`. Background and noise channels of the instrument
  (`80ArAr`, `190BCKG`, ...) are measurements and stay unless the binding has a reason to drop them.

  How to choose it without any other tool: bind the file with a name that cannot exist
  (`drop_channels: ['?']`) and run `harness smoke`; the error lists every channel as `c index: 'name'`. A name
  the file does not have always raises that list, so a binding copied to a file with other channels fails at
  open instead of reading the wrong ones. Without the param the array has every channel of the file, in file
  order; say in the binding's `reasons` what the dropped channels are.

One URL per array, a plain file URL (no glob, no zip member); several files are several arrays of the binding.

## Retries

The harness asks a request that fails in transit four times (1, 4 and 16 s apart). Every read of the file's
bytes by this snippet (the HEAD at open, the header, an IFD, a segment) is tried again on top of that when it
still fails: up to 12 times, waiting 1, 2, 4, 8, 16 and then 30 s between tries, and not again once it has been
failing for 10 minutes. Tried again are the HTTP client's transport errors (a refused or dropped connection,
`ProxyError: 502 Bad Gateway` to a CONNECT, a timeout, a body cut short), 5xx answers and the harness's error
for a body of the wrong length; they are told by class name, as a snippet may not import the client.
`BudgetExceeded`, `HostNotAllowed`, a 404, a 429 (the harness has waited for it as the server asked) and every
error of the snippet itself are raised at once.

The retries sit below tifffile: tifffile parses an IFD through a file object whose reads already are patient,
and the IFD chain is walked by the snippet itself. A read that fails for good is raised as the error it was,
also where tifffile would have logged it and gone on with a shorter page list or without the tag. Bytes of a
failed attempt that the harness charged still count against the job's cap; blocks already in the job's cache
are not asked for again.

## Known limits

- One image per file. A file whose OME-XML has several images (series, or a plate's fields), a time axis
  (`SizeT` > 1), RGB pages or planes in other files (a multi-file OME-TIFF, a companion `.ome` file) is refused
  at open with what it has. A TIFF without OME-XML is refused: its pages are not named as z or c
  (`tiff-stack-ifd-stride-krokicki-568`, `tiff-series-glob` read stacks of z pages).
- The page count is not checked at open; a file with fewer pages than its OME-XML names raises at the read of
  the first plane that is missing. The OME-XML's `Type` is not compared with the pages' dtype: the pages' is
  reported.
- The first read of a late plane of a large file walks the chain up to it (about 1 MiB per page passed); the
  harness's 1 MiB blocks are the unit, whatever the size of an IFD.
- A segment is fetched and decoded whole: a page stored as one large strip costs the whole page per read.
- Channel names are read for `drop_channels` only; the array does not report them.
- Retries end after 12 tries or 10 minutes of one read: a host that is down for longer still fails the job.
- A server without Range requests has the file staged whole with `io.fetch`, which the harness grants only to
  small files.

## Example

`examples/s-biad2843-mouse-embryo-imc-he-stpt.yaml`: BioStudies S-BIAD2843, imaging mass cytometry (IMC), H&E
and serial two-photon tomography (STPT) of two mouse embryos. All OME-TIFFs were written by tifffile
2024.5.22 as BigTIFF with deflate strips, a pyramid in SubIFDs per page and the OME-XML at the end of the file.

- 28 IMC ROIs (`*_Q001..Q017` of embryo EMMA, 48 channels; `*_Q001..Q011` of EMMET, 50 channels), float32,
  66-666 MB (EMMA) and 0.25 MB-0.9 GB (EMMET), each bound as `cyx` with `drop_channels: [X, Y, Z]`: 45 and 47 channels.
  EMMA Q001 is 45x2219x3907 in strips of 16 rows; EMMET Q002 is 47x100x100, one strip per page.
- The STPT volume, 7.3 GB, `zcyx` 30x4x6239x4979 uint16 (channels WGA-A594, Eosin1, Eosin2, DAPI) in strips of
  26 rows, pixel size 2.24 µm in y and x and 20 µm in z.
- The two H&E `.svs` scans are read by `wsi-czi-svs-rgb`.

`harness smoke` on the whole binding (31 arrays) passed with 48.5 MB fetched in 8 minutes: every ROI opened as
45 (EMMA) or 47 (EMMET) channels, the STPT file as 30x4x6239x4979, the patch read from EMMA Q001; its only
warnings are the two `.svs` arrays' uint8 against the record's raw dtypes. A smoke of EMMET Q002, EMMA Q001 and
the STPT file, in that order, fetched 3.3 MB.

Compared with tifffile's own decoding of the same pages (`TiffFile.pages[k].asarray()`, which fetches the page
whole), the reads are equal: all 50 planes of EMMET Q002; 256x256 boxes of EMMA Q001 at c 0, 20 and 44 of the
bound array (pages 3, 23 and 47, the last page of the file); 256x256 boxes of the STPT file at z 0, c 0 and at
z 3, c 1 (page 13). What they cost: opening EMMA Q001 2.0 MB and the STPT file 1.1 MB; the box at c 0 of EMMA
Q001 4.2 MB, at c 20 22 MB and at c 44 a further 27 MB (one 1 MiB block per IFD passed on the way, the chain
being remembered; the strips of a box are one or two blocks); the STPT box at z 3, c 1 16.8 MB, where a
page is over 40 MB. `ftp.ebi.ac.uk` served a 1 MiB block in 6 to 16 s during these runs.

`harness crop --n 4` on those three files made four crops, none rejected, all drawn from the STPT volume (z 29
c 2, z 10 c 2, z 26 c 0, z 27 c 3: tissue), with 138.6 MB fetched in 15 minutes, most of it the walk to page
118 of the file's 120 for the first crop.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
