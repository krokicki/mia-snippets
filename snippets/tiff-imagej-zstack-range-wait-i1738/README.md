# tiff-imagej-zstack-range-wait-i1738

Reads one ImageJ z stack kept in one plain multi-page TIFF at an HTTP(S) URL: every page is one z plane, in file
order, and the array is `zyx` in the file's own dtype (`yx` for a file of one page). The pages are read by range,
only the rows a read asks for, and the file is never staged.

It supersedes `tiff-imagej-zstack-range-retry-i1664`, presents exactly what that snippet presents and reads it the
same way. It differs in what it takes for a failure in transit, and in how long it waits for the host:

| | `…-retry-i1664` | this snippet |
|---|---|---|
| transport errors, 5xx, 408, 429, a body of the wrong length | tried again | tried again |
| the host's own page in place of the file (no size and an HTML body, a 416 for a range, an error for the url with a trailing slash, a size under a TIFF head and one page) | an error at once | tried again |
| how long a step is tried | 8 tries, 190 s | 27 tries, 40 minutes |
| a size `io` heard from a bad answer | kept for the job | asked anew, under another spelling of the url |

## The host

EMPIAR-11695 lies on `ftp.ebi.ac.uk`: twelve stacks of 1.4 to 2.4 GB (classic big-endian TIFF, uint8,
uncompressed, one strip a page, 502 to 654 pages each). The host drops requests (`ProxyError: 502 Bad Gateway`,
connections cut inside a body), which i1664 was written for. It also answers the url of some files **in turns**,
changing within minutes (`C1_CLAHE_PREPROC.tif`, 2026-12-22 and 2026-12-24; other files of sample C at times):

- the file: `200`, `Content-Length: 1394555924`, ranges served; or
- `301` to the same url with a trailing slash, and there what Apache says of a directory: a 951-byte page
  `Index of <the file's own path>` that lists only `Parent Directory`. The debugging round saw the page for about five
  minutes running; while this was written it was served for 15 (Tests). The file is not gone, and the record
  is right.

`io` follows the redirect, so the snippet never sees the `301`. What it sees, as measured on that host's
directory pages (2026-12-24) and as the two failed jobs reported:

| request | the host's answer in a bad turn | what the snippet gets from `io` |
|---|---|---|
| the size (`HEAD`) | `200`, `text/html`, no `Content-Length` | `NeedsFetch` (no size); the body fetched whole is the page: 951 bytes that start with `<!DOCTYPE` |
| a range that starts inside the page | `206`, `Content-Range: bytes 0-950/951` | `OSError`: fewer bytes than asked for |
| a range behind it (every range of pixels) | `416 Requested Range Not Satisfiable` | `HTTPStatusError` 416, whose request is the url with a trailing slash |

i1664 took the first for a host that states no size, staged the "file" and raised `not a TIFF: its 951 bytes
start with b'<!DOCTYP'`; the 416 ended a stage job, since a 4xx was final.

## What it does

**The first look** at a file is one step: the size request, the first 1 MiB block, the TIFF header and page 0's
IFD, each request made once, and the answer judged:

- a body that starts with `<` (after a byte order mark or blanks) is the host's page: tried again;
- a body shorter than a TIFF head, or a size under a TIFF head and one page of page 0's size, or a first IFD that
  points behind the size: the size is some other answer's, not the file's: tried again;
- a 416, or an error status for the url with a trailing slash: tried again;
- no size (`NeedsFetch`): the body is fetched whole and judged the same way. A page is tried again; a TIFF is a
  host that really states no size, and is read from the copy (`access` is then `file`, as with i1664);
- **a body that is neither a TIFF head nor an HTML page is a `ValueError` at once**:
  `not a TIFF, and not a page of the host's: the size request stated 5004 bytes, which start with b'PK\x03\x04…'`.

**Asking anew.** `io` asks a file's size once per job and per url, and keeps the answer by the url's text. A look
whose answer was the host's page is therefore made again under another spelling, `<url>#ask=<n>` (n = 2, 3, …),
as `png-series-glob-i1733` does on this host: a fragment is not part of an HTTP request, so the host receives the
request it received before, and `io`, to which the spelling is a file it has not met, sends a new size request.
A look that failed on the way (a 502, a timeout, a short body) is made again under the same spelling, of which
`io` keeps the blocks that came. Within a process the snippet remembers per url which ask came good, so a second
open of the file goes straight there and costs no request and no wait.

