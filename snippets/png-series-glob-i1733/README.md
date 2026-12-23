# png-series-glob-i1733

Reads a numbered series of grey PNG files at plain HTTP(S) URLs, one file per z plane, as one `zyx` array with
the stored values unchanged. It supersedes `png-series-glob-i1728` and presents exactly what that presents (axes,
shape, dtype, values, access `plane`, the param `count`), read the same way:

- **a step that fails in transit is tried 8 times over more than three minutes**, the directory index and each
  file's read alike, and an error that stays names the URL;
- **every file is walked chunk by chunk before it is decoded**, to its `IEND` and with every chunk's CRC;
- **files are ordered by the numbers in their names** and `count` fixes how many there must be;
- **a file that comes short is asked for again** under a spelling of its URL (`<url>#ask=<n>`) whose size `io`
  asks anew, and every answer is checked like the first.

It differs in one thing: **how long it goes on asking for a file the host states short.** `ftp.ebi.ac.uk` keeps,
beside some mask files of EMPIAR-13356, a copy cut at 4096 bytes, and states a file's size from one copy or the
other in stretches of minutes, not anew for each request. `png-series-glob-i1728` gave a file up after 8 asks,
which all fell into one stretch: stage job 156976792 failed after 5.9 h on `humanliver_cellboundary_mask_108.png`
(4096 bytes on each of 8 asks over 215 s), and the host stated the file whole (622,105 bytes) on 13 of 13 requests
in the ten minutes after. This snippet makes the same first 8 asks and then asks every one to five minutes until
the file comes whole. It raises `ShortFile` only when an ask sent `patience_s` seconds or more after the first
comes short as well: half an hour by default.

## A file that comes short is asked for again, until it comes whole

A file is short when its bytes end before something the file itself announces: a chunk whose length reaches
past the end (`4096 bytes came, but its IDAT chunk (80000 data bytes) starts at byte 33 and ends at byte 80045`),
or no `IEND` at the end. The bytes that came are then as many as the size `io` holds for the URL, so it is the
size statement that is wrong, and reading the same URL again cannot help:

- `io.open`, `io.fetch` and `io.read_many` all take a file's size from the one answer `io` keeps per URL for
  the job (its validators); none of them asks again;
- `io` keeps that answer **by the URL's text**. Another spelling of the URL is a file it has not met: it sends a
  new size request and keeps nothing of the earlier answer (blocks and staged files are kept under the URL and
  its validators).

So ask number n of a file (n = 2, 3, …) goes to `<url>#ask=<n>`. A fragment is not part of an HTTP request: the
client does not send it, and the host receives the very request it received the first time, for the same path.
Nothing depends on a host ignoring a query string.

**When the asks are made.** Seconds after the first ask, where every request is answered at once:

| asks | waits before them | sent at |
|---|---|---|
| 2 to 8, the quick ones (as `png-series-glob-i1728`) | 2, 4, 8, 16, 32, 64, 64 s | 2, 6, 14, 30, 62, 126, 190 s |
| 9 to 13 | 60, 120, 180, 240, 300 s | 250, 370, 550, 790, 1090 s |
| 14 and later | 300 s each | 1390, 1690, 1990 s, … |

The asks go on until one comes whole. An ask that comes short **and was sent `patience_s` seconds or more after
the first** is the last, and raises `ShortFile`; the first 8 asks are always made. With the default of 1800 s
that is the 16th ask, 1990 s (33 minutes) after the first: no file is given up within half an hour. The time is
measured on the clock, so what the requests themselves take (a transit retry can take minutes) counts toward the
patience. A file that is short for 10 minutes is read by the 12th ask, 790 s after the first.

Why these numbers: the one stretch that was measured lasted at least 215 s and had ended some minutes later; how
long a stretch can last is not known. The waits are therefore not fitted to it: the quick asks serve a host
that answers each request anew (which is how it looked on earlier days), the slow ones spread over half an hour
serve a stretch several times as long as the one seen, and `patience_s` lengthens that without a new snippet. An
ask costs the host one size request and one read of at most the 4096 bytes it serves, so asking for half an hour
is 16 small requests.

Each ask is a whole step of its own: a size request and a read, with the 8 transit tries below, and then **the
same check as the first** - every chunk to `IEND`, every CRC, as many bytes as the handle states - before
anything is decoded. An answer that is short again is the next ask; an answer that is whole and damaged (a CRC,
bytes that are no chunk) is a `ValueError` at once. A wrong-size answer is never taken for the plane. The snippet
remembers which ask gave a file whole, so a second read of that plane goes straight there and costs no request.

What `io` promises stays as it is: every ask's bytes are counted against the job's byte cap (a short ask costs
the 4096 bytes that came), every request's host is checked, and `io` records the validators the host gave for
each spelling, so a job's record shows `…_108.png` with size 4096 and `…_108.png#ask=12` with the whole file's
size and ETag. In a writable dataset cache `files.json` gets a row for each spelling that was asked.

