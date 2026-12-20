# tiff-pages-movie-i1306

Reads one plain multi-page TIFF at an HTTP(S) URL whose pages are the frames of a movie: a time series, **one
array with a t axis (`tyx`), every frame in it**, in the file's own dtype. The pages are uncompressed grey
strips and lie one behind the other in the file, each with its own IFD beside its pixels. The IFD chain is
never walked and the file is never staged.

It was written for Zenodo 17086070 (AI4Life OC2-13: HUVEC cells with GCaMP6s, stimulated with Yoda1), whose ten
videos `20ms_20%_Yoda1.tif`, `_002` ... `_010` are MetaMorph stream acquisitions of 2.1 GB: 1009 pages of
1024x1024 uint16. No catalog snippet presented such a file with time: `tiff-pages-staged-frame-i853` and
`tiff-zip-member-timepoint` read one time point, `tiff-timelapse-stacks-http-glob-i938` and
`tiff-pages-staged-i383` present the frames as z, and `tiff-shaped-movie-i1219` reads the files tifffile
writes, which keep their IFDs together.

## The file

```
header (8 B)   first IFD at 2,097,160
page 0   pixels 2,097,152 B   IFD (14 tags)   <MetaData> XML 6,114 B   strip offsets, byte counts, software, date
page 1   pixels 2,097,152 B   IFD             <MetaData> XML 6,039 B   ...
...                                           (8,296 B of IFD and metadata a page; page 0 has 8,370)
page 1008                     IFD, next = 0   ...
trailer 8,176 B: MetaMorph's names of the set's files, to the end of the file (2,124,405,290 B)
```

