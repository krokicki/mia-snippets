# png-series-glob-i677

Reads a numbered series of grey PNG files at plain HTTP(S) URLs, one file per z plane, as one `zyx` array with
the stored values unchanged. For such files it presents what `image-tiles-glob-i403` presents (axes, shape,
dtype, values, access `plane`), and it reads them the way `tiff-series-glob-checked-i584` reads its TIFFs:

- **a step that fails in transit is tried 8 times over more than three minutes**, the directory index and each
  file's read alike, and an error that stays names the URL (`image-tiles-glob-i403` gives up on the first);
- **every file is walked chunk by chunk before it is decoded**, so a file that arrives shorter than it says it
  is raises `ShortFile` with its URL, the size that came and the chunk that does not fit, instead of the
  decoder's `PngError: png_read_data_fn input stream too small`;
- **files are ordered by the numbers in their names** and `count` fixes how many there must be, as for the raw
  series the masks pair with.

It was written for the ten mask folders of EMPIAR-13356 on `ftp.ebi.ac.uk` (597 PNGs of 20000x20000 each, 0/255),
where a crop job ended with `ProxyError: 502 Bad Gateway`, and a `harness describe` pass over 12 planes a label
lost one label to `RemoteProtocolError: Server disconnected without sending a response.` and one to a file of
which 4096 bytes came.

## URLs and order

Each URL is a plain file URL or a glob over an HTTP directory index, `<dir url>/::<glob>` (`fnmatch` syntax,
resolved by `io.expand`; a directory glob lists one folder and does not descend into sub-folders, so a series
kept in several folders is one URL per folder).

- The files of one glob are ordered by the numbers in their names, compared as numbers (`mask_2.png` before
  `mask_10.png`), not by plain name order.
- The URLs are concatenated **in binding order**. z index = position in that list, not the file's number, so a
  missing number is not a hole: the planes after it move up by one.
- Order check: the last run of digits in each file name is its number, and the numbers must increase along the
  whole list. A folder out of place, a file without a number or a file named twice fails at open.
- Write the glob so that it matches only the planes; every match becomes a plane. One file alone is a `yx`
  array.

A label series pairs with its raw by position. The raw's reader (`tiff-series-glob-checked-i584`) orders its
files the same way, so two folders that hold the same numbers pair plane for plane; the snippet cannot check
that across arrays, so the binding's `reasons` say why they pair, and `count` on both makes a folder with another
number of files fail at open.

## `params.count`

Optional: the number of files (z planes) the URLs must stand for. Take it from a complete listing: `harness list
'<dir url>/::<glob>'`, which prints the files the glob stands for, or the count of the raw series the array
pairs with. Open fails on another number, before any file is read, and says how many files it found, the first
and last of them, and which numbers between the lowest and the highest no file carries:

```
ValueError: the urls stand for 595 files (https://…/mask_000.png ... https://…/mask_596.png), params.count says
597; no file carries 2 of the numbers from 0 to 596: 12, 300
```

Set it whenever the series pairs with another, so that a changed listing cannot shift z silently, and say where
the number comes from in the binding's `reasons`. Without it the count is whatever the globs match. It is the
snippet's only param, and nothing about a file has to be known to choose it.

## The files

Each file must be a PNG of colour type 0 (grey) and bit depth 8 or 16, of the first file's size and bit depth.
The array is `uint8` or `uint16`, and the values are the stored ones: a 0/255 mask stays 0/255, class ids stay
class ids. Interlaced (Adam7) files are decoded like the others. What is refused, with the URL and what the
file is:

- a palette PNG and a grey PNG of bit depth 1, 2 or 4 (a decoder replaces the indices by colours and rescales
  the low depths to 0..255), RGB and files with alpha (`image-tiles-glob-i403` reads colour PNGs as a `c`
  axis): at open for the first file, at `read` for a later one;
- a grey file with a `tRNS` chunk, which the decoder turns into grey with alpha: at `read`;
- a file of another size or bit depth than the first: at `read`;
- a file that does not start as a PNG (an error page served as the file): `not a PNG: the file starts with …`.