A file that is short on every ask raises `ShortFile`:

```
ShortFile: https://…/humanliver_cellboundary_mask/humanliver_cellboundary_mask_108.png: short file: 4096 bytes
came, but its IDAT chunk (80000 data bytes) starts at byte 33 and ends at byte 80045; the host was asked for the
file 16 times over 1990 s (33 min), its size anew each time (as https://…_108.png#ask=2 ...
https://…_108.png#ask=16), and 4096 bytes came each time. The file is cut on the host, or where it is cached:
compare the size with the directory listing's
```

It names the URL, the size that came, the chunk that was wanted, the byte it starts at and the byte it ends at,
how many asks were made over how long, and the bytes of each ask: `4096 bytes came each time`, or, when they
differ, each ask's size in order with equal sizes in a row written once (`the bytes that came were, in order,
4096 (3 asks), 2048, 4096 (2 asks)`). The same is on the exception: `.url`, `.size`, `.what`, `.offset`, `.end`,
`.sizes` (one entry per ask) and `.seconds`.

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
the number comes from in the binding's `reasons`. Without it the count is whatever the globs match.

## `params.patience_s`

Optional: the seconds for which a file that comes short is asked for again before `ShortFile` is raised, 1800
when it is left out. **Leave it out** unless a job has failed with `ShortFile`. That error says how long the host
was asked (`asked for the file 16 times over 1990 s`); when the listing shows the file at its whole size, the
host was short for longer than the patience, and the next binding sets `patience_s` above what the error names,
for example `7200`, with the failed job in its `reasons`. Nothing about a file has to be known to choose it, and
no tool has to look at one: the snippet reads each file's chunks itself.

- A number of seconds, 0 or more. Any value under 190 changes nothing: the first 8 asks (190 s) are always made,
  so the snippet is never less patient than `png-series-glob-i1728`.
- The last ask is the first one sent `patience_s` seconds or more after the first, so the time to a `ShortFile`
  is `patience_s` and up to five minutes more (3600 gives 22 asks over 3790 s).
- It costs nothing on a file that comes whole. It is what a job waits before it fails on a file that is really
  cut on the host, once per job: the job ends there.

A value that is not such a number fails the open and says what is taken:

```
ValueError: params.patience_s must be a number of seconds, 0 or more: how long a file that the host states short
is asked for again before ShortFile is raised (1800 when it is left out; under 190 it changes nothing, as the
first 8 asks are always made), got '30 min'
```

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
again. These tries are those of `png-series-glob-i1728`, unchanged; `patience_s` does not lengthen them.

## Access

`open_array` reads the directory indexes (one HEAD and one GET per glob URL) and the first 33 bytes of the first
file: its `IHDR` gives the plane's size and bit depth. `io` reads in blocks of 1 MiB, which is the whole of a file
smaller than that. No pixel is decoded, and no other file is asked for. (A first file stated shorter than 33
bytes is asked again there, with the same patience; one stated 4096 bytes opens, and is asked again when its
plane is read.) `read` reads the file of each plane it is asked for (one HEAD per file the first time, then range
requests through `io`'s 1 MiB blocks), checks it, decodes it with `imagecodecs.png_decode` and returns the region
as an array of its own, so that a 256x256 box does not keep a 400 MB plane alive. Nothing decoded is kept between
reads.

`access` is `plane`: a PNG is one deflate stream whose rows depend on the rows above them, so any region of a
plane costs its whole file, and the harness asks once per plane. A 20000x20000 8-bit plane is 400 MB decoded. A
server that gives no size or ignores Range raises `NeedsFetch` and the file is staged whole with `io.fetch`; a
file staged short is asked for again like any other.

**dtype:** `uint8` or `uint16`, by the first file's bit depth. **Voxel size:** `None`; a `pHYs` chunk describes
print size, and one array is many files. Take it from the record.

## Known limits

- **A job waits while a file is short.** A read of a plane whose file the host states short returns when the
  file comes whole, minutes later; a file that is cut on the host itself, or stated short for longer than
  `patience_s`, fails the job with `ShortFile` after `patience_s` and up to five minutes more (33 minutes by
  default), where `png-series-glob-i1728` failed after 3.5 minutes. A job that has a time limit of its own must
  allow for that.
- **The patience covers a size stated short, not a body that comes short of a size stated whole.** That is a
  failure in transit (`io`'s `OSError`), and it keeps the tries it had: `io`'s own, 141 s of waits per request,
  inside each of this snippet's 8, which together outlast a stretch of about 20 minutes and then raise
  `TransitFailure`. Likewise a host that stated the whole size and then answers a range past byte 4096 with 416
  is the host's 4xx, raised at once after `io`'s one repeat; that can only meet a file of more than one request
  (over 8 MiB), and these masks are under 1 MiB, one request each.
- **A job without the host cannot ask again.** A job that reads from the dataset cache what an earlier job
  fetched (`harness fetch`, which takes each file as `io` gets it and knows no format) holds a 4096-byte file
  where the host stated 4096 to the fetch. `io` refuses the request of the second ask (`HostNotAllowed`), and
  the snippet raises `ShortFile` for the file, saying `this job may not ask the host again`: the file has to be
  fetched again by a job with the host.
- The asks rest on two things about `io` that its interface does not state: that it keeps what it knows of a
  file by the URL's text, and that its client sends no fragment. A harness that kept files by another key would
  give every ask the same bytes, and the file would raise `ShortFile` after the full patience: nothing wrong is
  read either way.
- **What a snippet cannot try.** Whether the host would serve bytes past 4096 while it states 4096 cannot be used:
  `io` reads no byte past the size it holds for a URL (`open` and `read_many` both clip a read to it). Nor can a
  snippet choose the connection or the server a request goes to. Asking again later is the one remedy within
  `io`.
- A `<zip>::<member>` URL is not asked again (a member's size is the zip directory's); a short member raises
  `ShortFile` at once. Only HTTP directory indexes and plain URLs were tested on a real host.
- The check sees a file that is cut or whose chunks are damaged (every chunk has a CRC, and the pixel stream
  its own checksum, which the decoder verifies). It does not see a whole, valid PNG that is the wrong file.
- Each plane is read and decoded whole, whatever region is asked for; a series of large files costs a file per
  plane touched.
- The numbers must increase over the whole series; a gap in the numbering is accepted without notice (z is the
  position) unless `count` is set, which checks the number of files, not which numbers they carry.
- The listing is read once, at open. `count` is what notices a listing that changed. A file that disappears
  afterwards is an HTTP 404 from `io` at `read`.
- A host that is down for longer than the transit retries last still fails the job, after about 6 minutes for
  an error that comes at once and longer for timeouts.
- Grey PNGs only: no colour, no palette, no alpha, no bit depth under 8.

## Example

`examples/empiar-13356-human-liver-vem.yaml`: EMPIAR-13356, serial block-face SEM of human liver. The raw,
`humanliver_raw_images/humanliver_raw_000.tif` … `_596.tif`, is read by `tiff-series-glob-checked-i584`; the ten
`humanliver_<class>_mask/` folders, each `humanliver_<class>_mask_000.png` … `_596.png`, are read by this snippet
as ten binary labels, `zyx` 597x20000x20000 `uint8` with the values 0 and 255, `count: 597` each and `patience_s`
at its default.

## Tests

`test_snippet.py` (not loaded by the harness) holds the snippet's tests:

```
cd harness && pixi run python -m pytest ../snippets/png-series-glob-i1733/test_snippet.py
```

86 tests: 83 run without a network and without waiting, 3 read the real host and run only when the job may reach
it (`MIA_HARNESS_ALLOWED_HOSTS=ftp.ebi.ac.uk MIA_HARNESS_JOB_BYTES=100000000` before the command, `-s` to see
what each plane held).

**The host could not be made to state a file short, so the tests without a network carry the change.** They load
the snippet through the real loader and read through the harness's real `IO`; only its HTTP client is answered
by a stand-in for the host, which keeps a cut copy beside a file and answers a size request, and the reads that
follow it, from one copy or the other by the time on a mocked clock (sizes, ETags `"1000-…"`, one
`Last-Modified`, `206` with `Content-Range`, an Apache index page). The snippet's clock and every `sleep` are
that clock, so half an hour of asks takes no time.

- **Short for ten minutes, then whole** (`humanliver_cellboundary_mask_107.png`, an ordinary file, then `_108.png`
  stated 4096 on every size request until the clock reads 600 s): plane 0 reads without a wait; plane 1 reads on
  the 12th ask, 790 s after the first, after waits of 2, 4, 8, 16, 32, 64, 64, 60, 120, 180 and 240 s; it equals
  the plane that was written. The host got the same path each time, `io` holds 4096 for `…_108.png` …
  `#ask=11` and the whole size under `#ask=12`, and a second read of the plane makes no request.
