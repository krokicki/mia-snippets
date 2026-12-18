# tiff-shaped-pages-i676

Reads one plain multi-page TIFF at an HTTP(S) URL that tifffile wrote with a shaped description
(`{"shape": [600, 860, 2020]}`): every page is one z plane, in file order, and the array is `zyx` in the file's
own dtype.

It was written for S-BIAD4303 on `ftp.ebi.ac.uk`: 79 uncompressed float32 crops of 4 to 50 GB and 99 deflate
masks of 37 to 338 MB (18.7 GB together), on a host that answered `502 Bad Gateway` and cut connections about
once per GB. The existing readers read each file correctly and failed on the whole dataset:

| | `tiff-zip-member-i566` | `tiff-pages-staged-i383` | this snippet |
|---|---|---|---|
| open of a crop | first IFD, then the IFDs at the end | the whole file (4-50 GB) | first IFD |
| open of a mask | every IFD by range: nearly the whole file, a request per MiB (118 s for 92 MB) | the whole file | first IFD |
| read of a mask | by range | from the staged copy | stages the file, then from the copy |
| a request that fails in transit | `io`'s 4 tries | `io`'s 4 tries | `io`'s 4 tries, 8 times over three minutes |

## What it does

**Open** costs the first IFD and the description (one HEAD and the file's first 1 MiB block), for a crop and a
mask alike:

- z is the first number of the shape the description states; y, x and the dtype are page 0's;
- no other IFD is read and nothing is staged, so a binding of 178 arrays opens with 178 small requests.

**The first read** decides by how page 0 is stored:

- **raw pages** (no compression, no predictor: the crops, classic TIFF or BigTIFF) are read **by range**, only
  the rows asked for, from each page's own strip table. The file is never staged. `access` is `chunk`;
- **compressed pages** (the masks: `ADOBE_DEFLATE`, 4 rows a strip, an IFD per page lying between the
  compressed pages) are **staged whole** with `io.fetch`, in 8 MiB pieces, four at a time, and read from the
  local copy; only the strips a read covers are decoded. `access` is `file`. A second read, and a later job
  with the same dataset cache, finds the copy.

**The page count** is then checked against the z the description states, and a file with another number of
pages raises an error with both. A staged file's IFDs are walked on disk. A file read by range is counted when
its IFDs lie together behind the planes, as tifffile writes an uncompressed stack (one IFD, the planes, then
the other IFDs: 106,622 bytes at the end of a 4.17 GB crop), so that the walk costs the end of the file. Every
page that is read must have page 0's shape and dtype.

**Requests that fail in transit are tried again**: the size request, every range read (inside tifffile's
parsing of an IFD too, through a handle that retries each read) and the staging of a whole file. See Retries.

## Params

None. The file says everything the snippet needs:

- **z** comes from the shaped description, not from a param and not from a count of the pages at open;
- **the pages are the z planes**. tifffile names the first axis of such a file `Q` (unknown); that it is z is
  the binding's statement, made by choosing this snippet, and its `reasons` say where it comes from (here the
  record's arrays and the BioStudies attributes `Image Size (PIX)_Z/Y/X`);
- **dtype** is the file's own, in native byte order: float32 for the crops, int64 or uint32 for the masks (both
  occur in S-BIAD4303), with the values as stored.

A file the snippet does not read raises at open and says what the file holds instead:

- no shaped description (an ImageJ or OME description, or none): the error quotes the description, page 0's
  shape, dtype and compression and the software tag, and names `tiff-pages-staged-i383` (staged, pages counted)
  and `tiff-zip-member-i566` (by range) for such a file;
- a stated shape that is not `[z, y, x]` or `[y, x]` with page 0 as its plane (channels, samples, time), or a
  description whose `axes` say that the first axis is not z: the error gives the stated shape and axes;
- pages with samples (RGB), or an Orientation tag other than top-left.

None of this needs `harness describe`: `harness smoke` on a binding that names the snippet prints the error.

