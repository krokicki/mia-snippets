# tiff-zstack-pages-retry-i1737

Reads one z stack kept in one multi-page TIFF at a plain HTTP(S) URL: every page is one z plane, in file order,
and the array is `zyx` in the file's own dtype (`yx` for a file of one page). It reads two kinds of file, told
apart by the file itself, and tries every request again for as long as half an hour.

It was written for S-BIAD1824 on `ftp.ebi.ac.uk` (medaka ovaries, 26 volumes with their follicle labels). The
draft binding read the data correctly, but two stage jobs ended with
`ProxyError: 502 Bad Gateway: connect failed: [Errno 111] Connect call failed ('193.62.193.165', 443)`: the host
refuses connections for longer than `io` goes on asking (6 tries over 141 s), and the readers that were there
each lacked one thing:

| | raws (`images=N`, `channels=N`) | labels (plain, LZW) | tries of its own |
|---|---|---|---|
| `tiff-imagej-hyperstack-palette-range-i1652` | yes, with `axes: zyx` | no (wants an ImageJ header) | none |
| `tiff-imagej-zstack-range-retry-i1664` | no (refuses channels) | no | 8, about 3 minutes |
| `tiff-series-glob` | a whole page a patch | yes | 4, 7 seconds |
| this snippet | yes, with `axes: zyx` | yes | at least 8, half an hour |

## The two kinds of file

**An ImageJ TIFF whose pages are stored raw** (the raws: big-endian uint8, one strip a page, 0.4 to 1.4 GB). A
row is a byte range, so the file is read by range and never staged; `access` is `chunk`.

- Open reads the first block of the file (the TIFF header, the first IFD and the ImageJ header, the description
  of page 0 that starts with `ImageJ=`) and the IFDs of the other pages, which ImageJ leaves together behind the
  pixels: 2 MiB of a 426 MB file, and no pixel.
- The page count is the header's `images=N`, checked before the array is returned: N pages must fit the file's
  size; the chain of IFDs must have N pages, not fewer and not more; each page must have page 0's size, type and
  storage, with strips inside the file. A walk that finds anything else is made again from the second IFD, and
  what the second walk finds is the error. The IFDs are parsed here, so a request lost inside the walk raises
  and is tried again; it can't end the list of pages quietly.
- A read asks for the rows it covers of the planes it names, at the offsets each page's own IFD gives: a
  256 x 256 patch of a 1114 x 752 plane is 256 rows of 752 bytes. The ranges of a box several planes deep go to
  `io` in one call (`io.read_many`), 64 MiB at a time.

**A plain multi-page TIFF without an ImageJ header whose pages are compressed** (the labels: little-endian
uint16, LZW, one strip a page, 13 to 32 MB, description `BoundingBox 0 0.00406794 ...`). Nothing in such a file
says how many pages it has: the chain of IFDs is the count, and each IFD lies behind its page's strip, so
counting them touches every block of the file.

- Open reads the first three blocks, and when the IFDs still go on it takes the rest of a file of up to 64 MiB
  whole into the job's block cache, in range requests of 8 MiB, four at a time. That is the whole file once
  (14,205,256 bytes for `B8_211_W8_lb.tif`), where a walk would ask for it a block at a time. A longer file is
  walked by blocks.
- Every page is compared with page 0, the chain must end, and a chain that comes back to an IFD is an error.
- A read decodes the strips its rows lie in, from the blocks the job holds: it asks the host for nothing.
  `access` is `plane` where a page is one strip (these files), `chunk` where a page has strips of fewer rows.
- LZW, deflate and PackBits strips are decoded (`imagecodecs`), with no predictor or the horizontal one.

Either kind may be classic or BigTIFF, of either byte order, of whole numbers of 8 to 64 bits or floats; the
values are returned as stored (a MINISWHITE page is not inverted). An ImageJ TIFF with compressed pages and a
plain TIFF with raw pages are read too: the header decides the count and the axes, the storage decides the read.

## Params

`axes` (optional): `zyx`, the one value it takes for a file of several pages. Nothing has to be looked up with
another tool: open says what the file counts.

- An ImageJ header that counts its pages as **slices** (`images=303`, `slices=303`) is a z stack by itself.
- A file **without an ImageJ header** opens as `zyx` by itself: it states nothing that says otherwise.
- An ImageJ header that counts its pages as **channels** or **frames**, or under **no name** (`images=N`
  alone), is a z stack only where the binding says so. Without the param open raises:

  ```
  …/B8_211_W8.tif: params.axes is needed: the ImageJ header says images=508, channels=508 (page 0 is 1114 x 752
  uint8, stored raw), so the file's one axis before y and x is c=508, counted as channels, and the header does
  not call it z. … the one value that fits is 'zyx': it says that the 508 pages are the z planes of one volume,
  page k being plane k (nothing is reordered) and the header's spacing their distance. …
  ```

  Set `axes: zyx` where the record says the pages are the z planes of one volume (here: 1 channel, 3D, and the
  ImageJ spacing is a z step), with the reason in the binding. Pages that really are channels or time points
  are `tiff-imagej-hyperstack-palette-range-i1652`'s, as `cyx` or `tyx`.
