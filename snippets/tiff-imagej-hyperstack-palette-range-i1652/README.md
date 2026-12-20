# tiff-imagej-hyperstack-palette-range-i1652

Reads one ImageJ hyperstack TIFF, whole, as **one array whose axes before y and x are the counts of the ImageJ
header**, named by the header or, where the header names them wrongly, by the binding. Its pages are grey **or
palette**, and the array holds what they store: a ColorMap is never applied. It is read by range and never
staged.

It was written for Zenodo 5864646 (breast cancer cells migrating collectively, the TrackMate-Cellpose
tutorial): `BreastCancerCells_multiC.tif`, 289,457,066 bytes, a classic big-endian TIFF written by ImageJ 1.53f
with 276 uncompressed uint8 pages of 1024 x 1024. Page 0's description says

```
ImageJ=1.53f
images=276
channels=3
frames=92
hyperstack=true
mode=composite
unit=\u00B5m
finterval=10
tunit=min
```

and every page is photometric PALETTE with a ColorMap. That is how ImageJ saves an 8-bit image shown through a
colour LUT: the pixels are the measured values, and the ColorMap is the LUT a viewer shows them through (here a
ramp from black to red, the LUT of the composite's first channel; all 276 pages point at the one table at byte
364). The file is presented as one array with a t axis, `tcyx (92, 3, 1024, 1024) uint8`, every frame in it.