**Voxel size:** `None`. A shaped description states none, and the resolution tags (1/1 here) describe print
size. Take it from the record.

## Retries

The harness's client waits 60 s for an answer, and `io` asks each request up to 4 times (1, 4 and 16 s apart).
On top of that, each step of this snippet that makes requests is tried again after 2, 4, 8, 16, 32, 64 and
64 s, 8 tries in all, when it fails with

- one of the client's transport errors: a timeout, a connection dropped or cut inside a body
  (`RemoteProtocolError`), and the `ProxyError` a proxy raises when it answers `502 Bad Gateway` for the host;
- an HTTP 5xx, 429 or 408 status;
- the plain `OSError` that `io` raises for a body of the wrong length.

The errors are told by class name, as a snippet may not import the client. The steps are `io.open` (the size
request), each read of the range handle (one run of 1 MiB blocks; the blocks `io` already holds are not asked
for again) and `io.fetch`. A step that fails on its 8th try raises `TransitFailure` with the URL, the last
error and the time spent:

```
TransitFailure: https://…/VILLI_SEGMENTATION/DAPHNE-61_167971-CROP_VILLI.tif: ProxyError: 502 Bad Gateway (still failing on try 8, 358 s after the first)
```

`BudgetExceeded`, `HostNotAllowed`, a 404 and every error about a file's content are raised at once.

**What a retry of staging costs.** `io.fetch` retries each 8 MiB piece on its own, and keeps nothing of a file
of which one piece failed all its tries. The snippet's next try therefore asks for the whole file again, and
the pieces that had arrived are charged to the job's byte cap a second time. With masks of at most 338 MB this
is the price of a file that the dataset cache then keeps; it is why the crops are never staged.

## Access and cost

- `open_array`: one HEAD and 1 MiB per array. Nothing else.
- first read of a crop: the block of the second IFD and the IFDs at the end of the file (1 to 2 MiB), then the
  rows asked for: a 256×256 patch of a 2010×1610×2010 crop is 256 rows of 8,040 bytes, 2 to 3 blocks.
  Later reads cost their rows. Rows that follow each other in the file are one read, whatever the strip size.
- first read of a mask: the whole file, once. Later reads cost no bytes.
- a whole label plane (the crop job reads one to place a crop on an annotation) is decoded strip by strip from
  the local copy: 13.9 MB of int64 for 860×2020.

## Known limits

- **A compressed file is staged whole, whatever its size.** That is right for masks of a few hundred MB and
  wrong for a compressed stack of many GB; such a file needs a reader that walks its IFDs.
- **A raw file whose IFDs lie between its planes** (pages written one by one) is read by range too, but page k
  is found by walking the IFDs before it, a request for each block that holds one, and its pages are not
  counted: a page the description states and the file lacks raises when it is read. No file of S-BIAD4303 is
  laid out so; tested on local files only.
- **The description is believed for z.** A file whose description states the wrong z fails at its first read,
  not at open, since open does not count pages.
- A host that gives no size or ignores Range raises `NeedsFetch` at open, and the file is then staged whole at
  open, crop or not (`access` `file`). Tested on local files only.
- No zip members (`io.open` and `io.fetch` take them, but none was tried), no channels, colour, time points,
  tiles read by range, pyramid levels or voxel size.
- Nothing checks content: `io` checks the length of every body, and these files carry no checksum.
- A host that is down for longer than the retries last still fails the job, after about 6 minutes for an error
  that comes at once and longer for timeouts.

## Example

`examples/s-biad4303-placenta-synchrotron-microct-villous-tree.yaml`: six of the 79 volumes of S-BIAD4303
(synchrotron micro-CT of human placenta, 0.81 µm voxels): the volume the match's draft passed smoke with, and
the five the debugging agent's probe failed on with the earlier snippets, in its order. Each raw is
`CROP/<stem>-CROP.tif`; each has its `VILLI_SEGMENTATION/<stem>-CROP_VILLI.tif` and the first three their
`VASCULATURE_SEGMENTATION/<stem>-CROP_VASCULATURE.tif`.

