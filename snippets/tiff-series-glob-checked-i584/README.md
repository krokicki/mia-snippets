# tiff-series-glob-checked-i584

Reads a numbered series of single-page grey TIFF files at plain HTTP(S) URLs, one file per z plane, as one `zyx`
array. It takes the urls and the `count` param of `tiff-series-glob` and gives the same array; what differs is
what happens to each file on the way:

- **every file is checked against its own header when it is opened**, so a file that arrives shorter than it
  says it is raises an error that names it, instead of a TIFF without pages and a bare `IndexError`;
- **a step that fails in transit is tried 8 times over more than three minutes** (4 tries over 7 s in
  `tiff-series-glob`), proxy and gateway errors included, and an error that stays names the url;
- **rows are read from the strips that hold them**, compressed strips too, so a region of an LZW file costs the
  decoding of its strips and not of the page.

It was written for EMPIAR-11849 on `ftp.ebi.ac.uk`, which drops and cuts connections: a pass over the entry is
1,128 files, a stage job on `tiff-series-glob` died after 6.3 h on a label file it could not name, and a pass
over 40 label planes ended with `ProxyError: 502 Bad Gateway`.

## URLs and order

Each URL is a plain file URL or a glob over an HTTP directory index, `<dir url>/::<glob>` (`fnmatch` syntax,
resolved by `io.expand`; a directory glob lists one folder and does not descend into sub-folders, so a series
kept in several folders is one URL per folder).

- The files of one glob are ordered by the numbers in their names, compared as numbers (`image2.tif` before
  `image10.tif`), not by plain name order.
- The URLs are concatenated **in binding order**. z index = position in that list, not the file's number, so a
  missing number is not a hole: the planes after it move up by one.
- Order check: the last run of digits in each file name is its number, and the numbers must increase along the
  whole list. A folder out of place, a file without a number or a file named twice fails at open.
- Write the glob so that it matches only the slices (`Labels_R01_immuno_signal_*.tif`, not `*`); every match
  becomes a plane. One file alone is a `yx` array.

## `params.count`

Optional: the number of files (z planes) the URLs must stand for. Take it from a complete listing: the record's
`technical.layout` when `listing_complete` is true, or `harness list '<dir url>/::<glob>'`, which prints the
files the glob stands for. Open fails on another number and says how many files it found and the first and last
of them. Set it whenever labels pair with the series, so that a changed listing cannot shift z silently, and say
where the number comes from in the binding's `reasons`. Without it the count is whatever the globs match.

## The files

Each file must be a single-series, single-page `YX` TIFF (classic or BigTIFF, either byte order) with the first
file's shape and dtype; one that differs raises at `read`, naming the URL and what it holds. A lone multi-page
stack is refused (`tiff-series-glob` reads that layout); RGB files are refused.

**The check.** Before tifffile sees a file, the snippet reads its header and first IFD itself and compares what
they point at with the size the handle reports (`seek(0, 2)`: the size `io` took from the host, or the size of
the staged file):

1. the 8-byte header (16 for BigTIFF);
2. the first IFD: its offset, and its end once the number of tags is known;
3. every tag value kept outside the IFD (the description, the strip offsets and byte counts, the resolutions);
4. after tifffile has parsed the page, every strip or tile: offset + byte count.

The first of these that lies beyond the size raises `ShortFile`:

```
ShortFile: https://…/Labels/Labels_R01_immuno_signal_374.tif: short file: 20000 bytes came, but its first IFD
is at offset 32026 and ends at byte 32028; the same on each of 4 opens. The file was cut in transit or where it
is cached; compare the size with the directory listing's
```

It names the URL, the size seen, what was wanted, the offset it starts at and the byte it ends at. The whole
strip table is checked at every open, whatever region is read, so a cut file is found by the first read that
touches it. A read of a strip that returns fewer bytes than asked for, though the size said they were there, is
a `ShortFile` too. A file that does not start as a TIFF (an error page served as the file) raises a
`ValueError` with the URL, the size and its first bytes.

## Retries

The harness's client waits 60 s for an answer, and `io` asks each request up to 4 times (1, 4 and 16 s apart).
On top of that, each step of this snippet that makes requests (a directory index; one file's open, check and
read) is tried again after 2, 4, 8, 16, 32, 64 and 64 s, 8 tries in all, when it fails with

- one of the client's transport errors: a timeout, a connection dropped or cut inside a body, and the
  `ProxyError` a proxy raises when it answers `502 Bad Gateway` for the host;
- an HTTP 5xx, 429 or 408 status;
- the plain `OSError` that `io` raises for a body of the wrong length.

The errors are told by class name, as a snippet may not import the client. A proxy that answers 502 at once is
thereby waited out for about 6 minutes (190 s of this snippet's waits and 21 s of `io`'s per try) where
`tiff-series-glob` gave up after about 90 s. A step that fails on its 8th try raises `TransitFailure` with the
URL, the last error and the time spent:

```
TransitFailure: https://…/Labels_R01_immuno_signal_374.tif: ProxyError: 502 Bad Gateway (still failing on try 8, 358 s after the first)
```