**The check.** A file is read whole (they are one deflate stream each) and its bytes are walked from the
signature to the `IEND` chunk before the decoder sees them. Each chunk states its length and carries a CRC, so
the file itself says how long it is:

1. the 8-byte signature and the `IHDR` chunk (33 bytes);
2. every chunk: its length and type, its data and its CRC must lie inside the bytes that came;
3. the walk must end in an `IEND` chunk;
4. the bytes read must be as many as the handle states (`seek(0, 2)`: the size `io` took from the host).

The first of these that fails raises `ShortFile`:

```
ShortFile: https://ftp.ebi.ac.uk/empiar/world_availability/13356/data/humanliver_mito_mask/humanliver_mito_mask_074.png:
short file: 4096 bytes came, but its IDAT chunk (80000 data bytes) starts at byte 33 and ends at byte 80045; the
same on each of 3 reads. The host stated or sent a shorter file than this one is, or it was cut where it is
cached. A job keeps the size a host first states for a file, so the reads of one job see the same bytes: read it
in a new job, and compare the size with the directory listing's
```

It names the URL, the size that came, the chunk that was wanted, the byte it starts at and the byte it ends at
(`.url`, `.size`, `.what`, `.offset`, `.end`). Bytes that are all there and are not the file raise a
`ValueError` that names the URL at once: a chunk whose CRC is not the one it states, bytes that are no chunk
(zeros after a cut), a file without `IDAT`, and a pixel stream the decoder refuses although every CRC is right.

## Retries

The harness's client waits 60 s for an answer, and `io` asks each request up to 4 times (1, 4 and 16 s apart).
On top of that, each step of this snippet that makes requests (the expansion of one glob URL; one file's size
request and read) is tried again after 2, 4, 8, 16, 32, 64 and 64 s, 8 tries in all, when it fails with

- one of the client's transport errors: a timeout, a connection dropped or cut inside a body,
  `RemoteProtocolError` (the server disconnected without an answer), and the `ProxyError` a proxy raises when it
  answers `502 Bad Gateway` for the host;
- an HTTP 5xx, 429 or 408 status;
- the plain `OSError` that `io` raises for a body of another length than the file's size (4096 bytes of
  841,842).

The errors are told by class name, as a snippet may not import the client. A step that fails on its 8th try
raises `TransitFailure` with the URL, the last error and the time spent:

```
TransitFailure: https://…/humanliver_cellboundary_mask/::*.png: ProxyError: 502 Bad Gateway (still failing on try 8, 358 s after the first)
```

`BudgetExceeded`, `HostNotAllowed`, `MemoryError`, a 404 and every error about a file's content are raised at
once. Bytes of a failed attempt are not charged by `io`; blocks already in the job's cache are not asked for
again.

A `ShortFile` is read again as well, 3 reads in all, 2 and 4 s apart, and the error then says so. **What that
can do is limited by `io`**: within one job `io` asks a file's size once and keeps it, keeps the blocks it has
read and keeps a file it staged, so a read in the same job sees the same bytes again. The reads are therefore
few; they help where `io` answers anew, and what a job can rely on is the error, which names the file. The
snippet does not go around `io` (another spelling of the URL would be a new file to it) to ask the host again.

## Two copies of one file on the host

`humanliver_mito_mask_074.png` is not cut in transit. `ftp.ebi.ac.uk` answers for it from two copies under the
one URL, with the same `Last-Modified`:

| answers (13 HEAD requests, 2026-12-15) | `Content-Length` | `ETag` |
|---|---|---|
| 10 | 841842 | `"cd872-64d220d157200"` |
| 3 | 4096 | `"1000-64d220d157200"` |

The directory index showed 822K for the file in each of 10 fetches. A job's first size request decides what the
job sees:

- **the whole copy's size, then a body from the short copy**: `io` finds 4096 bytes where it expects 841,842
  and asks again (4 tries), and the snippet asks again after that (8 tries): the plane is read;
