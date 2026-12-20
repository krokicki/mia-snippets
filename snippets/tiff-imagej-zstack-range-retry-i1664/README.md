# tiff-imagej-zstack-range-retry-i1664

Reads one ImageJ z stack kept in one plain multi-page TIFF at an HTTP(S) URL: every page is one z plane, in file
order, and the array is `zyx` in the file's own dtype (`yx` for a file of one page). The pages are read by range,
only the rows a read asks for, and the file is never staged.

It was written for EMPIAR-11695 on `ftp.ebi.ac.uk`: twelve stacks of 1.6 to 2.4 GB (classic big-endian TIFF,
uint8, uncompressed, one strip a page, 502 to 654 pages each), on a host that drops requests. A stage job on the
earlier binding died after 935 s and 1.1 GB with `ProxyError: 502 Bad Gateway`, and an earlier read of
`D1_ClassIDLabels_Final.tif` came back as `1 pages in 1 series`: a request lost while tifffile walked the IFDs,
which tifffile takes as the end of the page list. The readers that were there each lacked one thing:

| | by range, rows only | retry of its own | counts the pages itself | reads this header |
|---|---|---|---|---|
| `tiff-series-glob` | no, a whole page a patch | no (`io`'s 4 tries) | no | yes |
| `tiff-imagej-hyperstack-palette-range-i1652` | yes | no | yes | yes |
| `tiff-shaped-pages-i676` | yes | 8 tries | on the first read, through tifffile | no (wants a shaped description) |
| this snippet | yes | 8 tries, every step | at open, walked again when it disagrees | yes |

## What it does

**Open** costs the size request, the first 1 MiB block of the file and its end (2,090,800 bytes of the 1.7 GB
`D1_CLAHE_PREPROC.tif`), and reads no pixel:

- the TIFF header and the first IFD, which must be a grey page of one sample, stored raw in strips (no
  compression, no predictor, no tiles), top row first; y, x and the dtype are its own;
- the ImageJ header: the description of page 0 that starts with `ImageJ=`. Its `images=N` and `slices=N` say that
  the file's N pages are z planes. Of a key that comes twice the first counts;
- the IFDs of the other pages. ImageJ and tifffile leave them together behind the pixels (81,787 bytes with the
  header in the D1 label, after 502 planes), so the walk is one request for the end of the file. Every one is
  read: each page must have page 0's size and type and strips that lie inside the file.

**The page count** is the header's N, checked three ways before the array is returned:

1. `N x page bytes` must fit the file's size (which also says how many such pages the file can hold at most);
2. the chain of IFDs must have N pages: it may not end before the N-th, and the N-th must be the last;
3. a walk that finds anything else (a chain that ends early or goes on, a page unlike page 0, an IFD that points
   outside the file) is thrown away and made again from the second IFD. Only what the last of 2 walks finds is
   an error, and it names the url, the header's counts, the pages found and the pages the size can hold.

The IFDs are parsed here, not by tifffile, so a request that fails inside the walk raises and is tried again
(below); it can't end the list of pages quietly. z is **never** taken from the Info text ImageJ keeps in the
`IJMetadata` tag: in the labels of this entry it quotes the header of an older file (`images=511 slices=511
unit=nm spacing=10.0` in a file of 502 pages). That tag is not read at all.

**A read** asks for the rows it covers of the planes it names, at the offsets each page's own IFD gives: rows
that follow each other in a page are one byte range, and the ranges of a box several planes deep go to `io` in
one call (`io.read_many`, four requests at once), 64 MiB of rows at a time. A 256 x 256 patch of a 1158 x 2922
plane is 256 rows of 2,922 bytes, 748 kB, where the page is 3.4 MB. `access` is `chunk`.

**Every step that makes requests is tried again** when it fails in transit: see Retries.

## Params

None. The file says everything the snippet needs, and nothing has to be looked up with another tool:

- **z** is the ImageJ header's `images` = `slices`, counted against the file as above;
- **axes** are `zyx`: a header whose images are its slices is a z stack. A header that counts `frames` or
  `channels`, or images under no name, raises with its counts and names
  `tiff-imagej-hyperstack-palette-range-i1652`, which names the axes of such a file;
- **dtype** is the file's own, in native byte order, with the values as stored (whole numbers of 8 to 64 bits,
  floats). A MINISWHITE page is not inverted.