`tiff-imagej-hyperstack-axes-range-i1514` is the reader of this layout and stops at the palette pages ("reads
grey pages of y x pixels"), as `tiff-imagej-shaped-movie-i1458` does; the readers that return palette indices
take a file per plane and no channel axis. This snippet is i1514 with palette pages read as well, and
**supersedes it**: on grey pages it is the same code and gives the same array from the same bytes (compared on
i1514's own tested file, see *Checked*), so the catalog keeps one reader of the layout. i1514's bindings stay
on i1514.

## What it reads

| | |
|---|---|
| file | one TIFF or BigTIFF, either byte order, with an ImageJ description in page 0 (`ImageJ=...`) |
| urls | exactly one: a plain http(s) URL, or a zip member `<zip url>::<member>` |
| pages | one sample a pixel, stored raw in strips of whole rows: grey (MINISBLACK, MINISWHITE), 8 to 64 bit whole numbers or floats, or palette (PALETTE with a ColorMap of 3 x 2^bits values), unsigned 8 or 16 bit |
| array | the leading axes the header counts above 1, in page order, then `yx`; the file's dtype, native byte order; the stored values |

**The axes and their order are the file's.** ImageJ keeps one page per image and counts them channels fastest,
then slices, then frames:

```
page = (frame * slices + slice) * channels + channel
```

The array has an axis for each of `frames`, `slices`, `channels` that is above 1, in that order, so the
header's own names give `tzcyx`, `tcyx`, `tzyx`, `zcyx`, `tyx`, `zyx`, `cyx` or `yx`. Index i on an axis is the
i-th frame, slice or channel of the formula above: an index in the file. Nothing is sorted and nothing is taken
from a name. `frames x slices x channels` must be `images`, and the file must hold exactly that many pages.

**The frames come in page order.** In the Zenodo file frame t is pages 3t, 3t+1 and 3t+2, its three channels.
The header names the frames itself (`frames=92`, `finterval=10`, `tunit=min`), so no param is needed. For a
label read by another snippet, frame i of the label is frame i of this raw when the label counts the frames of
this file from 0 in page order, as a TrackMate document made on it does (*Checked*).

**The values are the stored ones.** A palette page's pixels are returned as they lie in the file, and its
ColorMap is never applied: under a display LUT the stored value is the measured intensity, and the colour is
only how ImageJ shows it. A grey page is returned as stored too (MINISWHITE is not inverted). Pages may be grey
and palette in one file.

**A ColorMap is looked at, to tell a LUT from a colour table.** The pixels of an indexed-colour picture
(ImageJ's *8-bit Color*, a converted GIF or RGB) are palette indices as well, but they name table entries and
measure nothing, and a TIFF does not say which kind it is. So each ColorMap is read (1.5 kB; one that several
pages share once) and must be one ramp: each of red, green and blue rises, falls or stays all the way along the
stored value. ImageJ's Red, Green, Blue, Grays, Cyan, Magenta and Yellow LUTs and an inverting LUT are that.
A ColorMap that turns raises with what it shows, until the binding says it is a display LUT
(`colormap_is_lut`). ImageJ's own per-channel LUTs (tags 50838/50839) are not read: every page of a composite
carries the first channel's LUT as its ColorMap, which is why the green channel's pages point at a red ramp
here.

## Params

No param needs any other tool: each one that is missing or does not fit raises with what the file offers.

`axes` (optional): renames the file's axes. One letter of `t`, `z`, `c`, each once, for each header count
above 1, in the file's order (frames, slices, channels), then `yx`.

- It **renames, never reorders**: the first letter names the file's first axis. `tcyx` on a file with
  `slices=264, channels=3` calls the slices t and leaves the channels c.
- Without it the array has the header's own names, which is right where the header names its frames (the
  Zenodo file: `channels=3, frames=92` is `tcyx`).
- It is needed when the header counts its images under no name (`images=N` alone), and where a time-lapse was
  saved with its time points as slices (`slices=N` and no `frames`: what ImageJ writes when nobody set them).
- How to choose it: bind the file with no params or a wrong value and read the error of `harness smoke`. It
  gives the header's counts, the file's axes with their lengths, and every value that fits, e.g.

  ```
  params.axes 'tyx' does not fit: the ImageJ header says images=276, frames=92, channels=3: its pages count
  frames=92 x channels=3, channels fastest (page 0 is 1024 x 1024 uint8, stored raw, its values indices under
  a ColorMap that shows stored 0 as rgb (0, 0, 0) and stored 255 as rgb (255, 0, 0), each of red, green and
  blue rising, falling or constant between them: a display LUT), so the file's axes before y and x are t=92,
  c=3, in that order, and without params.axes the array is 'tcyx'. params.axes renames them and takes one
  letter of t, z, c for each, each once, then yx: 'tzyx', 'tcyx', 'ztyx', 'zcyx', 'ctyx', 'czyx'. ...
  ```

  Which name is right comes from the record: a 2D+t record whose planes are a fixed interval apart says the
  slices are t. The binding gives the reason.

`colormap_is_lut` (optional, `true`): the ColorMap of the palette pages is a display LUT although it is not one
ramp, so the stored values are returned as they are.

- Needed only where the reader raises for it. The error shows what the ColorMap is:

  ```
  page 0 is 300 x 280, 1 sample(s) of 8 bits (SampleFormat 1), photometric PALETTE: the values of page 0 are
  indices into a ColorMap that is not one ramp. It shows stored 0 as rgb (0, 250, 117), 1 as rgb (2, 248, 123),
  2 as rgb (5, 246, 128), 3 as rgb (8, 244, 134), 32 as rgb (87, 187, 234), 64 as rgb (175, 125, 110), 128 as
  rgb (255, 0, 130), 192 as rgb (255, 125, 96), 254 as rgb (255, 246, 132), 255 as rgb (255, 248, 138); along
  the stored value red changes direction 0 time(s), green 1, blue 4. ... Set params.colormap_is_lut: true
  where the record says these pages are measured intensities or label ids shown through a LUT ...
  ```

- How to choose it: colours that change smoothly from one stored value to the next (Fire, Ice, a spectrum) are
  a LUT over measured values, and the record says what was measured (a fluorescence channel, a label image):
  set it. Colours that jump between neighbouring values in a picture the record calls a colour image are a
  colour table: do not set it; that file's colours are another reader's.
- A ramp and grey pages need no value, and the value changes nothing there. The ColorMap is never applied
  either way.

## What it costs

**Open** asks for the file's length, its first 1 MiB block (the first IFD, the description and, in a file
ImageJ wrote, the ColorMap) and the place where the other pages' IFDs lie. ImageJ and tifffile leave them
together behind the pixels (174 bytes a page in the Zenodo file: 50,090 bytes for 275 pages), so that is the
file's last block. Every IFD is read at open: each must describe a page like page 0 (size, dtype, raw strips of
whole rows, one sample), a palette page's ColorMap must be a LUT, and the number of pages must be the header's
`images`. No pixel is read. A file whose IFDs lie between its pages is walked only as far as a read needs (a
request for each IFD that is not within 1 MiB of the one before), so there a later page that does not fit, a
ColorMap that turns among them, raises at the read that gets to it, and a header that counts fewer pages than
such a file holds raises at the read that gets to the last page it counts. An ImageJ stack too long for 32-bit
offsets has one IFD and its pages one behind the other from page 0's offset, as ImageJ writes it; its pages are
counted against the file's length.

**A read** names one frame (`t` is an index; `c`, `z`, `y`, `x` an index or a slice) and asks, in one call of
`io.read_many`, for the rows its box covers of each page it names, full width, at the offsets that page's own
IFD gives. The columns are cut from the rows. `access` is `chunk`. The values are the file's; a big-endian
file is returned in native byte order with the dtype unchanged.