A `ShortFile` is opened again as well, up to 4 opens, 2, 4 and 8 s apart, and the error then says how many
opens gave the same size. **What that retry can do is limited by `io`**: within one job `io` asks a file's size
once and keeps it, keeps the blocks it has read, and keeps a file it staged, so an open in the same job sees the
same bytes again (checked against this harness with a file whose recorded size is short: 4 opens, the same
error). The opens are therefore few; they help where `io` answers anew, and what a job can rely on is the error,
which names the file for the debugging round. A file that stays short after a job has ended is short in the
job's cache or on the host, and the size in the error against the directory listing's says which.

`BudgetExceeded`, `HostNotAllowed`, a 404 and every error about a file's content are raised at once. Bytes of a
failed attempt that `io` charged still count against the job's cap; blocks already in the job's cache are not
asked for again.

## Access

`open_array` reads the directory indexes (one HEAD and one GET per glob URL) and the first file's header and
IFD; no pixels. `read` opens the file of each plane it is asked for (one HEAD per file the first time, then range
requests through `io`'s 1 MiB blocks) and reads only the strips that hold the rows asked for:

- strips stored raw: the rows' own bytes, by range, whatever the strip size;
- compressed strips (LZW, deflate, PackBits, …, with or without a predictor): the strips the rows fall in, each
  decoded by tifffile's own decoder for the page;
- tiles, JPEG-compressed strips and unusual layouts (empty strips, a strip table that does not fit the page):
  the page is decoded whole by tifffile.

`access` is `chunk` when the first file's rows can be read a few at a time (raw strips, or compressed strips of
fewer rows than the page), else `plane`. The choice of how to read is made again for each file. A server that
gives no size or ignores Range raises `NeedsFetch` and the file is staged whole with `io.fetch`.

**dtype:** the file's, in native byte order. **Voxel size:** `None`; plain TIFF resolution tags describe print
size, not pixels. Take it from the record.

## Known limits

- The check covers the first IFD and what it points at, which is all of a single-page file. Bytes that nothing
  points at are not missed, and a file with the right length and wrong bytes is not noticed here: `io` checks
  the length of every body, and nothing checks content (these files carry no checksum).
- A short file is not repaired: see Retries. The snippet does not go around `io` to ask the host again.
- Each read opens its file again and parses its IFD (from the job's block cache after the first time).
- The numbers must increase over the whole series; a gap in the numbering is accepted without notice (z is the
  position). `count` checks the number of files, not which numbers they carry.
- The listing is read once, at open. A file that disappears afterwards is an HTTP 404 from `io` at `read`.
- A host that is down for longer than the retries last still fails the job, after about 6 minutes for an error
  that comes at once and longer for timeouts (each try of `io` waits up to 60 s).
- No multi-page stacks, no recursive glob, no pyramid levels, no colour, no voxel size. Only HTTP directory
  indexes were tested; a `<zip>::<glob>` URL expands through the same `io.expand` call but has not been tried.

## Example

`examples/empiar-11849-huh7-gm130-immunogold-fib-sem.yaml`: EMPIAR-11849, FIB-SEM of a Huh-7 cell with
immunogold labelling of GM130. `data/Images/Huh7_GM130_OTO_001.tif` … `_564.tif` are the raw volume and
`data/Labels/Labels_R01_immuno_signal_001.tif` … `_564.tif` its binary immunogold mask, both read as `zyx`
564×1397×3269 uint8. Every file is one LZW page in 67 strips of 21 rows, written by Microscopy Image Browser
with the strips first and the IFD after them (at offset 29,516 of the 30,660 bytes of label file 001), followed
by the 406-byte description and the strip tables. A file cut anywhere therefore loses its IFD or its strip
tables first, which is why a short one opened as a TIFF without pages. `access` is `chunk`.

Tested against `ftp.ebi.ac.uk` when this was written, where about one request in five was dropped:

- `harness smoke` on the example binding: ok, raw and labels (564, 1397, 3269), 1.4 MB. Of 24 requests 16 were
  dropped, and two of them failed all four tries of `io`; the snippet's retry got both.
- Label z 0 (`…_001.tif`) and then z 373 (`Labels_R01_immuno_signal_374.tif`, 33,170 bytes, the plane that ended
  the earlier pass with a 502), and raw z 0 and z 373: each plane, a 256×256 box and a stepped, reversed
  selection are identical to tifffile's decode of the whole page.
- `harness describe --binding … --planes 120`: ok, no errors, 6.9 MB in 6 min 13 s. 306 requests, 56 dropped; 52
  were recovered by `io` and one request that failed all four of its tries by this snippet. The label planes
  hold the one id 1 (0.006 %-0.51 % of the central 1024×1024, 3-65 components a plane).

No file came short in these runs, so `ShortFile` was exercised on local files only: TIFFs of the dataset's layout
and of tifffile's (classic and BigTIFF) cut at every kind of place (inside the header, at and inside the IFD,
inside the tag values, inside a strip), each raising with the url, the size and the offset, and a handle that
recovers on the third open.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