- **the short copy's size**: `io` asks for bytes 0-4095 and gets them from either copy, a complete answer to the
  request it made. The snippet finds that the `IDAT` chunk does not fit in them and raises the `ShortFile` shown
  above. Nothing a snippet may do reads the plane in that job; the next job, whose size request is answered by
  the whole copy, reads it.

Measured through the harness's `IO`: 2 of 10 fresh jobs were given 4096 bytes as this file's size. Whether other
files of the entry have such a copy is not known: the listing does not show it, and the other planes read here
(below) came whole. A job that fails on this file is right to fail, and its error says which file to ask the
host's keepers about.

## Access

`open_array` reads the directory indexes (one HEAD and one GET per glob URL) and the first 33 bytes of the first
file: its `IHDR` gives the plane's size and bit depth. `io` reads in blocks of 1 MiB, which is the whole of a file
smaller than that. No pixel is decoded, and no other file is asked for.
`read` reads the file of each plane it is asked for (one HEAD per file the first time, then range requests
through `io`'s 1 MiB blocks), checks it, decodes it with `imagecodecs.png_decode` and returns the region as an
array of its own, so that a 256x256 box does not keep a 400 MB plane alive. Nothing decoded is kept between
reads.

`access` is `plane`: a PNG is one deflate stream whose rows depend on the rows above them, so any region of a
plane costs its whole file, and the harness asks once per plane. A 20000x20000 8-bit plane is 400 MB decoded. A
server that gives no size or ignores Range raises `NeedsFetch` and the file is staged whole with `io.fetch`.

**dtype:** `uint8` or `uint16`, by the first file's bit depth. **Voxel size:** `None`; a `pHYs` chunk describes
print size, and one array is many files. Take it from the record.

## Known limits

- A file that the host states short stays short for the job: see above. Only the error is certain.
- The check sees a file that is cut or whose chunks are damaged (every chunk has a CRC, and the pixel stream
  its own checksum, which the decoder verifies). It does not see a whole, valid PNG that is the wrong file.
- Each plane is read and decoded whole, whatever region is asked for; a series of large files costs a file per
  plane touched.
- The numbers must increase over the whole series; a gap in the numbering is accepted without notice (z is the
  position) unless `count` is set, which checks the number of files, not which numbers they carry.
- The listing is read once, at open. This host's index pages have differed between fetches for other entries
  (`image-tiles-glob-i403`'s README); `count` is what notices it. A file that disappears afterwards is an HTTP
  404 from `io` at `read`.
- A host that is down for longer than the retries last still fails the job, after about 6 minutes for an error
  that comes at once and longer for timeouts (each try of `io` waits up to 60 s).
- Grey PNGs only: no colour, no palette, no alpha, no bit depth under 8. Only HTTP directory indexes and plain
  URLs were tested; a `<zip>::<glob>` URL expands through the same `io.expand` call but has not been tried.

## Example

`examples/empiar-13356-human-liver-vem.yaml`: EMPIAR-13356, serial block-face SEM of human liver. The raw,
`humanliver_raw_images/humanliver_raw_000.tif` … `_596.tif`, is read by `tiff-series-glob-checked-i584`; the ten
`humanliver_<class>_mask/` folders, each `humanliver_<class>_mask_000.png` … `_596.png`, are read by this snippet
as ten binary labels, `zyx` 597x20000x20000 `uint8` with the values 0 and 255, `count: 597` each. The files are
8-bit grey and not interlaced; the three read as files here are 0.58 to 0.86 MB, an `IHDR`, 8 to 11 `IDAT`
chunks of 80,000 bytes and an `IEND`.

Tested against `ftp.ebi.ac.uk` on 2026-12-15 (imagecodecs 2026.10.10), through a proxy that answered some
requests with `502 Bad Gateway`:

- `harness smoke` on the example binding: ok, no errors, raw and ten labels (597, 20000, 20000), 8,953,664
  bytes in 1 min 29 s (warnings: the record names no dtype).
- `harness describe --binding … --planes 12` (z 24, 74, …, 572 of every label, the pass that lost two labels
  with `image-tiles-glob-i403`): ok, no errors, all 120 label planes read, 131,377,202 bytes in 14 min 20 s.
  Content in cell_boundary (10 planes, up to 0.55 of the central 1024x1024 nonzero), er (2), hepatocyte (2, up
  to 0.43) and mitochondria (3, z 74 among them), one id wherever a plane is not empty; nothing on the 12 planes
  of bile_duct, cholangiocyte, endothelial_cell, nucleus, portal_vein and sinusoid.
- **The issue's test, in six fresh jobs** through the loader and the harness's `IO`: the raw is opened
  (`tiff-series-glob-checked-i584`, (597, 20000, 20000) `uint16`), then the cell-boundary label, whose shape is
  the raw's, and its plane z 300 is read whole and as a 256x256 box; then mitochondria z 24
  (`humanliver_mito_mask_024.png`) and after it z 74 (`humanliver_mito_mask_074.png`), and a stepped, reversed
  selection over both. Every plane read is identical to `imagecodecs`' decode of the file fetched by `curl`
  (values 0 and 255; 5.5 % to 6.6 % nonzero). In five jobs z 74 read whole; in one the host stated 4096 bytes
  for it and the read raised the `ShortFile` quoted above after its 3 reads, z 24 having read before it.
- The dropped requests of these runs (502 from the proxy, empty replies) were all recovered by `io`'s own four
  tries, so the snippet's further tries were exercised on the range server only (below).

How the rest was tested (the tests are not part of the pull request, which may add one snippet directory only):
29 tests through the real loader and `IO` over the harness's range server.

- **The issue's case.** Three mask files in a folder, the middle one served as its first 4096 bytes (the size
  the server states for it): plane 0 reads, plane 1 raises the `ShortFile` above (URL, 4096 bytes, the `IDAT`
  chunk and its end, "the same on each of 3 reads", one GET of the file), and plane 2 reads after it. A second
  job reads the file whole once the server states its size.
- **Every kind of cut**: no bytes, inside the signature, inside `IHDR`, inside a chunk's length and type, inside
  an `IDAT` chunk, before `IEND`, one byte before the end; a short first file fails the open by name.
- **Transit**: each of `ProxyError`, `RemoteProtocolError`, a read timeout, a connect error, HTTP 502, 503, 429
  and 408 and `io`'s `OSError` for a body of the wrong length, raised at a plane's read, and seven of them in a
  row at the glob expansion and at the first file's open, is waited out and the plane equals the file; 8
  failures in a row raise
  `TransitFailure` with the URL (glob URL or file URL) and the last error after waits of 2, 4, 8, 16, 32, 64 and
  64 s. Over the real `io`: 6 bodies cut in half and 11 answers of 503 and 429 in a row, which `io`'s own 4 tries
  do not outlast, and the plane is read. A 404, a 403, `BudgetExceeded` (also from the real cap), a missing
  local file and `MemoryError` are raised at once.
- **A label plane after the raw**: `tiff-series-glob-checked-i584` opens an LZW TIFF series, then this snippet
  opens the mask folder while the host disconnects (expansion once, the first file twice) and reads a box of a
  plane through two more failures; both arrays have one shape and their boxes equal the files.
- **The array**: number order (`mask_1`, `_2`, `_10`, `_100`), boxes, stepped and reversed selections, integer
  indexes, an empty z range, a box that is no view of its plane, 16-bit files, a single file (`yx`), plain URLs,
  two folders in binding order, an interlaced file, a server without Range (staged whole); `open_array` asks
  for no file but the first.
- **Refusals**: RGB, grey with alpha, palette, 1-bit, a grey file with `tRNS`, an HTML page, a first chunk that
  is not `IHDR`, a later file of another size or bit depth, a flipped byte in an `IDAT` chunk (CRC), zeros after
  a cut, a pixel stream that is too short with every CRC right, a file without `IDAT`; `count` of another
  number (with the numbers no file carries), and a `count` that is no positive integer.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
