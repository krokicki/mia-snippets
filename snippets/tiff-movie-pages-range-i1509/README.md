# tiff-movie-pages-range-i1509

Reads **one multi-page TIFF movie at a plain http URL as one array with a t axis** (`tyx`): every page of the
file is one frame, in page order. The file is read by range and never staged, however long it is (the tested
movies are 1.5 to 5.3 GB). The URL may have any name; nothing is taken from it (Zenodo's
`.../files/<name>/content` does not end in `.tif`).

- **Axes** `tyx`. **Shape** `(pages, rows, columns)`, the pages counted in the file.
- **dtype and values** as stored, in the native byte order; nothing is converted.
- **A read names one frame** (`t` is an index, SPEC §2) and fetches the rows it covers of that frame, then cuts
  the columns: `access` is `chunk`.
- Classic TIFF or BigTIFF, either byte order, grey pages (one sample, 8 to 64 bits, whole numbers or floats)
  stored raw in strips. A last strip that is padded to the length of the others is read (its rows are its
  first bytes).

## The order of the frames

Frame `t` is page `t` of the file: the `t`-th IFD of the chain, the order the pages were written in. Nothing is
sorted and nothing comes from a name. Where the file says more, it is checked at open:

- an **ImageJ** header must call the pages frames (`images=N`, `frames=N`) and count as many as the file has;
- where ImageJ **labels** every page with its time (`t:31/3020 - name`), the times must count up with the pages.

A file with no description says nothing of its pages. That they are frames, and not z planes, is then the
binding's statement, from the record; the order is still the page order, which is all such a file has.

## How the file is read

A TIFF has no table of its pages: each IFD names the next. Where the IFDs lie decides what an open costs, and
the second and third IFD show which of two layouts the file has.

1. **The IFDs lie together** (ImageJ: IFD 0 at the start, every page's pixels, then the IFDs of pages 1.. at
   the end of the file). The IFDs of pages 1 and 2 are nearer than a page is long. All of them are read at
   open, in file order, and the pages are counted; each must be a page like page 0 (size, bits, sample format,
   raw strips). For the tested ImageJ movies that is the file's first block and its last: 2,960 pages, 1.8 MB.
2. **Each IFD lies beside its page, evenly spaced** (plain files as MATLAB-based pipelines write them through
   libtiff: a page's strips, its IFD, its strip tables, the next page's strips, ...). Walking that chain would
   be a request per page. Instead the distance from IFD 1 to IFD 2 is the spacing; the last IFD the file has
   room for at that spacing gives the page count; and that IFD is read: it must be a page like page 0 and end
   the chain (next IFD 0), and IFD 2 must name the IFD one spacing on. Page 0 may lie at any distance from
   page 1. Later, a read of frame `t` reads that frame's IFD where the spacing puts it and checks it before it
   uses it: a page like page 0 that names the next IFD exactly one spacing on (none for the last). The rows
   are then taken from the strip offsets that IFD itself gives, never from a computed place.

Anything else raises at open with what was found: IFDs that are neither together nor evenly spaced are not
walked and the file is not staged.

## What it refuses, with what the file has in the message