| stem | shape (zyx) | crop (float32, raw) | villi mask (deflate) | vasculature mask (deflate) |
|---|---|---|---|---|
| DAPHNE-72_167918 | 600×860×2020 | classic TIFF, 4.17 GB | int64, 72.6 MB | int64, 30.3 MB |
| DAPHNE-61_167971 | 2010×1610×2010 | BigTIFF, 26 GB | int64, 320.9 MB | int64, 126.2 MB |
| DAPHNE-99_180532 | 2010×1610×2010 | BigTIFF, 26 GB | uint32, 191.9 MB | int64, 158.4 MB |
| DAPHNE-122_185121 | 2010×1610×2010 | BigTIFF, 26 GB | int64, 330.9 MB | |
| DAPHNE-84_169102 | 2010×1610×2010 | BigTIFF, 26 GB | int64, 338.1 MB | |
| DAPHNE-72_167916 | 1800×580×1500 | BigTIFF, 6.3 GB | uint32, 37.3 MB | |

Tested against `ftp.ebi.ac.uk` when this was written (2026-12-15), while it dropped, cut or refused about one
request in five:

- `harness smoke` on the example binding: ok, the six raws and nine labels with the shapes above, 119,892,923
  bytes: 15 MiB for the 15 opens, the two masks of raw 0 staged (102.9 MB) and a patch of its crop. Warnings
  `label 4` and `label 8: dtype uint32 is not the record's ['int64']`, the two uint32 masks.
- The issue's probe, in one job and in its order: DAPHNE-72_167918 with its two masks, then the five crops, their
  five villi masks and the vasculature masks of the first two; from each array a 256×256 patch of its middle
  plane and a 64×64 box of its last two planes. ok, 15 arrays, 2,268,996,557 bytes in 548 s.
  - Each open cost 1,048,576 bytes. A crop cost 6.5 to 6.8 MB in all (the first patch 3.4 to 4.7 MB with the
    IFDs at the end of the file) and none was staged; a mask cost its own size once, but for the two below.
  - The crop patches of DAPHNE-72_167918 and DAPHNE-61_167971 are equal to the bytes at the offset that page's
    own IFD gives. Every mask has its crop's shape, and its middle plane and the box of its last planes are
    equal to tifffile's decode of the staged file, whose page count is the stated z. The masks hold 0 and 1.
  - Four steps failed all four tries of `io` and were got by the snippet's retry: `ProxyError: 502 Bad
    Gateway` in a range read of a crop (DAPHNE-84_169102) and twice while the 158.4 MB mask was being staged,
    and `RemoteProtocolError: Server disconnected without sending a response` while the 320.9 MB mask was.
    Those two masks were asked for whole again and cost 458.5 MB and 633.5 MB: the nine masks are
    1,606,694,357 bytes and cost 2,219,327,635 (see Retries).
- `harness crop --n 4` on the example binding, as the mia-data worker runs it: 4 crops made, none rejected,
  1,161,277,141 bytes in 3 minutes, two of them placed on an annotation found on a whole label plane.
  `harness verify` finds each crop's PNGs, box and labels in order; its one error is `crop.json has no
  licence`, which the record block of the issue does not carry. In `harness preview`'s overlay the villi
  outline follows the tissue boundary of the crop it is drawn on.
- On local files written by tifffile, behind an `io` that fails every second to fourth call: raw stacks
  (classic, BigTIFF, big-endian, 5 rows a strip, pages written one by one), deflate masks (int64, uint32), a
  single page, a host without Range; boxes, single rows and columns, stepped and reversed selections all equal
  to the array written. A read of 4 rows of a 42 MB stack asked for 15 kB. A description that states more
  planes than the file has, a file without a shaped description, an ImageJ file, RGB pages, a 4-D shape, a
  stated `CYX`, an error page in place of the file and a host that stays down each raise the error described
  above; a 404 is not tried again.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