A file the snippet does not read raises at open and says what the file holds instead: no ImageJ header (the
error quotes the description; a tifffile shaped TIFF is `tiff-shaped-pages-i676`'s), palette, RGB, compressed or
tiled pages, an Orientation other than top-left, a file that is not a TIFF (an error page served as the file:
its first bytes are quoted), more than one url, a zip member. `harness smoke` on a binding that names the
snippet prints the error.

## Voxel size

From the ImageJ calibration, where its `unit` is a length (`nm`, `micron`, `um`, `µm`, `mm`, `cm`, `m`):
`XResolution` and `YResolution` count pixels per unit and `spacing` is the distance of the slices. The raws of
this entry state `unit=nm`, `spacing=10.0` and 0.148262 px/nm, and open as `{z: 10.0, y: 6.7448, x: 6.7448}` nm.
That is not the record's `imaging.voxel_size_nm` (3.372 nm), which describes the unbound raw frames.

`None` where the header names no such unit or leaves one of the three out. The labels of this entry say
`unit=inch`, 0.003765 px/inch and no spacing (a pixel of 6.7 m: the number of the raw under the wrong unit), and
open with `None`; they lie on their raw's grid. `inch` is never taken for a calibration.

## Retries

The harness's client waits 60 s for an answer, and `io` asks each request up to 4 times (1, 4 and 16 s apart).
On top of that, each step of this snippet that makes requests is tried again after 2, 4, 8, 16, 32, 64 and
64 s, 8 tries in all over more than three minutes, when it fails with

- one of the client's transport errors: a timeout, a connection dropped or cut inside a body
  (`RemoteProtocolError`), and the `ProxyError` a proxy raises when it answers `502 Bad Gateway` for the host;
- an HTTP 5xx, 429 or 408 status;
- the plain `OSError` that `io` raises for a body of the wrong length, and that this snippet raises when a range
  comes back shorter than asked for.

The errors are told by class name, as a snippet may not import the client. The steps are the size request
(`io.open`), each read of the file's structure (the header, the IFDs at the end, a tag's values) and each call
for rows. `io` keeps the 1 MiB blocks that came, so a further try of a call for 32 planes asks only for the
blocks that did not. A step that fails on its 8th try raises `TransitFailure` with the URL, the last error on
one line and the time spent:

```
TransitFailure: https://…/D1_CLAHE_PREPROC.tif: ProxyError: 502 Bad Gateway (still failing on try 8, 358 s after the first)
```

`BudgetExceeded`, `HostNotAllowed`, a 404 and every error about what a file holds are raised at once.

## Known limits

- **A second walk reads what `io` holds.** `io` keeps each block of a file for the job and checks its length, not
  its content, so the second walk of the IFDs gets the same bytes where the first one's came whole. It
  protects against a walk that this reader got wrong from bytes that changed between two calls; a block that
  `io` holds with wrong content stays wrong, and the error then says what the file's size holds.
- **IFDs that lie between the planes** (a stack written page by page) are not walked at open, since each would
  cost a request: they are walked as far as a read needs, and the count against the header is made by the read
  that names the last page; the size check is made at open. No file of EMPIAR-11695 is laid out so; tested on
  a local BigTIFF.
- **A stack over 4 GB that ImageJ wrote behind one IFD** (the pages one behind the other from page 0's offset)
  is read from that run, checked against the size only. Tested on a local file made by cutting the chain.
- A host that gives no size or ignores Range is fetched whole (`io.fetch`, tried again the same way) and read
  from the copy; `access` is then `file`. Tested on the local range server only.
- No channels, frames, palette or colour pages, compressed or tiled pages, zip members or pyramid levels.
- Nothing checks pixel content: these files carry no checksum.
- A host that is down for longer than the retries last still fails the job, after about 6 minutes for an error
  that comes at once and longer for timeouts.

## Example

`examples/empiar-11695-cal51-organelle-fib-sem.yaml`: the six `<X>1_CLAHE_PREPROC.tif` stacks of EMPIAR-11695
(FIB-SEM of Cal51 cells, samples A to F) as raws and each sample's `<X>1_ClassIDLabels_Final.tif` (semantic
class ids) as its label.

| sample | shape (zyx) |
|---|---|
| A | 598 x 909 x 3002 |
| B | 520 x 1075 x 2884 |
| C | 527 x 1026 x 2579 |
| D | 502 x 1158 x 2922 |
| E | 528 x 1356 x 3003 |
| F | 654 x 1236 x 2910 |