- **Short for ever**: `ShortFile` with the URL, after 16 asks sent at 0, 2, 6, 14, 30, 62, 126, 190, 250, 370,
  550, 790, 1090, 1390, 1690 and 1990 s: the last is the first sent after the 1800 s, the slow ones are 60 to
  300 s apart, the message is the one quoted above word for word, `.sizes` holds 16 times 4096 and `.seconds`
  1990. The plane before it still reads.
- **`patience_s`**: 0, 100 and 190 give 8 asks over 190 s; 191 gives 9 (250 s); 600 gives 12 (790 s); 3600 gives
  22 (3790 s); 7200.5 gives 34 (7390 s). A file short for 50 minutes raises `ShortFile` under the default and
  reads with `patience_s: 3600`, 3190 s after its first ask. With a host that takes 100 s to state a size, the
  last ask is still the first sent after 1800 s (12 asks). `'1800'`, `'30 min'`, -1, `true`, infinity, NaN, a
  list and null are refused at open, before any request.
- **The three files the stage jobs met, at their lengths** (622,105, 442,227 and 841,842 bytes, under the names
  of `cellboundary_mask_107/108`, `portalvein_mask_514/515`, `mito_mask_073/074`), short for twice the 215 s that
  was seen: each read on the 11th ask, 550 s after the first.
