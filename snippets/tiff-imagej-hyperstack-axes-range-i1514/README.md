# tiff-imagej-hyperstack-axes-range-i1514

Reads one ImageJ hyperstack TIFF, whole, as **one array whose axes before y and x are the counts of the ImageJ
header**, named by the header or, where the header names them wrongly, by the binding. It is read by range
and never staged.

It was written for Zenodo 21528406 (Cut-Detector, HeLa cell divisions): `test_data.tif`, 2,787,949,505 bytes,
a classic big-endian TIFF written by ImageJ 1.53t with 792 uncompressed uint16 pages of 1100 x 1600. Page 0's
description says

```
ImageJ=1.53t
images=792
channels=3
slices=264
hyperstack=true
```

and names no frames, so the file calls itself a z stack of 264 planes and 3 channels. The record is 2D+t: the
264 "slices" are time points, one every 10 minutes. ImageJ writes `slices=N` for any stack
whose frames nobody set, so this is a common way for a time-lapse to be saved. With `axes: tcyx` the file is
one array with a t axis, `(264, 3, 1100, 1600)`, every frame in it.

Readers that take the axes from the header as it stands present this file as `zcyx`, a stack whose planes are
frames, or refuse it; `tiff-zip-member-timepoint-dtype-i1147` reads one time point of it (`cyx`), which a
record with time is not bound to (SPEC §2). `supersedes` is null: that reader also reads what this one refuses
(compressed pages, OME-TIFF, a dtype change), and a superseded snippet is hidden from every binding.

## What it reads

| | |
|---|---|
| file | one TIFF or BigTIFF, either byte order, with an ImageJ description in page 0 (`ImageJ=...`) |
| urls | exactly one: a plain http(s) URL, or a zip member `<zip url>::<member>` |
| pages | grey (one sample), stored raw in strips of whole rows, 8 to 64 bit whole numbers or floats |
| array | the leading axes the header counts above 1, in page order, then `yx`; the file's dtype, native byte order |

**The axes and their order are the file's.** ImageJ keeps one page per image and counts them channels fastest,
then slices, then frames:

```
page = (frame * slices + slice) * channels + channel
```

The array has an axis for each of `frames`, `slices`, `channels` that is above 1, in that order, so the
header's own names give `tzcyx`, `tcyx`, `tzyx`, `zcyx`, `tyx`, `zyx`, `cyx` or `yx`. Index i on an axis is the
i-th frame, slice or channel of the formula above: an index in the file. Nothing is sorted and nothing is taken
from a name. `frames x slices x channels` must be `images`, and the file must hold exactly that many pages.

**The frames come in page order.** With `axes: tcyx` on the Zenodo file, frame t is the file's slice t: pages
3t, 3t+1 and 3t+2 are its three channels. That the slices are the time points in the order they were taken is
what the record says of the file (2D+t, 264 time points 10 minutes apart, 3 channels); the file's own header
has no word of time, and its pages carry no labels. The reader checks what the file can show: the counts
against the pages. Measured on the file, one 256 x 256 box of channel 2 at slices 128 to 133, 180 and 250
against slice 130: the correlation is 0.53, 0.68, 1, 0.71, 0.53, 0.18, then 0.10 and 0.05, falling with the
distance as successive time points of one field do. For a label file read with the same snippet, frame i of the label is frame i of its raw
when both files count the same frames in their page order.

## Params

`axes` (optional): renames the file's axes. One letter of `t`, `z`, `c`, each once, for each header count
above 1, in the file's order (frames, slices, channels), then `yx`.

- It **renames, never reorders**: the first letter names the file's first axis. `tcyx` on a file with
  `slices=264, channels=3` calls the slices t and leaves the channels c.
- Without it the array has the header's own names.
- It is needed when the header counts its images under no name (`images=N` alone).
- How to choose it, without any other tool: bind the file with no params or a wrong value and read the error
  of `harness smoke`. It gives the header's counts, the file's axes with their lengths, and every value that
  fits, e.g.

  ```
  params.axes 'tyx' does not fit: the ImageJ header says images=792, slices=264, channels=3: its pages count
  slices=264 x channels=3, channels fastest (page 0 is 1100 x 1600 uint16, stored raw), so the file's axes
  before y and x are z=264, c=3, in that order, and without params.axes the array is 'zcyx'. params.axes
  renames them and takes one letter of t, z, c for each, each once, then yx: 'tzyx', 'tcyx', 'ztyx', 'zcyx',
  'ctyx', 'czyx'. It reorders nothing: the first letter names the first axis. ...
  ```

  Which name is right comes from the record: a 2D+t record whose planes are a fixed interval apart says the
  slices are t. The binding gives the reason.

## What it costs

**Open** asks for the file's length, its first 1 MiB block (the first IFD and the description) and the place
where the other pages' IFDs lie. ImageJ and tifffile leave them together behind the pixels (138 bytes a page in
the Zenodo file: 109 kB for 791 pages), so that is the file's last block. Every IFD is read at open: each must
describe a page like page 0 (size, dtype, raw strips of whole rows), and their number must be the header's
`images`. No pixel is read. A file whose IFDs lie between its pages is walked only as far as a read needs (a
request for each IFD that is not within 1 MiB of the one before), and a header that counts fewer pages than
such a file holds raises at the read that gets to the last page it counts. An ImageJ stack too long for 32-bit offsets has one IFD and its pages one behind the other
from page 0's offset, as ImageJ writes it; its pages are counted against the file's length.

**A read** names one frame (`t` is an index; `c`, `z`, `y`, `x` an index or a slice) and asks, in one call of
`io.read_many`, for the rows its box covers of each page it names, full width, at the offsets that page's own
IFD gives. The columns are cut from the rows. `access` is `chunk`. The values are the file's; a big-endian
file is returned in native byte order with the dtype unchanged.

Measured on `test_data.tif` (`io` asks in blocks of 1 MiB):

| | bytes |
|---|---|
| open | 1,883,073 (the first block and the last 834,497 bytes) |
| a 256 x 256 box of one frame, all 3 channels (3 x 819,200 bytes of rows) | 4 to 5 MiB |
| `harness smoke` on the example | 1,883,073 (its box lies in the first block) |

Three such boxes (frames 1, 131 and 263) were compared with tifffile's decoding of pages 3t to 3t+2 and are
equal.

A stored zip member is read the same way through `io.open`. A deflated member, or a host that ignores Range,
is fetched whole with `io.fetch`, and `access` is then `file`.

## Voxel size

From ImageJ's calibration: `unit` (nm, micron, um, µm, mm, cm, m) with XResolution and YResolution (pixels per
unit), and `spacing` for an axis presented as z. `None` when the file does not state all of the array's
spatial axes. The Zenodo file states no unit and no resolution, so its `voxel_size_nm` is `None`; the record's
225 nm comes from the paper.

## Limits

- One file is one array. Channels are not named or chosen here: the array keeps its c axis.
- Refused, with what the file is: pages that are compressed, tiled, palette or colour (RGB); pages that differ
  from page 0; a header whose counts are not its `images`, or not the number of pages the file holds; a file
  without an ImageJ description (OME-TIFF, a tifffile shaped TIFF, a plain multi-page TIFF).
- ImageJ's page labels (tags 50838/50839) are not read: the page order is taken from the header's counts.
- The 7z training archives of the Zenodo record (crops with one class per crop) are not this reader's.