**What a good look found stays.** The size, the spelling and, once read, each page's strip offsets are set at
open and never assigned again. Every later request goes to that spelling, for which `io` holds the file's size
and validators, and a later answer can only fail and be tried again:

- a 416 for a range (every range the snippet asks for lies inside the size found at open);
- a body of another length than asked for;
- a range answered with a whole body (`NeedsFetch`): after ranges of the file have come this is not the file's
  answer, and nothing is fetched whole for it;
- another size than at open, where the snippet sees one (an `io` without `read_many`; with it, a smaller size
  shows as a short body).

**The rest is i1664's**, unchanged:

- open reads the first block and the end of the file (about 2 MiB of a 1.4 GB stack) and no pixel: page 0 must be
  a grey page of one sample, stored raw in strips, top row first; the ImageJ header is the description of page 0
  that starts with `ImageJ=`, and its `images=N`, `slices=N` say the N pages are z planes;
- the page count is the header's N, checked against the file: N pages must fit its size, the chain of IFDs
  (which ImageJ leaves together behind the pixels) must have N pages, each like page 0 with strips inside the
  file, and a walk that finds anything else is thrown away and made again before it is an error (2 walks). The
  IFDs are parsed here, not by tifffile, so a request lost in the walk raises and is tried again and cannot end
  the page list quietly;
- z is never taken from the Info text of the `IJMetadata` tag, which in the labels of this entry quotes an older
  header (`images=511` in a file of 502 pages). The tag is not read;
- a read asks for the rows it covers of the planes it names, at the offsets each page's own IFD gives: rows that
  follow each other are one byte range, the ranges of a box several planes deep go to `io` in one call
  (`io.read_many`), 64 MiB of rows at a time. `access` is `chunk`.

## Waiting

