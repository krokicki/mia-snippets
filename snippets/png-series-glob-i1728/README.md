# png-series-glob-i1728

Reads a numbered series of grey PNG files at plain HTTP(S) URLs, one file per z plane, as one `zyx` array with
the stored values unchanged. It supersedes `png-series-glob-i677` and presents exactly what that presents (axes,
shape, dtype, values, access `plane`, the param `count`), read the same way:

- **a step that fails in transit is tried 8 times over more than three minutes**, the directory index and each
  file's read alike, and an error that stays names the URL;
- **every file is walked chunk by chunk before it is decoded**, to its `IEND` and with every chunk's CRC;
- **files are ordered by the numbers in their names** and `count` fixes how many there must be.

What it adds: **it reads a plane whose file the host stated short.** `ftp.ebi.ac.uk` keeps, beside some mask
files of EMPIAR-13356, a copy cut at 4096 bytes, and answers a size request from either copy. `io` asks a file's
size once per job and keeps it, so a job that heard 4096 gets 4096 bytes from every read of that URL, and
`png-series-glob-i677` raised `ShortFile` (stage job 156913628, after 5.8 h, on
`humanliver_portalvein_mask_515.png`). This snippet asks for such a file again, in a way `io` answers anew, up
to 8 asks over three minutes, and raises `ShortFile` only for a file that is short on every one of them.

## A file that comes short is asked for again

A file is short when its bytes end before something the file itself announces: a chunk whose length reaches
past the end (`4096 bytes came, but its IDAT chunk (80000 data bytes) starts at byte 33 and ends at byte 80045`),
or no `IEND` at the end. The bytes that came are then as many as the size `io` holds for the URL, so it is the
size statement that is wrong, and reading the same URL again cannot help:

- `io.open`, `io.fetch` and `io.read_many` all take a file's size from the one answer `io` keeps per URL for
  the job (its validators); none of them asks again;
- `io` keeps that answer **by the URL's text**. Another spelling of the URL is a file it has not met: it sends a
  new size request and keeps nothing of the earlier answer (blocks and staged files are kept under the URL and
  its validators).

So ask number n of a file (n = 2 … 8) goes to `<url>#ask=<n>`. A fragment is not part of an HTTP request: the
client does not send it, and the host receives the very request it received the first time, for the same path.
Nothing depends on a host ignoring a query string. Measured on `ftp.ebi.ac.uk`: `…_515.png`, `…_515.png#ask=2`
and `…_515.png#ask=3` each cost one size request in one job and gave the same 442,227 bytes.

The asks are 2, 4, 8, 16, 32, 64 and 64 s apart (190 s in all): whether the host's answers to requests close
together are independent is not known (it stated 4096 on 2 of 9 and 3 of 13 size requests on two days, and on
none of 136 on a third), so the asks are spread over minutes. Each ask is a whole step of its own: a size
request and a read, with the 8 transit tries below, and then **the same check as the first** - every chunk to
`IEND`, every CRC, as many bytes as the handle states - before anything is decoded. An answer that is short
again is the next ask; an answer that is whole and damaged (a CRC, bytes that are no chunk) is a `ValueError` at
once. A wrong-size answer is never taken for the plane. The snippet remembers which ask gave a file whole, so a
second read of that plane goes straight there and costs no request.

What `io` promises stays as it is: every ask's bytes are counted against the job's byte cap (a short ask costs
the 4096 bytes that came), every request's host is checked, and `io` records the validators the host gave for
each spelling, so a job's record shows `…_515.png` with size 4096 and `…_515.png#ask=2` with the whole file's
size and ETag. In a writable dataset cache `files.json` gets a row for each spelling that was asked.

A file that is short on all 8 asks raises `ShortFile`:

```
ShortFile: https://…/humanliver_portalvein_mask/humanliver_portalvein_mask_515.png: short file: 4096 bytes came,
but its IDAT chunk (80000 data bytes) starts at byte 33 and ends at byte 80045; the host was asked for the file 8
times over 190 s, its size anew each time (as https://…_515.png#ask=2 ... https://…_515.png#ask=8), and 4096
bytes came each time. The file is cut on the host, or where it is cached: compare the size with the directory
listing's
```

It names the URL, the size that came, the chunk that was wanted, the byte it starts at and the byte it ends at,
and the bytes of each ask (`.url`, `.size`, `.what`, `.offset`, `.end`, `.sizes`).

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
snippet's only param, and nothing about a file has to be known to choose it: the snippet reads each file's
`IHDR` itself and says what a file is when it does not read it.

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

Bytes that end before one of these are short, and the file is asked for again (above). Bytes that are all
there and are not the file raise a `ValueError` that names the URL at once: a chunk whose CRC is not the one it
states, bytes that are no chunk (zeros after a cut), a file without `IDAT`, and a pixel stream the decoder
refuses although every CRC is right.

## Retries in transit

