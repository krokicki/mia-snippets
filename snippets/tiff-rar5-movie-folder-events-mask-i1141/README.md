# tiff-rar5-movie-folder-events-mask-i1141

Reads **one movie folder of a RAR 5 archive**: a folder that holds a movie as one single-page TIFF per frame,
with the cell mask and the ImageJ Results table of events that were made on it. Written for issue 1141 (Zenodo
11204932, TIRF movies of lysosomal exocytosis, the training and robustness sets of ExoDeepFinder), whose two
archives of 20 GB each hold 210 such folders:

```
Training Dataset/TIRF 200213 VAMP7 Nocodazole_Cell1avant/
  Cell1avant.nd                  416 B    MetaMorph's description of the acquisition (not read)
  Cell1avantMask.tif             120 kB   uint8, 0 and 255, one plane on the frames' grid
  Cell1avant_t1.TIF ... _t1001   239 kB   uint16, one page each, written by MetaMorph
  ResultsCell1avant.txt          16 kB    ImageJ Results table, one row per exocytosis event
```

One snippet presents all three on the same grid, `zyx` with **the frames as z** (an `Array` has no time axis),
so that a mask and a table pair with their movie:

| `array` | what | dtype | for |
|---|---|---|---|
| `frames` (default) | frame k is the member with the k-th smallest number after `_t` (`t9` before `t10`) | as stored | raw |
| `mask` | the folder's one mask plane, the same on every frame | as stored | a `binary` label |
| `events` | one pixel per row of the table, on the frame its `Slice` names, holding the row's number | uint32 | a points label (`instance`) |

## Params

- **`folder`** (required): the full name of the folder that directly holds the frames, as the archive has it,
  without a slash at its end: `Training Dataset/TIRF 200213 VAMP7 Nocodazole_Cell1avant`. `urls` holds one url,
  the archive's plain url; `<url>::<member>` is refused, since the harness reads that form as a zip member.
  **How to choose it:** bind any value. When `folder` is missing or names no folder of frames, the error lists
  every folder of the archive that holds frames with its number of frames (`'<folder>': 1001; ...`); copy one.
  `harness list` and `harness describe` do not read RAR and are not needed.
- **`array`** (optional): `frames`, `mask` or `events`; another value raises with these three. **How to choose
  it:** leave it out for the raw; give `mask` and `events` to the labels that pair with it, with the raw's
  `folder`. A folder that has no mask or no table (or several) raises, naming the folder's files that are not
  frames, so a movie without one is bound without that label.

A movie is one raw entry, and each of its labels one entry with `pairs_with`. A binding may name every movie of
an archive.

## What it reads

- **Frames.** The folder's files named `<stem>_t<N>.TIF` (or `.tif`, `.tiff`), one stem per folder; a folder
  with frames of several stems, or two frames of one number, raises. Frame k (from 0) is the one with the k-th
  smallest N, whatever the order of the names. Each is a TIFF of one grey page (one sample per pixel, not
  palette, any compression tifffile decodes); another layout raises with what the file has. The grid and dtype
  are those of the first frame, read at open; a frame read later that differs raises. Values are the stored
  samples, native byte order.
- **Mask.** The folder's one file that is not a frame, ends in `.tif` or `.tiff` and has `mask` in its name
  (any case). One page of the frames' shape, one unsigned integer per pixel; anything else raises (a mask of
  another shape is not resized, a float mask is not converted). It is returned as the samples it stores (0 and
  255 here) on every frame. How a file says its samples are shown is not applied: the masks here are ImageJ
  binary images with an inverting LUT, written either as `MINISWHITE` or as a palette whose colour map is a
  falling grey ramp (index 0 white, 255 black), and in both the stored 255 is the cell. Measured on the first
  frame of three movies, mean raw where the mask is 255 against where it is 0: 11038 / 2405 (`MINISWHITE`,
  `..Nocodazole_Cell1avant`), 5971 / 660 and 594 / 523 (palette, `..Rectangles pattern 4_Cell1` and `_Cell4`).
