# tiff-stack-ifd-stride-krokicki-568

Reads **one multi-page grey TIFF at a plain HTTP(S) URL** as one `zyx` array, one page per z plane (`yx` for a
single page). It is written for a stack of gigabytes on a host that drops connections: it opens without walking
the file's IFD chain, reads only the rows it is asked for, and tries every request again patiently.

`tiff-series-glob` reads the same content, but opens a stack over 64 MiB with tifffile, which visits every IFD:
in a plain multi-page TIFF they lie between the pages, so the open costs one request per page (hundreds of
megabytes through 1 MiB blocks), a read decodes a whole page, and four tries in 7 s do not outlast a host that
refuses several connections in a row.

## Two ways to read, chosen by the file's size

- **Over 64 MiB: by range, from IFDs at a constant stride** (`access` `chunk`). The pages must be uncompressed
  strips (compression 1, no predictor, not tiled), grey (one sample; photometric 0 or 1), of 8, 16, 32 or 64-bit
  integers or 16, 32 or 64-bit floats. Classic TIFF and BigTIFF, either byte order.
  - **Open** reads the header and three IFDs: page 0's, page 1's (where page 0's says) and the last page's. The
    stride is `IFD of page 2 - IFD of page 1`, as page 1's IFD names it, so the IFD of page k ≥ 1 is expected at
    `IFD of page 1 + (k - 1) × stride`. Page 0 may lie differently (tifffile gives the first page a longer IFD).
    The number of pages is `params.count`, or without it as many strides as fit the file's size. The IFD at the
    last page's place must be an IFD of the first page's layout that ends the chain (next IFD 0); otherwise open
    raises, saying how many pages the size fits. That is about four 1 MiB blocks of the file (the header's and one per IFD), whatever its length.
  - **Read** takes, for each page asked for, that page's own IFD at its derived offset (a few kB, one 1 MiB block
    the first time, then remembered) and checks it: the first page's width, length, sample type and layout, the
    next IFD where page k + 1's is expected, and strips that form one run of the page's size in row order. The
    rows asked for are then one byte range from the offset that IFD gives. So the stride only finds the IFD; no
    pixel comes from an offset that an IFD did not give, and a page that does not fit the stride raises at its
    read, naming the page and the byte.
  - A file over 64 MiB that is compressed or tiled is refused at open with what it is: compressed pages have no
    fixed size, so their IFDs can only be found by walking. Tiled pages are for `tiff-tiled-http`.
- **Up to 64 MiB: whole** (`access` `plane`). The file is read in range requests of 8 MiB into the job's block
  cache (one request for a file under 8 MiB), then opened by tifffile, which walks the IFDs from the cache. It
  must be one tifffile series with axes `YX`, `ZYX`, `IYX` or `QYX` and one page per plane; any compression
  tifffile decodes. A page is decoded whole per read. This is the path of a deflated label stack.

A server that does not answer Range requests has the file staged whole with `io.fetch` (`NeedsFetch`), and the
same two readers work on the staged file.

## Params

- **`count`** (optional): the number of pages (z planes) the file must have. Take it from the record's shape
  for the array (`technical.arrays[].shape`), or from a listing of the dataset; for a stack whose pages are a
  series beside another file (a label stack and its raw), set it on both so they cannot pair at different depths,
  and say where the number comes from in the binding's `reasons`. Open fails on another number and the error
  names the file's own (`... which fits 512 pages` for a large file, `the file has 512` for a small one), so a
  first `harness smoke` with a guessed count tells the right one. Without `count` the shape is what the file
  gives. Nothing else is chosen: a page is a z plane, the dtype is the file's.

One URL per array, a plain file URL (no glob, no zip member); several files are several arrays of the binding.

## Retries

The harness asks a request that fails in transit four times (1, 4 and 16 s apart). Each step of this snippet
that makes requests (the file's HEAD, the header, an IFD, a run of rows, an 8 MiB run of a small file) is tried
again on top of that when it still fails: up to 12 times, waiting 1, 2, 4, 8, 16 and then 30 s between tries,
and not again once a step has been failing for 10 minutes. Tried again are the HTTP client's transport errors (a
refused or dropped connection, `ProxyError: 502 Bad Gateway` to a CONNECT, a timeout, a body cut short), 5xx
answers and the harness's error for a body of the wrong length; they are told by class name, as a snippet may
not import the client. `BudgetExceeded`, `HostNotAllowed`, a 404, a 429 (the harness has waited for it as the
server asked) and every error of the snippet itself are raised at once. Bytes of a failed attempt that the
harness charged still count against the job's cap; blocks already in the job's cache are not asked for again.

## What it reports

- **axes** `zyx`, z the page index (`yx` for one page). **dtype**: the file's, in native byte order; a
  min-is-white page (photometric 0) is returned as stored, as tifffile returns it.
- **voxel_size_nm**: `None`. Plain TIFF resolution tags describe print size, not pixels; take it from the record.

## Known limits

- Only the IFDs of the pages that are read are checked, plus the first two and the last at open. A page between
  them that does not fit the stride is found when it is read, not at open.
- The IFDs must follow each other at one stride from page 1 on. A file whose IFDs are irregular (tags of
  varying length per page) or stored before their predecessors is refused at open or at the page's read; it
  needs a reader that walks the chain.
- An ImageJ hyperstack with one IFD for many planes, colour pages, several series and pyramids are not read
  (`tiff-zip-member`, `tiff-pyramid-level`).
- The per-plane cost of the by-range reader is bounded by the harness's 1 MiB blocks: one block for the page's
  IFD and the blocks its rows touch (256 rows of a 1024-wide float32 page: 1 MiB of rows in one or two blocks).
- A small file is decoded a page at a time; a deflated stack over 64 MiB is refused, not read whole.
- Retries end after 12 tries or 10 minutes of one step: a host that is down for longer still fails the job.

## Example

`examples/s-biad3427-chlamydomonas-axoneme-cryoet-doublet-masks.yaml`: BioStudies S-BIAD3427, cryo-electron
tomograms of *Chlamydomonas* axonemes with instance masks of the microtubule doublets. Five tomograms
(`Tomograms_annotated/tilt<N>-dose_filt_rec.mrc_deconv.tif`), each a classic little-endian TIFF of
2,149,686,280 B = 8 + 512 × (4,194,304 + 4,302): an 8-byte header, then per page 4 MiB of float32 rows in 512
strips followed by 4,302 B of IFD, strip tables and date. They are read by range as `zyx` 512×1024×1024 float32.
Five masks (`Instance_masks/tilt<N>_semantic_map_tilt<N>[-_]dose_filt_rec.tif`), deflated uint32 stacks of
5.0-6.3 MB with ids 0-24, are read whole as `zyx` 512×1024×1024 and paired by tilt number.

`ftp.ebi.ac.uk` refused 84 of the 175 requests of the test runs (`ProxyError: 502 Bad Gateway`), often
several in a row: ten times the harness's four tries of a request all failed, and each time a later try of this
snippet got through. `harness smoke` on the tilt3 tomogram and its mask returned both shapes while fetching 9.3 MB
(3.3 MB to open the tomogram, 5.0 MB for the mask, the rest the patch); on the whole binding, ten shapes of
512×1024×1024 and 45.2 MB. On pages 0, 300 and 511 of the tilt3 tomogram a patch read by this snippet equals the
same page decoded by tifffile from its IFD.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