Measured on `BreastCancerCells_multiC.tif` (`io` asks in blocks of 1 MiB):

| | bytes |
|---|---|
| open | 1,098,666 (the first block and the last 50,090 bytes) |
| a 256 x 256 box of one frame, all 3 channels (3 x 262,144 bytes of rows) | 3,145,728 (3 blocks) |
| `harness smoke` on the example, raw and label | 105,188,054, of which the label's TrackMate XML is 103,040,812 |

A stored zip member is read the same way through `io.open`. A deflated member, or a host that ignores Range,
is fetched whole with `io.fetch`, and `access` is then `file`.

## Voxel size

From ImageJ's calibration: `unit` (nm, micron, um, µm, also written `\u00B5m`, mm, cm, m) with XResolution and
YResolution (pixels per unit), and `spacing` for an axis presented as z. `None` when the file does not state
all of the array's spatial axes. The Zenodo file: `unit=\u00B5m`, X/YResolution 1577922/1000000, so 633.745 nm
in y and x; its `spacing` is not used, the array having no z.

## Checked

On `BreastCancerCells_multiC.tif`:

- **The bytes.** Five 256 x 256 boxes (frames 0, 17, 45, 91; all three channels among them) equal the file's
  own bytes at `2240 + (3t + c) * 1,048,576`, the strip offset each page's IFD gives.
- **Frames, channels and values, against the TrackMate document of the record** (`BreastCancerCells_multiC.xml`,
  read by `tiff-imagej-movie-trackmate-xml-polygons-i1400` as `tyx`): TrackMate recorded each spot's mean
  intensity per channel on this file. Over the pixels the label paints for a spot at frame t, the mean of this
  array at frame t, channel 0 equals the spot's `MEAN_INTENSITY_CH1`, and channel 1 its `MEAN_INTENSITY_CH2`,
  for every spot of frames 0, 1, 46 and 91 (161, 163, 229 and 308 spots); at frame t - 1 or t + 1, or with the
  channels exchanged, for none. So the stored indices are the intensities that were measured, channel c is
  ImageJ's channel c + 1, and frame t is the document's frame t.
- **Channel 2 is empty**: frames 0, 30, 60 and 91 read whole are 0 there, and every spot's `MAX_INTENSITY_CH3`
  is 0. Channels 0 and 1 span 0 to 255.
- `harness crop --n 4` and `harness preview` on the example: the outlines lie on the cell borders of channel 1
  and each holds a nucleus of channel 0.

On i1514's tested file (Zenodo 21528406 `test_data.tif`, 2.8 GB, grey uint16, `axes: tcyx`): this reader and
i1514 give the same axes, shape, dtype, access and voxel size, fetch the same 1,883,073 bytes at open, and
return equal boxes at frames 1, 131 and 263.

On files written with tifffile (through the harness's loader and range server): palette hyperstacks of either
byte order against the array written; a green ramp and an inverting grey LUT read as stored; ColorMaps that
turn raise and read with `colormap_is_lut: true`; grey `tzcyx` and `zcyx` hyperstacks equal i1514's arrays,
with and without `axes`; a stored and a deflated zip member; RGB, compressed and plain palette files raise.

## Limits

- One file is one array. Channels are not named or chosen here: the array keeps its c axis. A channel that
  holds nothing (the Zenodo file's third) is part of it.
- A ColorMap is never applied, so the colours of an indexed-colour picture are not this reader's; such a file
  raises unless the binding sets `colormap_is_lut`, and then yields its indices.
- Whether a ColorMap is a LUT is judged from its shape (one ramp) or said by the binding: a colour table that
  happens to be one ramp is read as a LUT.
- Refused, with what the file is: pages that are compressed, tiled or colour (RGB); a palette page without a
  whole ColorMap; pages that differ from page 0 in size or type; a header whose counts are not its `images`, or
  not the number of pages the file holds; a file without an ImageJ description (OME-TIFF, a tifffile shaped
  TIFF, a plain multi-page TIFF).
- ImageJ's page labels and per-channel LUTs (tags 50838/50839) are not read: the page order is taken from the
  header's counts.
- The record's TrackMate XML is not this reader's: `tiff-imagej-movie-trackmate-xml-polygons-i1400` reads it,
  bound alone (it refuses a hyperstack of several channels as its movie), and its `tyx` label pairs with this
  `tcyx` raw on t, y and x.