Each step that makes requests (the first look, each read of the file's structure after it, each call for rows)
is tried again after 2, 4, 8, 16, 32, 64 and 64 s, as i1664 did, and then every 120 s. A try that fails **and
began 2400 s or more after the step's first** is the last. Where every request is answered at once the tries
begin at 0, 2, 6, 14, 30, 62, 126, 190, 310, 430, …, 2350 and 2470 s: 27 tries over 41 minutes. The page was
served for 15 minutes running on 2026-12-24, three times what the debugging round saw: 20 minutes would have
outlasted that by a third, 40 outlast it more than twice. The time is measured on the clock: what a try itself takes
(`io` asks each request up to 6 times and waits 60 s for an answer) counts, so a host that is down ends a step
after 40 minutes and one more try, not after 27 long ones. The same waits hold for every failure in transit,
the dropped requests included: the proxy answered `502 … connect failed` to 3 of 8 requests while this was
written.

No param sets the patience. A job has 120 minutes; a step that waits 40 is one of two a job can afford, and
a host that serves its page to every file of a job for longer than that fails the job, as it should.

A step that fails on its last try raises `TransitFailure`, which names the url, the last answer (status where an
error carried one, the size, the first bytes) and how long it was tried, and says what the host does:

```
TransitFailure: https://…/C1_CLAHE_PREPROC.tif: the host answered with a directory page ('Index of
/empiar/world_availability/11695/data/SampleC_Cal51_GOLGA5KO/2_PreprocessedAIVEinputs/C1_CLAHE_PREPROC.tif') in
place of the file: the size request was answered without a size (to io a 200 with no Content-Length), and the
body fetched whole is 951 bytes, which start with b'<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 3.2 Final//EN">\n
<html>\n <head>\n  <title>Index of /empiar/world_' (still failing on try 27, 2470 s after the first). On 27 of
the 27 tries the host answered with something that is not the file: ftp.ebi.ac.uk answers a file's url in turns,
for minutes at a time, as if it were a directory (a redirect to the url with a trailing slash, an 'Index of'
page, a 416 for a range). The file is not gone and the record is not wrong: a later job reads it
```

```
TransitFailure: https://…/C1_CLAHE_PREPROC.tif: HTTPStatusError: Client error '416 Requested Range Not
Satisfiable' for url '…' [status 416 for https://…/C1_CLAHE_PREPROC.tif/, the file's url with a trailing slash:
the host redirected it there, as it does a directory's] (still failing on try 27, 2490 s after the first). On 27
of the 27 tries the host answered …
```

`BudgetExceeded`, `HostNotAllowed`, a 404 or another 4xx for the file's own url, and every error about what a
file holds are raised at once.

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
tiled pages, an Orientation other than top-left, more than one url, a zip member. `harness smoke` on a binding
that names the snippet prints the error.

## Voxel size

From the ImageJ calibration, where its `unit` is a length (`nm`, `micron`, `um`, `µm`, `mm`, `cm`, `m`):
`XResolution` and `YResolution` count pixels per unit and `spacing` is the distance of the slices. The raws of
this entry state `unit=nm`, `spacing=10.0` and 0.148262 px/nm, and open as `{z: 10.0, y: 6.7448, x: 6.7448}` nm.
That is not the record's `imaging.voxel_size_nm` (3.372 nm), which describes the unbound raw frames.

`None` where the header names no such unit or leaves one of the three out. The labels of this entry say
`unit=inch` and no spacing, and open with `None`; they lie on their raw's grid.

## Known limits

- **What a job records for the url.** `io` records the validators of every spelling it was asked for. Where the
  first ask met the host's page, a job's record shows the plain url with no size and no ETag and
  `<url>#ask=<n>` with the file's, and a writable dataset cache gets a `files.json` row for each spelling and
  holds the 951-byte page under the spelling it was fetched for. The harness takes a crop's source validators
  from the plain url, so such a crop names validators that are the page's, not the file's. The pixels are read
  under the file's own validators either way.
- **A turn between two requests of one ask.** If the host states no size (its page) and then serves the file to
  the fetch that looks at the body, the file comes whole, in one request and against the byte cap, and is read
  from the copy (`access: file`), right but dear. The two requests are milliseconds apart and the host's turns
  last minutes; it was not seen.
- **A page of the right length is not seen.** After the first look only lengths are checked, as `io` checks
  them. The host's page is 951 bytes and a range behind it is a 416, so it cannot stand in for a block of
  pixels; these files carry no checksum, and nothing checks pixel content.
- **A file that is really cut under one page**, or really states no size and is an HTML file, is tried for 40
  minutes before the error, which then quotes its size and first bytes.
- **A 404 for the file's own url is final.** The host was not seen to answer one in its bad turns.
- A second walk of the IFDs reads what `io` holds: it protects against a walk this reader got wrong, not against
  a block `io` holds with wrong content.
- IFDs that lie between the planes are walked as far as a read needs and counted by the read that names the last
  page; a stack over 4 GB that ImageJ wrote behind one IFD is read from that run, checked against the size only.
  Neither occurs in EMPIAR-11695 (i1664 tested both on local files; that code is unchanged here).
- No channels, frames, palette or colour pages, compressed or tiled pages, zip members or pyramid levels.
- Three steps that each wait 40 minutes do not fit a job of 120 minutes.

## Example

`examples/empiar-11695-cal51-organelle-fib-sem.yaml`: the six `<X>1_CLAHE_PREPROC.tif` stacks of EMPIAR-11695
(FIB-SEM of Cal51 cells, samples A to F) as raws and each sample's `<X>1_ClassIDLabels_Final.tif` (semantic
class ids) as its label: the binding that passed with i1664 on 2026-12-19, with the snippet replaced.

| sample | shape (zyx) |
|---|---|
| A | 598 x 909 x 3002 |
| B | 520 x 1075 x 2884 |
| C | 527 x 1026 x 2579 |
| D | 502 x 1158 x 2922 |
| E | 528 x 1356 x 3003 |
| F | 654 x 1236 x 2910 |

## Tests

Against `ftp.ebi.ac.uk` when this was written (2026-12-24), through the real loader and `io`:

- **The host's page, met and waited out.** A first run of the issue's test (D1, then C1) met a bad turn.
  `D1_CLAHE_PREPROC.tif` opened and read at 05:25. `C1_CLAHE_PREPROC.tif` was then answered with the 951-byte
  `Index of …/C1_CLAHE_PREPROC.tif` page on 11 asks in a row, from 05:25:44 to 05:40:47 (15 minutes; each ask
  under its own spelling, each page 951 bytes that start with `<!DOCTYPE`). The 12th ask, 17 minutes after the
  first, met the file: its first block (`MM\0*`) and 14 more came between 05:42:53 and 05:43:12, the open and
  the three reads of the test. **That run did not end**: the tool that ran it stopped it at its own time limit
  at 05:45, while the next file's size request was being retried through proxy errors (`502 … connect failed`),
  and it printed no result. What is stated here is read from its workspace (the fetched pages and the blocks
  `io` kept, with their times). The patience was 20 minutes in that run and was raised to 40 after it.