A plain TIFF has no table of its pages: each IFD points at the next. Here they lie 2 MiB apart, so walking
the chain is a request a page, 1009 requests and 1 GB for the IFDs of one file, on a host that answers most
requests with 429. That is what stopped the readers that were tried (tifffile's page walk, staging the file
whole). The distances are not all equal either: the XML of a page is as long as what it says (page 0's is 75
bytes longer than the others', and a trailer follows the last page), so the offsets are not multiplied out
from the file's size but found.

## What it does

**Open** costs one HEAD and three requests of one 1 MiB block each: the header, the first IFD, the end of the
file.

- The first IFD gives the page (rows, columns, dtype, strips) and, as its `next`, where the second IFD is: the
  distance from one IFD to the next, one page and its metadata (2,105,522 bytes).
- The last IFD is found at the end of the file. Every IFD of such a file begins with the same bytes: the
  number of its entries and the entries before the first that says where something lies (NewSubfileType,
  width, length, bits, compression, photometric: 74 bytes here). Those bytes are looked for where the distance
  puts the last IFD, and what is found must read as an IFD of a page like page 0 whose strips lie in the file
  and whose `next` is 0.
- **The pages are counted by the distance**: `1 + round((last IFD - first IFD) / distance)`, 1009 for
  2,122,291,658 / 2,105,522 = 1007.96. Open raises where the last IFD is not found, points on, or lies more
  than a quarter of a distance off a whole number of them: a file cut short, or pages not laid out alike.

**A read** finds its page's IFD the same way: page k's is put between the two nearest IFDs whose offsets the
file has given (at first the second and the last), by the pages between them, looked for within 64 KiB of
there (then as far as half a distance), and must read as an IFD of a page like page 0. The offsets of the rows
are then that IFD's own; nothing is computed from page 0. Each IFD found also gives the next page's, and both
are kept, so later estimates lie between nearer neighbours. The IFD of page k must point on, and the last
must not: an IFD that says otherwise raises.

The rows a read covers are asked for full width, together with the IFD, in **one request**: from the first
row, where the IFD is expected to put it, to the end of the IFD's metadata, when no more than 2 MiB lies
between them (two requests at once otherwise, for pages larger than these). For a 256x256 box of these files
that is 1 to 4 blocks, 2 or 3 in every read made here: the rows, the IFD behind the page, and what lies
between. Rows that the IFD puts elsewhere than expected are asked for again.

`access` is `chunk`: a read costs the rows it covers and their page's IFD, never the file.

**The frames are the pages, in the order they have in the file**: frame i is the i-th IFD of the chain, which
is the i-th page in the file. Nothing is sorted and nothing is taken from a name. For these files that is the
order they were taken in: MetaMorph stamps each page (the DateTime tag and `acquisition-time-local`), and the
stamps of pages 0, 1, 2, 3 are 17:16:27.994, 28.014, 28.034, 28.054, one exposure of 20 ms apart (see Tested).

**`voxel_size_nm`** is read from MetaMorph's plane description of page 0: `spatial-calibration-x` and `-y`
with `spatial-calibration-units` (um, micron, nm, mm), when `spatial-calibration-state` is `on`; 400.933 nm for
these files, which have no resolution tags. A file without that description, with the calibration off or in a
unit that is no length gets `None`: a plain TIFF's resolution tags describe print size and are not read.

**`number-of-planes` is not the number of frames.** Page 0 of these files states
`<prop id="number-of-planes" type="int" value="2000"/>`, the planes of the whole acquisition, and the file
holds 1009 pages, as the record says: its trailer names a second file of the set
(`20ms_20%_Yoda1_005-file002.tif`), which the deposit does not hold. The snippet counts the pages the file has
and does not read that prop.

## Params

None. One plain file url: one file is one array, its own series. A binding of the ten videos has ten raws, each
with `params: {}`. What the file does not say is that its pages are frames and not z planes: that comes from the
record (`technical.arrays[].axes`, the description of the acquisition), and choosing this snippet states it. The
binding's `reasons` say so.

## What it does not read

Each raises at open and says what the file is:

- pages that are compressed, tiled, of several samples (RGB) or of bits that are no whole bytes: a row of such
  a page is not a byte range;
- a file whose IFDs lie together, before or behind all the pixels (tifffile's shaped stacks, ImageJ): the
  second IFD is then not one page behind the first. `tiff-shaped-movie-i1219` reads tifffile's;
- an OME-TIFF, and an ImageJ stack that states channels or slices: the file says its pages are not only frames;
- pages whose metadata are larger than their pixels (the distance must be less than two pages);
- zip members and globs, and a file that is cut short.

## Known limits

- **The count rests on the pages being laid out alike.** It is exact as long as the metadata of all pages
  together differ from page 0's by less than half a distance: here the pages behind page 0 are 74 bytes shorter
  each, 74,518 bytes in all, against a limit of 1 MiB, and open refuses beyond a quarter of a distance. A file
  whose pages differ by a kilobyte each over a thousand pages would be counted
  wrong or refused; a wrong count shows when a read finds an IFD that ends the chain early or points on from
  the last page, which raises. For these files the count is the record's (1009) and the
  one the pages' time stamps give (see Tested).
- **Which page an IFD is** is likewise taken from where it lies, not from a walk: an IFD is the page whose
  expected place it is nearest to, which holds while the places drift by less than half a distance (1 MiB;
  here the pages behind page 0 lie exactly 2,105,448 bytes apart, and the IFDs were found where they were
  expected, to the byte).
- **Rows are read full width**, and a box at the top of a page costs the page: its IFD lies behind the page.
- `tiff-pages-staged-frame-i853` is not named in `supersedes`, though this snippet takes its place for a plain
  uncompressed movie at a URL: it also reads zip members and compressed and colour pages, which this one does
  not, and three label snippets name it as their raw's reader.
- A host that gives no size or ignores Range is staged whole at open (`io.fetch`) and `access` is then `file`.
  Tested on a local server only.
- No pyramid levels and no check of content: `io` checks the length of every body, and these files carry no
  checksum. The snippet adds no retries to `io`'s own.

## Example

`examples/zenodo-17086070-huvec-gcamp-low-high-snr.yaml`: two of the record's ten videos, `20ms_20%_Yoda1.tif`
and `20ms_20%_Yoda1_005.tif`, each a raw of `tyx` `[1009, 1024, 1024]` uint16. The record's 163 + 163 pair
images in `HUVEC_IMG.zip` are single planes, not a series, and stay with `tiff-single-plane-glob-i540` in the
dataset's binding; this example binds what this snippet reads.

## Tested

Against `zenodo.org` when this was written (2026-12-18), which answered most requests with 429: a request
took 10 s to 3 min, nearly all of it the waits the host asked for.

- `harness smoke` on the example binding: ok, raws `[1009, 1024, 1024]` twice, no warnings, no errors,
  4,172,908 bytes fetched in some 10 min (two blocks of `_005` were held from an earlier look at the file;
  from nothing, the two opens are six blocks, 6.2 MB):

  ```json
  {"ok": true, "shapes": {"raw": [[1009, 1024, 1024], [1009, 1024, 1024]], "labels": []},
   "warnings": [], "errors": [], "bytes_fetched": 4172908}
  ```
- Reads of `20ms_20%_Yoda1_005.tif` through the harness's `IO` and loader. tifffile cannot give the pages to
  compare with (it walks the chain), so the frames were checked against the file itself: rows 0 to 255 of
  frames 0 and 1 are the bytes at the strip offsets that a walk of the first four IFDs gave (8 and 2,105,530),
  and each IFD found for a far frame carries the time stamp its page number gives, at the 20.005 ms a frame
  that the first and the last page are apart:

  | frame | box | IFD found at | DateTime of that IFD | stamp / 20.005 ms | values | bytes, time |
  |---|---|---|---|---|---|---|
  | 0 | rows 0:256 | 2,097,160 | 17:16:27.994 | 0 | 353 to 472 | 0 (held from open) |
  | 1 | rows 0:256 | 4,202,682 | 17:16:28.014 | 1.0 | 375 to 480 | 2,097,152, 13 s |
  | 504 | rows 384:640 | 1,063,243,026 | 17:16:38.076 | 504.0 | 376 to 481 | 3,145,728, 37 s |
  | 777 | rows 0:256 | 1,638,030,330 | 17:16:43.538 | 777.0 | 355 to 464 | 3,145,728, 65 s |
  | 1008 | rows 700:1000 | 2,124,388,818, next 0 | 17:16:48.159 | 1008.0 | 375 to 473 | 0 (held from open) |

  Open cost 3,136,042 bytes (three blocks, the last one short) and 65 s. The values are those of the record's
  low-SNR images (camera offset about 400). Each read was one request; nothing was staged.
- `harness crop --n 4` on the example binding, as the mia-data worker runs it: 4 crops made, none rejected, no
  errors or warnings, 13,619,778 bytes in 6 min 12 s (the four boxes 2, 3, 3 and 2 blocks, one request each),
  `source_access` `chunk`, `voxel_size_nm` 400.933. The
  crops are of frames 45, 389, 529 and 699; the PNGs show dim cells in camera noise, rows in place. `harness
  verify` finds every crop's files complete and reports one error a crop, `crop.json has no licence`: the
  Record block of the issue carries no licence, so the test record has none.
- On local files over the harness's range server, 12 tests: a file written in the layout above (pixels, IFD,
  XML of varying length, strip tables, a `number-of-planes` of 2000) and read back equal to the array written
  and to tifffile's pages (open costs at most three GETs and one HEAD; every read of a frame one GET at most;
  boxes, single rows and columns, stepped and reversed selections, empty ones, a range of t; a second open and
  repeated reads cost nothing), strips of 4, 7 and all rows, uint8, uint16, uint32, big-endian, files of one,
  two and three pages, the calibration on, off, in nm, microns and a unit that is no length, files that tifffile
  writes a page a call with each IFD before its pixels (uint16, int16, float32, float64, BigTIFF), a harness
  without `read_many`, and a host without Range. A file cut short, IFDs that lie together, an ImageJ z stack,
  deflate, RGB, a zip member, two urls and a file that is no TIFF each raise as described above.
- `ci/check_pr.py` passes on the commit.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