- an ImageJ stack whose header gives `slices` or `channels` above 1, or `frames` that is not `images`; an
  ImageJ stack kept behind one IFD (ImageJ's way past 4 GB): the header then counts more pages than the file;
- a header or tifffile shape that counts another number of pages than the file has;
- an **OME-TIFF** (OME-XML in page 0's description), and a tifffile shape with more than one number before y
  and x or with a named axis that is not T, I or Q;
- compressed, tiled, palette or colour pages, a page with another orientation than top row first, pages that
  differ from page 0 in size or type;
- IFDs that are neither together nor evenly spaced, page labels whose times do not rise;
- a zip member or a glob, several urls, a file that is not a TIFF, a host that serves no byte ranges.

## Voxel size

`y` and `x` in nm from an ImageJ header's `unit` with the `X/YResolution` tags, where the file has them. Else
`None`: none of the tested files states a pixel size (no resolution tags, no `unit`).

## Params

None. One file, every page, page order: there is nothing to choose, and a binding that sets a param is
refused by the loader. What the file offers is in the opened array (`shape[0]` is the number of frames) and in
the errors above; nothing needs `harness describe`.

## When to bind it

A record with time (`2D+t`, axes `tyx`) whose files are uncompressed multi-page TIFFs at plain URLs, one frame
per page, too long to stage. Each file is a movie of its own and is bound as a raw (or label) of its own. A
percent sign in a file name is written `%25` in the url.

It supersedes `tiff-pages-staged-frame-i853`, as the issue asks: that one presented one time point (`params.t`,
array `yx`) and staged the file whole.

## Known limits

- One file per array; a movie split over several files is not joined.
- Only t: no `axes` override, no channels or z in the pages, no dtype conversion.
- The evenly spaced index reads four IFDs at open (0, 1, 2 and the last). A page that is out of place between
  them is found when that frame is read (the read raises), not at open.
- A file whose IFDs are neither together nor evenly spaced is refused, not staged.
- ImageJ calibration units other than nm, µm, mm, cm and m are treated as unknown.
- That frame i of a lowSNR file is frame i of its highSNR file is not something this reader can state for the
  plain files: they carry no frame numbers. See below.

## Example

`examples/zenodo-22348557-deepphd-two-photon-snr-pairs.yaml`: one lowSNR/highSNR pair of each of the deposit's
four subsets, eight movies, all under `raw` (the record has no masks; a pair is a restoration pair).

What the files are, read through the harness's `io` from zenodo.org:

| file (pair) | container | pages | page | layout |
|---|---|---|---|---|
| Neutrophil-04 (1.55 GB each) | classic TIFF, big-endian, ImageJ 1.53c `images=2960 frames=2960` | 2,960 | 512 x 512 uint16, one strip | IFD 0 at 8, description and 2,960 page labels in the first 373 kB, pixels, IFDs 1..2959 in the last 373 kB, 126 bytes each |
| Neuropil-01 66 mW (3.16 GB each) | classic TIFF, little-endian, no description | 6,500 | 490 x 490 uint16, 55 strips of 9 rows, the last padded | strips, IFD, strip tables; IFDs 485,678 bytes apart; 8 + 6500 x 485,678 is the file size |
| Spine-4 (5.35 GB each) | BigTIFF, little-endian, no description | 6,500 | 432 x 944 uint16, 87 strips of 5 rows, the last padded | the same, IFDs 822,908 bytes apart |
| Zebrafish-02 (3.81 GB each) | BigTIFF, little-endian, no description | 9,800 | 400 x 479 int16, 45 strips of 9 rows, the last padded | the same, IFDs 388,946 bytes apart |

Also opened and read the same way, not in the binding: the Neutrophil-01 pair (ImageJ, 5,706 pages of
512 x 512 uint16, 2.99 GB each), and the headers of Neuropil-06 66 mW (BigTIFF, 4.72 GB) and Neuropil-06 50 mW
(classic, 3.16 GB), which have the Neuropil-01 layout.

`harness smoke` of the example, in a fresh workspace:

```
{"ok": true, "shapes": {"raw": [[2960, 512, 512], [2960, 512, 512], [6500, 490, 490], [6500, 490, 490],
 [6500, 432, 944], [6500, 432, 944], [9800, 400, 479], [9800, 400, 479]], "labels": []},
 "warnings": ["raw 6: dtype int16 is not the record's ['uint16']", "raw 7: dtype int16 is not the record's ['uint16']"],
 "errors": [], "bytes_fetched": 20086116}
```

20 MB of 27.7 GB. The two warnings are the Zebrafish movies, which are int16 as the record's notes say. The
command took 232 s, nearly all of it waits: it made 32 requests that were answered (8 HEAD, 24 ranges), and
zenodo.org answered 66 more with 429, in the minutes after the checks below had used up its rate limit window.
The Neutrophil-04 pair alone, before them, took 29 s.

Checked on the real files through this snippet:

- each array is `tyx`, the file's dtype, `voxel_size_nm` None, `access` chunk, with the shapes above; the two
  files of a pair have the same shape;
- frames 0, 1 and 2 of every file, each whole, as a 200 x 200 patch and as a reversed stepped column, equal
  what `tifffile` decodes from the same page over the same range-backed file (it walks the chain to them); in
  the ImageJ files also the middle and the last frame, against the place ImageJ's contiguous layout puts them;
- a 200 x 200 patch of frames 0, 1, 2, the middle and the last one costs 1 to 3 MiB per file beside the open;
  an open costs 1.8 to 3.3 MB, two to four of the harness's 1 MiB blocks (ImageJ: the first and the last;
  the others: the header with IFD 0, IFDs 1 and 2, the last IFD);
- a read without `t`, with a slice for `t`, with `t` out of range or naming `z` raises and says why;
- `harness crop --n 4` (seed 1) wrote 4 crops, none rejected: Spine-4 lowSNR frames 362 and 3116, Spine-4
  highSNR frame 5718 and Neutrophil-04 lowSNR frame 2118 (26,377,572 bytes fetched, 254 s, again mostly 429
  waits). `harness verify` finds the PNGs and boxes in order; its only error is `crop.json has no licence`,
  because the issue's Record block carries no `license`. The crops show sparse bright structure in shot noise,
  as single two-photon frames at low SNR should, with no sheared or repeated rows.

For a person, from the same look at the files:

- **Frame correspondence within a pair.** The Neutrophil files say it themselves: the lowSNR and the highSNR
  file label their pages with the same times, `t:31/3020` on page 0 to `t:2990/3020` on page 2959, so page i
  of both is time 31 + i of one 3,020-frame acquisition (Neutrophil-01: `t:31/5766` to `t:5736/5766` in
  both); and a lowSNR frame correlates with the highSNR frame of the same index at 0.21 to 0.32, against 0.03
  to 0.07 half a movie away. The Neuropil, Spine and Zebrafish files carry no frame numbers, and their content
  hardly shows it either: a lowSNR frame correlates with the highSNR frame of its index (Neuropil 0.09 to
  0.10, Spine 0.06 to 0.08, Zebrafish 0.46 to 0.52) about as well as with one half a movie away (0.09 to 0.10,
  0.07 to 0.09, 0.42 to 0.47), because what the two share is the static structure. For those pairs frame i to
  frame i rests on the equal page counts and the shared names, as the record says (`alignment_notes`: assumed,
  not documented).
- The Neutrophil labels name the source `..._30Hz_lowSNR.tif` while the deposited file name says `10Hz`; the
  deposited movies are frames 31 to 2,990 of 3,020 (Neutrophil-01: 31 to 5,736 of 5,766).
- The highSNR movies clip: Spine-4 highSNR reaches 62,523 in every frame looked at, Zebrafish-02 highSNR
  32,767 (the int16 maximum), Neutrophil-01 highSNR 65,435.
- Zenodo limits requests per minute: opening one movie took 13 to 30 s here, mostly waits the harness makes
  for the rate limit window.

Checked against files written for the purpose, over the harness's local range server, through the loader and
the real `IO` (17 tests, not part of the pull request since it may add only the snippet): the libtiff/MATLAB
layout (strips, IFD, tables) in classic and BigTIFF, both byte orders, uint8, uint16, int16 and float32, padded
and unpadded last strips, 1 to 40 pages, one strip and many, at most four blocks at open and three for a
64-row read of a 2 MiB frame; the ImageJ layout (IFDs at the end, page labels) in both byte orders; whole
frames, patches, stepped, reversed and empty slices, single rows and pixels against the source; ImageJ `TYX`
written by tifffile with its voxel size; plain, BigTIFF and shaped tifffile stacks; refused: ImageJ `slices`
and `channels`, a header that counts another number of pages, `frames` that is not `images`, labels whose
times fall, a one-IFD stack of many images, deflate, tiles, RGB, a shaped `ZYX` and `[3, 3, y, x]`, OME-TIFF,
uneven spacing, bytes behind the last page, pages of mixed size, a page whose IFD names another next IFD or
another size (found at the read of that frame), a zip member, two urls, a param, a file that is not a TIFF,
a server that ignores Range.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