- **Events.** The folder's one `.txt`: an ImageJ Results table, tab-separated text with a line of column names
  (the first, unnamed, is the row counter) and a row per event:

  ```
   	Area	Mean	StdDev	Min	Max	X	Y	Feret	IntDen	RawIntDen	Slice	FeretX	FeretY	FeretAngle	MinFeret
  1	0	30139	0	30139	30139	310	190	0	30139	30139	6	310	190	0	0
  2	0	11115	0	11115	11115	255.500	189.500	0	11115	11115	8	255	189	0	0
  ```

  `X`, `Y` and `Slice` are read by name and must each be named once; no other column is read. A row marks the
  pixel **row floor(Y), column floor(X) of frame Slice - 1** with its number in the table (1 for the first row,
  counted here, not read from the first column). Every row is checked at open, and the open raises, naming the
  line, on a row with another number of cells, an `X`, `Y` or `Slice` that is not a finite number, a `Slice`
  that is not a whole number from 1 to the number of frames, or an `X` or `Y` outside `0 <= X < width`,
  `0 <= Y < height`: **no event is clipped into the movie or dropped**. Where two rows mark the same pixel of
  the same frame the pixel holds the later row's number (it did not happen in the tables read, below). A table
  is placed only on a movie whose frames are numbered 1 to n without a break, since `Slice` counts the frames
  of the stack as ImageJ loaded it.
- **How the table's reading was settled.** Neither the files nor the record say whether `Slice` counts from 0
  or 1 or which of X and Y is the column. The table's `Mean` is the intensity ImageJ measured at the point, so
  it was compared with the frames: for the first 24 rows of `ResultsCell1avant.txt`, `Mean` equals the stored
  sample at `[Slice - 1][floor(Y), floor(X)]` in 24 of 24 (30139, 11115, 22895, ...), and the frames before
  and after and the transposed pixel hold other values. `FeretX` and `FeretY`, where ImageJ repeats the point
  as whole pixels, are `floor(X)` and `floor(Y)` (255.500 -> 255).
- **Axes and shape.** `zyx`, (number of frames, rows, columns), for all three arrays; a movie of one frame has
  a z of length 1.
- **Voxel size.** `x` and `y` from `XResolution` / `YResolution` when the first frame's `ResolutionUnit` is
  centimetre, else `None`. The tested frames state 72 pixels per inch (a print density) and MetaMorph's
  calibration `1.0 pixel`, so they give `None`; the 160 nm of the Zenodo description is in no file.
- **Access.** `plane`: a region of a frame costs that frame's member, unpacked whole (184 kB packed here,
  0.1 s) and checked against the CRC-32 of its header, and no other. The last 32 decoded frames are kept. The
  mask and the table are unpacked once per movie.

## The archive: what an open costs

A RAR 5 archive keeps each file's header in front of its data, so finding a member means walking every header:
`tiff-stack-rar5-member-i707` did, on every open, which cost 142 MB and 40 minutes on `Training Dataset.rar`
(120,483 files). This snippet does three things about it.

- **One index per process.** The first array of an archive builds the index (14 s for 120,000 headers); every
  later array of that archive, in the same `harness` run, uses it.
- **The quick-open record, and only the gaps that matter.** WinRAR writes copies of the file headers into a
  record at the archive's end (15.4 MB of `Training Dataset.rar`, 13.1 MB of `Robustness dataset.rar`), which
  the main header's locator points to. It leaves some headers out: here those of the `.nd` files and of most
  masks and tables (310 of 120,483). Each copy says where its header and data end, so the bytes between that
  place and the next copied header are a **gap** holding the headers left out (121 gaps, 462 kB together, in
  `Training Dataset.rar`). Opening a folder reads the gaps that have a file of the folder before or behind
  them, two per movie, and finds its `.nd`, mask and table there. The other gaps are read, all of them once,
  only before an error that says what the archive or a folder holds, so that the list is complete.
- **Few requests.** Zenodo answers most range requests with 429 and `io` waits, so time goes with the number
  of requests, not with bytes. What an open needs (the folder's gaps and its first frame) is asked for in one
  read where the pieces lie within 1 MiB of each other. A movie's open is then two requests (the folder's start
  and its end, 2 to 3 MiB), and the end of one folder is the start of the next.

An archive without a quick-open record (or with one whose copies overlap) is one gap: its headers are walked
once per process, each read at its place, which for an archive of small members costs most of the archive.