- Any other value, or a value for a file of one page other than `yx`, raises with the axes the array has.

A header that counts several axes (`channels=3`, `slices=4`) is a hyperstack and raises, naming i1652.

## Voxel size

From the ImageJ calibration, where its `unit` is a length (`nm`, `micron(s)`, `um`, `µm`, `mm`, `cm`, `m`):
`XResolution` and `YResolution` count pixels per unit and `spacing` is the distance of the planes.
`B8_211_W8.tif` (`unit=microns`, `spacing=6.0551`, 0.184614 px/µm) opens as `{z: 6055.1, y: 5416.7, x: 5416.7}`
nm, `B6_104_M20.tif` as `{z: 2998.2, y: 1802.9, x: 1803.2}`, which are the record's per-folder values. `None`
where the header names no such unit or leaves one of the three out, and for a file without an ImageJ header: the
labels' `BoundingBox` names no unit and is not read. A label lies on its raw's grid.

## Retries

The harness's client waits 60 s for an answer, and `io` asks each request up to 6 times (1, 4, 16, 60 and 60 s
apart). On top of that, each step of this snippet that makes requests is tried again when it fails with

- one of the client's transport errors: a refused connection, a timeout, a connection dropped or cut inside a
  body, and the `ProxyError` a proxy raises when it answers `502 Bad Gateway: connect failed` for the host;
- an HTTP 5xx, 429 or 408 status;
- a connection error or timeout raised bare, and the plain `OSError` that `io` raises for a body of the wrong
  length and that this snippet raises when a range comes back shorter than asked for.

The steps are the size request (`io.open`), each read of the file's structure (the header, the IFDs, a tag's
values), each step of four 8 MiB chunks of a file taken whole, each call for rows or strips, and `io.fetch`
where a host cannot be read by range. `io` keeps the 1 MiB blocks that came, so a further try asks only for those
that did not. The waits are 2, 4, 8, 16, 32, 64 and 64 s, then 64 s each, and a step is given up when it has
failed at least 8 times and half an hour has passed since its first failure. Against a host that refuses at once
that is about 11 tries of this snippet, each of them 6 requests of `io`; against one that times out, 8 tries over
about 70 minutes. How long this host's refusals last is not known: the two failed stages only show that they
outlast 141 s, and the label open of the real-host test below took 173 s for 14 MB. A step that is given up
raises `TransitFailure` with the URL, the last error on one line and the time spent:

```
TransitFailure: https://…/B8_211_W8.tif: ProxyError: 502 Bad Gateway: connect failed: [Errno 111] Connect call
failed ('193.62.193.165', 443) (still failing on try 11, 1848 s after the first failure)
```

`BudgetExceeded`, `HostNotAllowed`, a 404, a 403 and every error about what a file holds are raised at once. The
errors are told by class name, as a snippet may not import the client.

## Known limits

- **A label file costs its whole length at open**, 13 to 32 MB each and about 600 MB for the 26 of this entry in
  a job that opens them all. The format makes it: the count is the chain of IFDs, which lies all through the
  file. A read of a label then costs nothing.
- **A plain file over 64 MiB** is walked a block at a time at open, one request for each block that holds an
  IFD; where its IFDs lie between raw pages of several MiB, that is the file's structure and little else, but
  it is as many requests as pages. No file of this entry is such a file; tested on local files only.
- **IFDs that lie between the raw pages of an ImageJ file** are not walked at open: they are walked as far as a
  read needs, and the count against the header is made by the read that names the last page.
- **An ImageJ stack over 4 GB behind one IFD** is read from page 0's offset, checked against the size only.
- A host that gives no size or ignores Range is fetched whole (`io.fetch`, tried again the same way); `access`
  is then `file`. Tested on the mocked host only.
- A second walk reads what `io` holds: it protects against a walk that this reader got wrong, not against a
  block that `io` keeps with wrong content. Nothing checks pixel content: these files carry no checksum.
- No channels, frames, palette or colour pages, tiles, JPEG or other codecs, OME-TIFFs, tifffile shaped TIFFs,
  zip members or pyramid levels: each raises with what the file is and, where there is one, the reader for it.
- A host that is down for longer than half an hour still fails the job.

## Example

`examples/s-biad1824-medaka-ovary-follicles-lightsheet.yaml`: the 26 raws (`axes: zyx`) and their 26 label
files, label i paired with raw i. Its `snippets_commit` is the commit before this snippet's own (a binding can't
name the commit that adds it); a binding written by the worker names a commit that contains the snippet.

Tested against `ftp.ebi.ac.uk` when this was written (2026-12-24):