The harness's client waits 60 s for an answer, and `io` tries each request several times itself. On top of
that, each step of this snippet that makes requests (the expansion of one glob URL; one ask of a file: its size
request and read) is tried again after 2, 4, 8, 16, 32, 64 and 64 s, 8 tries in all, when it fails with

- one of the client's transport errors: a timeout, a connection dropped or cut inside a body,
  `RemoteProtocolError` (the server disconnected without an answer), and the `ProxyError` a proxy raises when it
  answers `502 Bad Gateway` for the host;
- an HTTP 5xx, 429 or 408 status;
- the plain `OSError` that `io` raises for a body of another length than the file's size (the whole size was
  stated and the body came from the 4096-byte copy: 4096 bytes of 841,842).

The errors are told by class name, as a snippet may not import the client. A step that fails on its 8th try
raises `TransitFailure` with the URL, the last error and the time spent:

```
TransitFailure: https://…/humanliver_cellboundary_mask/::*.png: ProxyError: 502 Bad Gateway (still failing on try 8, 358 s after the first)
```

`BudgetExceeded`, `HostNotAllowed`, `MemoryError`, a 404 and every error about a file's content are raised at
once. Bytes of a failed attempt are not charged by `io`; blocks already in the job's cache are not asked for
again.

## Access

`open_array` reads the directory indexes (one HEAD and one GET per glob URL) and the first 33 bytes of the first
file: its `IHDR` gives the plane's size and bit depth. `io` reads in blocks of 1 MiB, which is the whole of a file
smaller than that. No pixel is decoded, and no other file is asked for. (A first file stated shorter than 33
bytes is asked again there; one stated 4096 bytes opens, and is asked again when its plane is read.)
`read` reads the file of each plane it is asked for (one HEAD per file the first time, then range requests
through `io`'s 1 MiB blocks), checks it, decodes it with `imagecodecs.png_decode` and returns the region as an
array of its own, so that a 256x256 box does not keep a 400 MB plane alive. Nothing decoded is kept between
reads.

`access` is `plane`: a PNG is one deflate stream whose rows depend on the rows above them, so any region of a
plane costs its whole file, and the harness asks once per plane. A 20000x20000 8-bit plane is 400 MB decoded. A
server that gives no size or ignores Range raises `NeedsFetch` and the file is staged whole with `io.fetch`; a
file staged short is asked for again like any other.

**dtype:** `uint8` or `uint16`, by the first file's bit depth. **Voxel size:** `None`; a `pHYs` chunk describes
print size, and one array is many files. Take it from the record.

## Known limits

- A file that is cut on the host itself, or stated short on 8 asks over three minutes, fails the job with
  `ShortFile`, about 3.5 minutes after its first read.
- **A job without the host cannot ask again.** A job that reads from the dataset cache what an earlier job
  fetched (`harness fetch`, which takes each file as `io` gets it and knows no format) holds a 4096-byte file
  where the host stated 4096 to the fetch. `io` refuses the request of the second ask (`HostNotAllowed`), and
  the snippet raises `ShortFile` for the file, saying `this job may not ask the host again`: the file has to be
  fetched again by a job with the host.
- The second ask rests on two things about `io` that its interface does not state: that it keeps what it knows
  of a file by the URL's text, and that its client sends no fragment. A harness that kept files by another key
  would give every ask the same bytes, and the file would raise `ShortFile` after 8 asks, as with
  `png-series-glob-i677`: nothing wrong is read either way.
- A `<zip>::<member>` URL is not asked again (a member's size is the zip directory's); a short member raises
  `ShortFile` at once. Only HTTP directory indexes and plain URLs were tested.
- The check sees a file that is cut or whose chunks are damaged (every chunk has a CRC, and the pixel stream
  its own checksum, which the decoder verifies). It does not see a whole, valid PNG that is the wrong file.
- Each plane is read and decoded whole, whatever region is asked for; a series of large files costs a file per
  plane touched.
- The numbers must increase over the whole series; a gap in the numbering is accepted without notice (z is the
  position) unless `count` is set, which checks the number of files, not which numbers they carry.
- The listing is read once, at open. `count` is what notices a listing that changed. A file that disappears
  afterwards is an HTTP 404 from `io` at `read`.
- A host that is down for longer than the retries last still fails the job, after about 6 minutes for an error
  that comes at once and longer for timeouts.
- Grey PNGs only: no colour, no palette, no alpha, no bit depth under 8.

## Example

`examples/empiar-13356-human-liver-vem.yaml`: EMPIAR-13356, serial block-face SEM of human liver. The raw,
`humanliver_raw_images/humanliver_raw_000.tif` … `_596.tif`, is read by `tiff-series-glob-checked-i584`; the ten
`humanliver_<class>_mask/` folders, each `humanliver_<class>_mask_000.png` … `_596.png`, are read by this snippet
as ten binary labels, `zyx` 597x20000x20000 `uint8` with the values 0 and 255, `count: 597` each.

Tested against `ftp.ebi.ac.uk` on 2026-12-21 (imagecodecs 2026.10.10), through a proxy that answered about one
request in five with `502 Bad Gateway`:

- `harness smoke` on the example binding: ok, no errors, raw and ten labels (597, 20000, 20000), 8,953,664
  bytes in 45 s (warnings: the record names no dtype).
- **The issue's real read, in 20 fresh workspaces one at a time.** Raw `humanliver_raw_514.tif` + `_515.tif`
  (`tiff-series-glob-checked-i584`, count 2) with the label `humanliver_portalvein_mask_514.png` + `_515.png`
  (count 2), `harness describe --binding … --planes 2`, ten times, with `harness describe <mask_515 url>` before
  each; the same ten times for `humanliver_mito_mask_073.png` + `_074.png` with raw 073 + 074. All 20 runs: ok,
  no errors, both label planes read (portal vein: nothing in the central 1024x1024 of either plane;
  mitochondria: 0.051 and 0.045 of it nonzero, one id).
- **The same two labels in 80 further fresh jobs** through the loader and the harness's `IO` (40 each, both
  whole planes read): every job gave the same planes, values 0 and 255 (portal vein z 514, 515: 38,455,320 and
  38,300,568 pixels of 255; mitochondria z 73, 74: 22,076,796 and 22,014,876).
