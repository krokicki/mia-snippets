# tiff-series-glob-wait-i1743

A numbered series of single-page grey TIFF files over HTTP, one file per z plane, as `zyx` in the files' own
dtype, for a host that for minutes at a time answers a file's url from something that is not the file.

It presents exactly what `tiff-series-glob-checked-i584` presents, and supersedes it. What differs is what is
done when a request does not bring the file: i584 tries again what fails in transit, 8 times over 190 s, and
raises a 4xx and a short size at once. This reader also tries again what the host answers in place of the file,
and goes on for 40 minutes.

## What it reads

- **urls**: each a plain file url, or a glob over an HTTP directory index, `<dir url>/::<glob>` (`fnmatch`
  syntax, resolved by `io.expand`). The files of one glob are put in the order of the numbers in their names
  (`image2.tif` before `image10.tif`), the urls are concatenated in binding order, and z is the position in that
  list. The last number of each file name must increase along the list; open fails otherwise and names the two
  files, so a folder out of place cannot shuffle z.
- **each file**: one single-page grey TIFF (tifffile axes `YX`), classic or BigTIFF, either byte order. Every
  file must have the first file's shape and dtype.
- **the array**: `zyx` (`yx` for one file), the file's dtype, `voxel_size_nm` None (the resolution tags of a
  plain TIFF describe print size).
- **access**: `chunk` where the page is strips in row order (stored raw, or compressed: LZW, deflate, PackBits
  ...): a read fetches the strips that hold its rows, the rows' own bytes of a raw strip, and decodes those.
  `plane` for tiles and JPEG, which tifffile decodes as a whole page, and for a host that cannot be read by range
  (below).

## Params

| param | how it is chosen |
|---|---|
| `count` | The number of files (z planes) the urls must stand for: from a complete listing (`harness list <glob url>` prints one url per file) or the record's layout. Open fails on another number and says how many files it found, the first and the last, and which numbers no file carries. Optional; without it the count is whatever the globs match. |
| `patience_s` | Seconds for which a step is tried again (below). Leave it out (2400) unless a job failed with `TransitFailure` or `ShortFile`: the message says how long the host was asked and what it answered each time; set it above that, e.g. 7200. Under 190 it changes nothing, as the first eight tries are always made. |

Neither needs `harness describe`'s format parsers: a count comes from a listing, and a file that does not fit
(not a TIFF, several pages, colour, another shape or dtype than the first file) fails with an error that says
what the file is.

## The check of every file

Before a pixel of a file is used, its header, its first IFD, every tag value kept outside the IFD and every
strip or tile must lie inside the size the host states (i584's check). A file that ends before one of them is
short: on this host that is a size request answered from a cut copy, so it is asked for again (below), and
never handed to tifffile as a TIFF without pages.

## What is tried again, and for how long

ftp.ebi.ac.uk answers a file's url in turns. For minutes at a time (stretches of 215 s and of five to fifteen
minutes were seen) the answer comes from something shorter than the file: a copy cut at 4096 bytes, or a
redirect to the url with a trailing slash and there a 951-byte Apache `Index of` page. The file itself is whole:
`humanliver_raw_165.tif`, on which a stage job of i584 failed after 9.1 h with `416 Requested Range Not
Satisfiable`, is 872,308,802 bytes and reads cleanly in a good turn.

A step is a directory index, the first look at one file (its size, header, IFD and strip table), or one read of
rows from one file. A step that fails in one of these ways is tried again:

| what `io` raises or brings | what it is |
|---|---|
| a timeout, a dropped or cut connection, a proxy or gateway error, a 5xx, 429 or 408, a body of another length than asked for | a failure in transit |
| a 416 for a range | every range asked for lies inside the size stated, so the host answered from something shorter |
| a size below what the file's own header, IFD, tag values and strips reach (4096, 951, 0) | the size of the cut copy or of the page |
| a body that starts with `<` | the host's page |
| an error status for the file's url with a trailing slash | the host redirected the url there, as it does a directory's |
| a file stated without a size, or a range answered with a whole body (`NeedsFetch`), once a file of the series has come by range | the host's page; nothing is fetched whole for it |

The tries are 2, 4, 8, 16, 32, 64 and 64 s apart, then 60 s and then every 120 s, until a try that began
`patience_s` seconds or more after the step's first fails as well: 27 tries with the default 2400 where the requests themselves take no time. `io` makes its
own tries of each request inside every one of them. Giving up raises `TransitFailure` (`ShortFile`, a subclass,
when the last answer was a short size), which names the url, each kind of answer with its status or size and
how many tries met it, the last answer in full, and the seconds spent:

```
<url>: still failing on try 24, 2434 s (41 min) after the first (params.patience_s 2400). The answers: 24 x the
host's answer: status 416 for a range inside the size stated, from something of 4096 bytes. The last:
HTTPStatusError: Client error '416 Requested Range Not Satisfiable' for url '<url>' ... [status 416 for <url>].
The host answered with something that is not the file: ... a later job reads it, and a larger
params.patience_s waits longer
```

(the stand-in host's 416 for ever, where `io`'s own repeat of a 4xx adds 16 s to every try)

**The size is asked anew under another spelling.** `io` keeps the size a job first hears for a url, by the url's
text, so a short size would stay for the whole job. While no look at a file has come good, a look that was
answered with something that is not the file is made again as `<url>#ask=2`, `#ask=3`, ...: a fragment is not
sent, the host gets the request it got before, and `io`, to which the spelling is a file it has not met, asks
the size again. Every answer goes through the whole check. A zip member is not respelled (its size is the zip
directory's).

**A look that came good is kept.** Its size, its spelling and the strip offsets read under it are the file's
from then on (the page and strip table of the last four files, the size and spelling of every file): reads go
to that spelling, `io` asks no further size for it, and no later answer replaces them. A 416 between two reads
of a file is waited out against the size and offsets already found.

**Nothing is staged whole once ranges have come.** i584 stages a file whole on `NeedsFetch`, which on this
host would take a 951-byte page for an 870 MB plane, or fetch the plane. Here a file is staged only while no
file of the series has come by range: a host that states no size or ignores Range for the first file is one
that cannot be read in part, its files are fetched whole, judged as bodies and read from the copy (access
`plane`), as i584 reads them.

## Raised at once

A 404 and any other 4xx for the file's own url (but 408, 416 and 429), `BudgetExceeded`, `HostNotAllowed`,
`MemoryError`; a body that is neither a TIFF nor a page of the host's (`not a TIFF, and not a page of the
host's`, with its size and first bytes); a TIFF that is not one grey page; a file whose shape or dtype differs
from the first file's; a count that differs from `params.count`.

## Limits

- The first look of a job's first file has no earlier range to go by: if the host states no size for it, the
  body is fetched to be judged. In a bad turn that is the 951-byte page (asked for again); if the turn ended
  between the two requests it is the whole first file, which is then read from the copy (right pixels, access
  `plane` for that job).
- A file that is truly cut on the host, or a host that is down, costs the whole patience before the error.
- Strips that follow each other in the file (64 KiB apart at most) are asked for in one read of up to 64 MiB,
  so a box many rows deep is a few large requests rather than one per MiB; a box that covers a whole 20000 x
  20000 plane is held decoded (800 MB for uint16), as with i584.
- Tiles and JPEG pages are decoded whole by tifffile, through the same checked reads.
- Colour (RGB, palette) and multi-page files are refused; `tiff-series-glob` reads a lone multi-page stack.

## Tests

`test_snippet.py` (not loaded by the harness) runs the snippet through the real loader and the real `IO`
against a stand-in host on a mocked clock: 416s past byte 4096 for ten minutes after the whole size was stated
(and bodies from the cut copy), a 416 between two reads of a file, a size stated 4096, 951, 4 and 0 at the
first look, a no-size index page at the first look (of a later file: not fetched; of the first: judged as a
body), a range answered with the page, 416 for ever (the naming error after the full patience), `patience_s`,
what is raised at once, and array, access and bytes fetched equal to i584's on eleven layouts of file.

```
cd harness && pixi run python -m pytest ../snippets/tiff-series-glob-wait-i1743/test_snippet.py
```

The last test makes the read the issue names on the real host (`MIA_HARNESS_ALLOWED_HOSTS=ftp.ebi.ac.uk`,
`MIA_HARNESS_JOB_BYTES=200000000`): `humanliver_raw_164.tif` and `humanliver_raw_165.tif` with `count: 2`,
paired with `png-series-glob-i1733` on the cell boundary masks of the same planes, as `harness describe
--binding ... --planes 2` measures them. It gave what i584 gave on the same binding: ok true, errors [], raw
[2, 20000, 20000] uint16, access chunk, plane z 1 min 191, p1 4367.5, p50 32374, p99 60933, max 64593, both
mask planes fraction_nonzero 0.0, 52,790,710 bytes. The host was in a good turn, so the waits were not met on
real data; the stand-in host is what tests them.

## Tested on

`empiar-13356-human-liver-vem`: 597 planes of 20000 x 20000 uint16, LZW strips, with ten PNG mask series read by
`png-series-glob-i1733`. `harness smoke` on `examples/empiar-13356-human-liver-vem.yaml`: ok true, errors [],
raw and all ten labels zyx [597, 20000, 20000], 8,953,664 bytes.