- `harness smoke` on the example binding: ok, errors `[]`, warnings `[]`, 26 raws and 26 labels, the shapes
  equal pair by pair (`B6_104_M20` 303 x 1560 x 978, `B8_211_W8` 508 x 1114 x 752), 673,048,450 bytes in
  14 min 55 s. That is the byte count of the draft binding's smoke: nearly all of it is the 26 label files,
  each taken whole once.
- The issue's test, in one job (the last test of `test_snippet.py`): `104dpf/B6_104_M20.tif` and
  `B6_104_M20_lb.tif`, then `211dpf/B8_211_W8.tif` and `B8_211_W8_lb.tif`. Both pairs open as zyx, the raws
  uint8 and `chunk` with the voxel sizes above, the labels uint16 and `plane` with `None`. A raw open cost
  2,011,869 and 2,034,517 bytes, a label open its file (13,310,822 and 14,205,256 bytes), a 256 x 256 patch of a
  raw plane one block and any read of a label nothing. A patch of the middle plane and a 64 x 64 box of the last
  two planes of each file are equal to tifffile's decode of the same pages, which counts 303 and 508 pages too;
  the label patches hold 34 and 19 ids.
- In an earlier run of the same reads the open of `B8_211_W8_lb.tif` took 173 s for its 14 MB and came
  through. Which of its requests failed, and whether `io`'s tries or this snippet's got them again, was not
  recorded.
- `harness crop --n 4` on the example binding, as the mia-data worker runs it: 4 crops made, errors `[]`,
  warnings `[]`, one draw rejected by the content filter and none as unlabelled, 681,437,058 bytes in
  16 min 30 s, every raw `chunk`, the voxel size of the crop's own file in `crop.json` (1802.8 x 1803.2 x 2998.2
  nm for one of `B6_104_W22.tif`). `harness verify` was not run on them here.
- **No stage job was run here.** The failures this snippet was written for came after 3 and 5.6 GB of a stage,
  and nothing available here reads at that size: that the retries outlast this host's refusals is shown on the
  mocked host only (below).

## Tests

`test_snippet.py` (not loaded by the harness) holds the snippet's tests:

```
cd harness && pixi run python -m pytest ../snippets/tiff-zstack-pages-retry-i1737/test_snippet.py
```

17 run without a network: the snippet is loaded through the real loader and reads through the harness's real
`IO`, answered by a stand-in for the host that can be down from its n-th request on for a time on a mocked clock.
The files are written by the test as the entry's are laid out (big-endian ImageJ uint8 with `channels=N` and the
IFDs behind the pixels; little-endian uint16 LZW with each IFD behind its page and a `BoundingBox` description)
and by tifffile.

- **The issue's test**: one job opens and reads `104dpf/B6_104_M20.tif` and `B6_104_M20_lb.tif`, then
  `211dpf/B8_211_W8.tif` and `B8_211_W8_lb.tif` (boxes, single planes, rows, stepped and reversed selections,
  empty ones), all equal to the arrays written.
- **The host going down at any request**: the same job, with the host refusing everything for 10 minutes of the
  clock from its n-th request on, for every n of the job with the stage's `ProxyError 502 … connect failed
  [Errno 111]` (the size requests, the headers, the IFDs behind the raws' pixels, the chunks of the labels taken
  whole, the reads of rows), and at six places each with a refused connection (`ConnectError`), 502, 503, 408, a
  body cut short, a timeout and `RemoteProtocolError`. Every job reads the same pixels, after `io` gave up on a
  request and the snippet asked again.
- A host that stays down: `TransitFailure` with the url and the proxy's message, after the waits 2, 4, 8, 16,
  32, 64, 64 and then 64 s until half an hour has passed; the same array reads once the host is back.
- A 404, a host that is not allowed, the byte cap, `FileNotFoundError` and a 403 are raised at the first, with
  no wait. Each transport error, bare connection error, short body and 5xx/429/408 is tried again.
- What open and a read ask for: two blocks for a raw; three blocks and then the rest in one request for a label;
  nothing for a read of a label, and nothing for rows in a block the job holds.
- `axes`: the error for `channels`, `frames` and images under no name, with and without an unfitting value; a
  `slices` header and a plain file without the param; a file of one page.
- Variants: uint16, int16 and float32 raws of both byte orders, one strip a page, 37 rows and 1 row a strip,
  IFDs behind the pixels and between the pages; LZW strips of 37 rows (`access: chunk`); deflate, PackBits and
  LZW with the horizontal predictor as tifffile writes them; a BigTIFF with an ImageJ header; a harness without
  `io.read_many`; a host that ignores Range (`access: file`).
- A header that states more pages than the file holds, one more than its chain has and fewer than it has; a
  hyperstack, a shaped TIFF, an OME-TIFF, RGB, tiles, JPEG, an error page in place of the file, two urls and a
  zip member each raise the error described above.

The last test reads the issue's four files from the real host, in the issue's order, against tifffile's decode
of the same pages, and runs only when the job may reach it
(`MIA_HARNESS_ALLOWED_HOSTS=ftp.ebi.ac.uk MIA_HARNESS_JOB_BYTES=300000000`).