- **More of the same**: short copies of differing length (the error names each in order); every kind of cut (no
  bytes, inside the signature, inside `IHDR`, inside a chunk's length and type, at 4096, at the end of the first
  `IDAT`, before `IEND`, one byte before the end), short on 9 asks, is read on the 10th; a first file cut inside
  its `IHDR` is asked again at open with the same patience, and one cut for good fails the open by name; a
  second ask whose answer is whole with a flipped bit raises the CRC's `ValueError` and is not asked again; an
  ask dropped in transit is tried again within the ask; the job's real byte cap ends the asks with
  `BudgetExceeded`; a job without the host, over a cache that holds the short copy, raises `ShortFile` saying it
  may not ask again; a short zip member raises `ShortFile` at once.
- **The size stated whole and the bodies from the cut copy for five minutes**: read, on one size request, by
  `io`'s tries and the snippet's transit tries.
- **The same array as `png-series-glob-i1728`**, both loaded through the loader and opened on one folder of
  8-bit and of 16-bit files named out of text order: axes, shape, dtype, access and voxel size are equal, and so
  are whole planes, boxes, stepped and reversed selections, integer indexes, a read without `z` and an empty z
  range. A single file (`yx`), two globs in binding order, interlaced files of both depths, a file written by
  `imagecodecs`; `open_array` asks for the index and the first file only.
- **Transit**: each of `ProxyError`, `RemoteProtocolError`, a read timeout, HTTP 502, 503, 429 and 408 and
  `io`'s `OSError` for a body of the wrong length, seven in a row at the glob expansion and at a plane's read, is
  waited out; 8 in a row raise `TransitFailure` with the URL. A 404, a 403, `BudgetExceeded`, a missing local
  file, `MemoryError` and a host the job is not allowed are raised at once.
- **Refusals**, each named by URL and not asked again: RGB, grey with alpha, palette, a grey file with `tRNS`,
  an HTML page, a file of another size, a file without `IDAT`; a `count` of another number (with the numbers no
  file carries), and a `count` that is no positive integer.

Against `ftp.ebi.ac.uk` on 2026-12-23 (imagecodecs 2026.10.10, harness 2026.12.22), through a proxy that answered
some requests with `502 Bad Gateway`:

- `harness smoke` on the example binding: ok, no errors, raw and ten labels [597, 20000, 20000], 8,953,664 bytes
  in 27 s (warnings: the record names no dtype).
- **The read the issue names**: raw `humanliver_raw_107.tif` + `_108.tif` (`tiff-series-glob-checked-i584`,
  count 2) with the label `humanliver_cellboundary_mask_107.png` + `_108.png` (this snippet, count 2), `harness
  describe --binding … --planes 2`: ok, no errors, 52,706,163 bytes; label z 0 `fraction_nonzero` 0.2507, z 1
  0.3328, one id on each, 255.
- **Whole planes of the three pairs** (the 3 tests that read the host, through `IO` as a job makes it): values 0
  and 255 only; cell boundary z 107, 108: 30,039,200 and 29,721,304 pixels of 255; portal vein z 514, 515:
  38,455,320 and 38,300,568; mitochondria z 73, 74: 22,076,796 and 22,014,876. The last four are the counts
  `png-series-glob-i1728` read on 2026-12-21.
- **The host stated every file whole on every request of this round**, so no run against the real host has
  shown the long wait at work; these runs show that the snippet reads what `png-series-glob-i1728` reads. Beside
  the runs above (622,105 for `…cellboundary_mask_108.png`, 442,227 for `…portalvein_mask_515.png`, 841,842 for
  `…mito_mask_074.png`, each on its first ask), 33 size requests for the three files, about one a minute for
  each over the twelve minutes to 03:10, had 28 answers, all whole; the other 5 got the proxy's 502. One range
  request for bytes 4096 to 4127 of `…_108.png` in that time got them (`206`, `4096-4127/622105`), which says
  nothing about a stretch in which the host states 4096.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
