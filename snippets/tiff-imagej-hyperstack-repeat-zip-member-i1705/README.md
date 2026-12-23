# tiff-imagej-hyperstack-repeat-zip-member-i1705

Reads **one ImageJ hyperstack TIFF at one index of its T axis**, for a record that has **no time**.
Exactly one URL per array, a zip member (`<zip url>::<member>`) or a plain URL, no glob.

Why it exists: ImageJ has three stack axes (channels, slices, frames), and a file that needs a fourth kind
borrows one. The 3DFM_AC stacks of `mendeley-f6kk4364p4-3dfm-retinal-neuron-confocal` are TZCYX, 8 x Z x 5 x
512 x 512: **T is 8 repeated acquisitions of the same cell**, C is 5 laser powers, and the ground truth is one
ZYX stack per cell for all of them. The record is 3D. A reader that presents the file whole gives it a `t`
axis, and the harness then refuses the label (`label zyx [34, 512, 512] does not match raw tzcyx
[8, 34, 5, 512, 512] outside c`). This reader presents one repeat per array, so each of the 8 repeats is its
own 3D raw paired with the same label file.

It is not for a time series. A record with time is bound whole, as one array with a `t` axis (SPEC §2), by a
reader that presents the series. That a file's T counts repeats and not time is a statement of the record,
and the binding gives it as its reason.

## What the array is

- **A file with a T axis longer than 1** is presented at `params.repeat`, the file's own 0-based T index:
  TZCYX as `zcyx`, TZYX as `zyx`, TCYX as `cyx`, TYX as `yx`.
- **A file without one** (the label, a ZCYX or ZYX stack) is presented whole, and takes no `repeat`.
- **Axes** are those the ImageJ header states (tifffile's letters Z, C or S, Y, X), in the file's order, which
  for ImageJ is z before c. An axis of length 1 other than y and x is dropped. A file whose axes longer than 1
  are not each one of T, Z, C, Y, X once is refused with the axes and lengths it has.
- **dtype** is the file's, unchanged (in the machine's byte order).
- **Voxel size**, in nm: from the ImageJ header's `unit` with `spacing` (z) and the X/YResolution tags (pixels
  per unit), where the unit is a length. A header without one states none (`None`): the files of the tested
  record carry no calibration.
- **Access** is `file` for a deflated zip member, which cannot be read in part and is fetched whole; `chunk`
  for a file read by range whose pages are stored raw or compressed in several strips (a read costs the rows
  or strips under its box); `plane` for one read by range whose pages are compressed as one strip or in tiles.
- Only ImageJ TIFFs are read (those ImageJ writes and those tifffile writes with `imagej=True`). Any other
  TIFF is refused at open with what it is: without the ImageJ header the reader does not know what the pages
  are.

## Which pages a repeat is

The file's own index, as its header states it: `frames`, `slices`, `channels`, the last one fastest, so page
`(t * slices + z) * channels + c`, as tifffile resolves it in `series`. Repeat `t` is the pages `t * slices *
channels` to `(t + 1) * slices * channels - 1`. No file name is read and nothing is sorted.

A file that holds fewer pages than its header states is refused at open and not presented in part: tifffile
gives such a file as the pages it finds, so the reader compares the header's `images` with the series it got.

Checked on SAC_16 of the tested record (8 x 15 x 5 x 512 x 512), read through this snippet:

| what | measured |
|---|---|
| mean per c, over all t and z | 1.89, 3.56, 6.22, 12.57, 23.98: rising about twofold a step, as the 5 laser powers of the description do (0.81, 1.85, 3.84, 7.71, 15.70 µW), so c is laser power in rising order |
| mean per t, over all z and c | 9.67, 9.66, 9.65, 9.64, 9.64, 9.63, 9.63, 9.63: the same stack 8 times, no two repeats equal voxel for voxel |
| mean inside the label / outside, c 4 | 103.9 / 23.3 at t 0, and 103.5 to 104.0 / 23.2 to 23.3 at every other t: one label fits all 8 repeats |
| label on the raw's grid | inside / outside ratio of the mean over t at c 4: 4.47 as bound; 3.55 and 3.87 shifted a plane in z, 2.08 with z reversed, 1.26 to 1.37 flipped in y or x or transposed |

## Params

- `repeat` (int): the 0-based index on the file's T axis of the one repeat to present.
  - **Required** when the file's T axis is longer than 1. Without it the open raises and says what the file
    is and what to choose from, for example: `the file is an ImageJ TIFF, tifffile axes 'TZCYX' (8, 15, 5,
    512, 512), uint8 (ImageJ header: images=600, frames=8, slices=15, channels=5): its T axis has 8 entries
    and … presents one of them as zcyx (15, 5, 512, 512): params.repeat is the 0-based T index, one of 0..7`.
    An index outside the range, or a value that is not an integer, raises with the same text.
  - **Left out** for a file without a T axis longer than 1. With it the open raises: `it has no T axis longer
    than 1, so there is no repeat to choose; leave params.repeat out and the file is presented whole as zyx
    (15, 512, 512)`.
  - **How it is chosen**: every index is a repeat of the same stack, so a binding that wants all the data
    binds one raw per index (`repeat: 0` to `repeat: 7`) and pairs each with the same label file, and a binding
    that wants one binds any. The range comes from the error above; no other tool is needed. The reason in
    the binding is the record's statement that T counts repeats.

There is no axes override and no channel choice: the files this reads state their axes, and a channel axis
stays an axis (`c`).

## What a read costs

- **Open** reads the file's structure and no pixels. For a **deflated zip member** that is not possible without
  the whole member, so the first open of a URL fetches it (`io.fetch`: the packed bytes, checked against the
  zip's CRC, kept in the job's cache), and every later array of the same URL costs nothing. For a stored
  member or a plain URL it is the first IFD and what tifffile needs to find the pages.
- **The arrays of one URL share one opened file** (the 8 repeats of a stack hold one file handle, not 8), for
  as long as one of them lives.
- **A read** takes, of each page under its box, the rows the box covers (a page stored raw), the strips that
  hold them (a page compressed in strips), or the page (one strip, tiles), and no page of another T index.
  From a fetched member these are reads of the local file.

In the tested record every member is deflated (SAC stacks 157 to 357 MB, 81 to 156 MB packed; BCPop stacks
1.5 GB, 1.2 GB packed), so each file is fetched whole once and `access` is `file`.

## Limits

- One file per array; a stack in several files is another reader's.
- ImageJ TIFFs only, with one series. No OME-TIFF, no plain multi-page TIFF, no tifffile shaped file.
- No time: the T index is fixed at open, and a record with time must not be bound through this reader.
- A label is presented as stored (the tested ground truth is uint8, 0 and 255); nothing is converted.
- A deflated member is staged whole, so a binding of many large members costs their packed size at open. The
  whole tested deposit is 5.12 GB packed, more than a 5 GB job fetches from an empty cache; the example binds
  two of the 22 cells and both BCPop stacks (2.6 GB).
- Reading needs the server to answer Range requests for the zip (`io` reads the directory, and members longer
  than 8 MiB in pieces). A server that answers one with the whole body makes `io.fetch` raise `NeedsFetch`;
  the reader lets that through as it is.