- **The host stated the whole size on every one of these requests** (442,227 for `…portalvein_mask_515.png`,
  841,842 for `…mito_mask_074.png`: 20 of 20 `harness describe`, 100 of 100 jobs, 16 of 16 plain HEAD requests
  that were answered; known from `io`'s record of the answers in the 80 jobs, and in the binding runs from the
  bytes fetched, the same in all ten of each: a short ask costs 4096 more). The 4096-byte answer was not met on this day, so **no run against the real host has
  shown the second ask at work**; these runs show that the snippet reads what `png-series-glob-i677` reads. What
  was shown on the real host is the route: the three spellings of one URL, each asked its size anew, the same
  bytes each.

The case itself was tested on a mock host that keeps two copies of a file under one URL, the whole one and one
cut at 4096 bytes, with the host's answers (sizes, ETags `"1000-…"`, one `Last-Modified`), through the real
loader and `IO`. The tests are not part of the pull request, which may add one snippet directory only: 43 tests.

- **The failed stage job's file.** `humanliver_portalvein_mask_514.png` and `_515.png` as the host has them
  (443,089 and 442,227 bytes), `_515` stated 4096 on the first size request. `png-series-glob-i677` raises the
  job's error (`4096 bytes came, but its IDAT chunk (80000 data bytes) starts at byte 33 and ends at byte 80045;
  the same on each of 3 reads`). This snippet reads the plane after one wait of 2 s and a second size request;
  the plane and a 256x256 box of it equal `imagecodecs`' decode of the whole file.
- **The issue's test (a).** A size of 4096 on the first size request and the whole size afterwards: the plane
  reads, the host was asked for the same path each time, `io` holds both answers, and a second read of the plane
  makes no request. The whole size stated and bodies of 4096 bytes (2, which `io`'s own tries outlast, and 9,
  which they do not): the plane reads on one size request. A file really cut, short on every ask: `ShortFile`
  with the URL after 8 asks and waits of 2, 4, 8, 16, 32, 64 and 64 s, 8 size requests, and the planes after it
  read.
- **More of the same**: short on 7 asks and whole on the 8th; short copies of differing length (the error lists
  each); every kind of cut (no bytes, inside the signature, inside `IHDR`, inside a chunk's length and type,
  inside an `IDAT` chunk, before `IEND`, one byte before the end) is asked again and read; a first file cut
  inside its `IHDR` is asked again at open, and one cut for good fails the open by name; a second ask whose
  answer is whole with a flipped byte raises the CRC's `ValueError` and is not read; a second ask dropped three
  times in transit is tried again and read; a job without the host, over a cache that holds the short copy,
  raises `ShortFile` saying it may not ask again.
- **The same array as `png-series-glob-i677`**, both opened on one folder of 8-bit and of 16-bit files named
  out of text order: axes, shape, dtype, access and voxel size are equal, and so are whole planes, boxes,
  stepped and reversed selections, integer indexes and an empty z range. A single file (`yx`), plain URLs, two
  folders in binding order, an interlaced file; `open_array` asks for no file but the first.
- **Transit**: each of `ProxyError`, `RemoteProtocolError`, a read timeout, HTTP 502, 503, 429 and 408 and
  `io`'s `OSError` for a body of the wrong length, seven in a row at the glob expansion and at a plane's read, is
  waited out; 8 in a row raise `TransitFailure` with the URL. A 404, a 403, `BudgetExceeded` (also from the real
  cap), a missing local file, `MemoryError` and a host the job is not allowed are raised at once.
- **Refusals**, each named by URL and not asked again: RGB, grey with alpha, palette, 1-bit, a grey file with
  `tRNS`, an HTML page, a file of another size, a file without `IDAT`; a `count` of another number (with the
  numbers no file carries), and a `count` that is no positive integer.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