Tested against `ftp.ebi.ac.uk` when this was written (2026-12-19):

- `harness smoke` on the example binding: ok, errors `[]`, warnings `[]`, the six raws and six labels with the
  shapes above, 20,491,906 bytes in 80 s (the draft on `tiff-series-glob`: 24,686,210).
- The issue's test, in one job: `D1_CLAHE_PREPROC.tif`, then `D1_ClassIDLabels_Final.tif` (the file of the
  failed read of 2026-12-08). Both open as zyx (502, 1158, 2922) uint8, `chunk`; the raw with
  `{z: 10.0, y: 6.7448, x: 6.7448}` nm, the label with `None`. Each open cost 2,090,800 and 2,091,171 bytes, the
  first 256 x 256 patch of the middle plane 1,048,576. From each file a patch of plane 251, a 64 x 64 box of the
  last two planes and a 256 x 256 box of planes 100 to 131: all equal to tifffile's decode of the same pages
  (which counts 502 pages too), the patch also to the bytes at page 0's offset + 251 planes. The label patch
  holds the ids 0, 1, 3, 4, 10. 142,594,003 bytes in 45 s, the pages tifffile decoded whole for the comparison
  included.
- `harness crop --n 4` on the example binding, as the mia-data worker runs it: 4 crops made, none rejected,
  35,171,970 bytes in 78 s, every source `chunk`, voxel size 6.7448 x 6.7448 x 10 nm in `crop.json`; the label
  crops hold class ids (0, 1, 4, 13, 14, 15 in one). `harness verify` finds each crop's PNGs, box and labels in
  order; its one error is `crop.json has no licence`, which the record block of the issue does not carry.
- `harness stage` on the example binding, the test the issue names (the earlier binding's stage died at 935 s
  and 1,119,399,554 bytes): a rule of patch 256, levels 1, 2, 4 and 200 samples (160 train, 20 val, 20 test),
  an empty `voxel_size.json` and a cap of 5 GB. ok, errors `[]`, 1,538,829,954 bytes in 24 min 22 s; 200
  samples written over samples B to F (34, 39, 47, 33, 47), each with its raw and its label at three levels,
  the voxel size 6.7448 x 6.7448 x 10 nm taken from the file, every source `chunk`. `harness check-stage` on
  the output: ok, no errors. Sample A got no crop under this rule: its 909 rows are fewer than the 1,024 a
  crop's level 4 covers (smoke and the crop job read it). Whether a request failed and was got again in that
  run was not recorded; none failed for good.

On local files (20 tests, through the real loader and `io` over the harness's range server, and behind an `io`
that fails or lies; the tests are not part of the snippet's directory):

- stacks written by tifffile as ImageJ files, big- and little-endian, uint8, uint16, int16, float32, one strip a
  page and 37 rows a strip, and a BigTIFF with an ImageJ header: boxes, single planes, rows and columns, stepped
  and reversed selections and empty ones all equal to the array written. Opening a 7.5 MB stack asked for under
  2 MiB and a patch of 64 rows for one block;
- the label's header (`unit=inch`, no spacing, an Info text with `images=511`): the shape is the file's, the
  voxel size `None`;
- the range server answering 503, 502 or half a body to 9 and 11 requests in a row (more than `io`'s 4 tries):
  the open and the read come through; with the host down for good the read raises `TransitFailure` with the
  url, and reads again once the host is back; a 404 is asked once and is final;
- behind an `io` that raises, once each, `ProxyError`, `RemoteProtocolError`, a timeout, 503, 429, 408 and an
  `OSError` for a short body, in the size request, the header, the IFD walk and a read of rows, with and
  without `io.read_many`: all come through. A 404, a 403, `FileNotFoundError`, a `RuntimeError` (the cap's
  class) are raised at the first; 8 `ProxyError`s in a row are a `TransitFailure` after 8 calls;
- a walk whose bytes end the chain early (the IFDs as zeros, or a next-IFD offset of 0 after page 5) once: the
  second walk gives the file's 12 pages. The same twice: `the ImageJ header says images=12, slices=12, 12 pages,
  and the chain of IFDs ends after 5 (its … bytes hold 12 such pages at most) (the same on the last of 2
  walks…)`;
- a header that states more pages than the file holds, one more than its chain has, fewer than it has, and none
  for a file of two; a hyperstack with channels, a movie with frames, a shaped TIFF, RGB, LZW, an error page in
  place of the file and a file cut short each raise the error described above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