Measured from an empty cache, every movie of both archives opened as `frames`, `mask` and `events` (the mask's
first plane read): 2,434 s and 298 MB for all 210, of which the 120 of `Training Dataset.rar` took 1,287 s
and 165 MB, the record included. Nearly all of that time is `io` waiting on Zenodo's 429s; with the bytes in
the cache the same 630 opens take 63 s.

## The RAR 5 reader

The decoder is that of `tiff-stack-rar5-member-i707` (a snippet imports no other, so it is repeated here):
headers with a CRC-32 each, checked; compressed members of methods 1 to 5, compression version 0, any
dictionary size (Huffman-coded LZ77 with the four last distances and the delta, x86 and ARM filters); stored
members read in place. A member is unpacked whole and compared with the CRC-32 of its header. Refused, with the
reason: a RAR 4 archive, a volume of a multi-volume archive, encrypted headers, and for a member a solid
archive, encryption, compression version 1 (RAR 7) or an unknown size. A frame or mask over 1 GiB and a table
over 64 MiB are refused.

## Known limits

- A folder's files are taken to lie together in the archive, as WinRAR writes them. A file of the folder that
  the quick-open record leaves out and that lies away from the folder's other files is seen only once every
  gap has been read (before an error), so a stray second table or frame stored elsewhere goes unnoticed.
- One movie per folder, frames named `<stem>_t<N>`; no multi-page TIFF, no channels, no z stack.
- An event is one pixel on one frame: the table gives a position and a frame (the event's first), no extent
  and no duration. Background means no row of the table, and a mask is not applied to the events.
- The mask is as deposited: per the Zenodo description holes are not filled and the outside is not cleared
  (fragments outside the cell), and its nonzero value is 255.
- Time: the unpacker is pure Python, about 0.1 s for a frame of 239 kB. Reading a whole movie is 1001 members
  (166 MB of the archive).
- A host that does not serve ranges is not read (`io.open` raises).
- Stored members, an archive without a quick-open record, records that copy all, some or none of the headers,
  and the refusals of tables, masks and folders were tested on small archives of stored members written for
  the test; the real archives are compressed (method 3) with a record. The x86 and ARM filters did not occur.

## Example

`examples/zenodo-11204932-tirf-exocytosis-events.yaml`: six of the 210 movies, two of `Training Dataset.rar`
(19,969,810,950 bytes, 120,483 files in 120 folders) and one of each of the four sub-datasets of `Robustness
dataset.rar` (19,710,882,762 bytes, 90 folders), each with its mask and, but for the CD63 movie, its events.
Both archives are RAR 5, not solid, method 3, with a quick-open record.

What the archives hold, every one of the 210 folders opened through the snippet as `frames`, `mask` and
`events`:

- **Frames.** Every folder has one stem and 1001 frames numbered 1 to 1001, uint16, uncompressed, written by
  MetaMorph; 142 different grids from 131 x 221 to 512 x 512.
- **Masks.** Every folder has one `<stem>Mask.tif` on its movie's grid, uint8 with the values 0 and 255; 165
  are `MINISWHITE` and 45 are palette files. The 255 cover 8 % to 60 % of the frame.
- **Tables.** Every folder has one `Results<stem>.txt`. 201 are ImageJ Results tables, and every row of them
  lies in its movie: 30,717 events, 0 to 1,440 a movie, none refused. On 22 pixels two rows meet. The nine
  tables of `Robustness dataset/CD63/` other than `..._Cell7`'s are not ImageJ Results tables: their columns
  are `time, x, y, time, A, θ, A normalized`, with no `Slice`, and the snippet refuses them, naming these
  columns; those movies are bound without events.
- `harness smoke` from an empty cache: ok, 6 raws and 11 labels of equal shapes, 43,472,336 bytes fetched (the
  two records are 28.5 MB of them), 8 min 44 s. `harness crop --n 4`: 4 crops, none rejected for content or
  labels, 48,715,216 bytes, 330 s; in the overlay the mask's border follows the cell's edge. `harness verify`
  passes the 4 with a record that carries the licence (CC-BY-4.0); the Record block of the issue has no
  `license` field, and with it alone verify's one finding per crop is `crop.json has no licence`.
- The issue's order of reads was made on `..Nocodazole_Cell1avant`: frame `_t1`, the mask, the table, then
  frames 8 and 9, which are `_t9` and `_t10`, and frame 1000, `_t1001`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