- **The issue's test, in one job**, run again once the host served the file: `D1_CLAHE_PREPROC.tif`, then
  `C1_CLAHE_PREPROC.tif` (the file that failed), then `C1_ClassIDLabels_Final.tif`. All ok: D1 zyx
  (502, 1158, 2922) uint8; both C1 files zyx **(527, 1026, 2579) uint8**, sizes 1,394,555,924 and 1,394,556,295
  bytes; every array `chunk`; the raws `{z: 10.0, y: 6.7448, x: 6.7448}` nm, the label `None`. Each open cost
  2,090,800, 2,046,996 and 2,047,367 bytes. From each file a 256 x 256 patch of the middle plane, a 64 x 64 box
  of planes 100 to 107 and a 32 x 32 corner of the last plane; the patch is equal to the same rows asked of the
  host with curl at page 0's offset + 263 (D1: 251) planes. 44,982,475 bytes in 18 s, no wait: every answer was
  the file's, on the first ask.
- `harness smoke` on the example binding: ok, errors `[]`, warnings `[]`, the six raws and six labels with the
  shapes above, 20,491,906 bytes in 24 s (the same bytes as i1664 on 2026-12-19).
- Not run on the host: `harness crop` and `harness stage`. The reads are i1664's code, which passed both on
  this binding on 2026-12-19.
- The harness's own suite (`pixi run test`): 480 passed.

On local files (14 tests, with the clock replaced so that a wait costs nothing; the tests are not part of the
snippet's directory):

- through the real loader and `io`, over a local server that answers as the host does in a bad turn (301 to the
  url with a trailing slash; there a `HEAD` without `Content-Length`, the index page to a `GET`, 206 of the page
  for a range that starts inside it, 416 for one behind it):
  - the page for 300 s at open, then the file: the open comes through on the 9th ask, 310 s after the first
    (`<url>#ask=9`), with the file's size, `chunk`, and boxes, planes, stepped and reversed selections equal to
    the array written; `io` holds no size for the plain url and the file's for `#ask=9`; a second open in the job
    makes no request and waits for nothing;
  - the page for 400 s during reads after a good open: the reads come through equal, and the size, the spelling
    and every page's offsets are those of the open;
  - the page for good: `TransitFailure` on try 27, 2470 s after the first, after waits of 2, 4, 8, 16, 32, 64,
    64 and nineteen of 120 s, with the url, `Index of /d/C1.tif`, the page's size and its first bytes; once the host
    is back the next open reads the file. During reads: `TransitFailure` that names the 416 and the url with the
    trailing slash, and the same array reads again afterwards;
  - the file's size and then the page to the first range request (a turn between the two): waited out;
  - a zip served as the file: `ValueError` at once, no wait; a 404: at once;
  - a hyperstack with channels and a TIFF without an ImageJ header raise what i1664 raised; uint16, int16 and
    float32 stacks of either byte order read equal;
- behind a fake `io`, with and without `read_many`:
  - the 951-byte index page as a file of that size four times, then the file; then a 416 on a range five times:
    open and read come through, asked as `url`, `#ask=2` … `#ask=5`;
  - no size and a fetched page, the file's first 951 bytes, its first 6 bytes, an empty body, a 416 and a 403
    for the url with a trailing slash at the first read: each asked again, anew;
  - after a good open, a range answered with a whole body (nothing is fetched), a short body and a 502 are tried
    again; a size that differs is `TransitFailure` and leaves the array's size as it was;
  - a 404, a 403 for the file's own url, `FileNotFoundError` and a `RuntimeError` (the cap's class) are raised at
    the first, at open and in a read; a GIF is `not a TIFF, and not a page`; a host that states no size and
    serves a TIFF whole is read from the copy (`file`);
  - a 502 on every request: `TransitFailure` on try 27, 2470 s after the first, with no word of a page.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
