# mcd-acquisition-deflated-zip-i1608

Reads one acquisition (ROI) of a Fluidigm / Standard BioTools `.mcd` file, the raw file of imaging mass cytometry,
as a channel image: `cyx`, float32 ion counts, (channels, height, width). The `.mcd` may be the deflated member of
a large zip, which this snippet reads without staging it. Exactly one URL per array, no glob.

Why it exists: `zenodo-7961844-nsclc-imc-caf-masks` has its raw data only as `.mcd`, one per slide, each the single
deflated member of a zip (`20210129_LC_NSCLC_TMA_88_C.mcd.zip`: 5.4 GB, 26.3 GB inflated, 104 acquisitions). No
snippet read `.mcd`, and `io.fetch` of the member passes any job's cap.

## The format

- **Pixel rows first.** Each acquisition is a table of little-endian float32 rows, one per pixel: `X`, `Y`, `Z`,
  then one value per channel. X runs fastest, then Y. `Z` counts the pixels in the files this was written on; it is
  not used.
- **XML at the end.** The file ends with an `<MCDSchema>` document in UTF-16. Each `<Acquisition>` has an `ID`, a
  `Description` (the ROI's name, e.g. the TMA core `C3,3`), `MaxX` and `MaxY` (width and height),
  `DataStartOffset` and `DataEndOffset` (the bytes of its rows), `ValueBytes`, `SegmentDataFormat` and
  `AblationDistanceBetweenShotsX/Y` (um). Each `<AcquisitionChannel>` names one column of an acquisition:
  `OrderNumber` (0, 1, 2 are X, Y, Z), `ChannelName` (`Ir(191)`) and `ChannelLabel` (the panel's name for it,
  `Iridium_1033((1253))Ir191`, or just the mass, `90Zr`, where the panel has no antibody on it). Where a file holds
  several such documents the last is taken. The elements are read with regular expressions, not an XML parser.

## What it returns

- **Axes and shape.** `cyx`, always with `c`: (chosen channels, `MaxY`, `MaxX`). Pixel (y, x) of a channel is that
  channel's value in the row with `Y` = y and `X` = x; nothing is flipped or transposed. (Checked on the tested
  record against the cell mask of the same acquisition: the DNA channel is 45 times brighter inside the cells than
  outside, and 4 to 16 times with the mask flipped or shifted.)
- **dtype.** float32, the file's values unchanged.
- **Voxel size.** `AblationDistanceBetweenShotsY/X` in nm (1000 for the tested file), `None` where the XML lacks them.
- **Access.** `chunk`: a read costs the pixel rows its box covers, at full width and with every channel (a row
  holds all channels of its pixels), plus what finding the place costs (below). It never costs the file.

## Params

- `acquisition`: the acquisition's `ID` in the XML. It is the `a<k>` in the names of files that IMC pipelines
  derive from an `.mcd` (`20210129_LC_NSCLC_TMA_88_C_s0_a33_ac_..._mask.tiff` is acquisition 33 of that slide), which
  is how a mask is paired with its acquisition; IDs have gaps where acquisitions were deleted. Without it, or with
  an ID the file lacks, the error lists every acquisition as `ID: description, width x height`.
- `channels`: channels to keep, in the array's order, each by `ChannelName` or `ChannelLabel` exactly as written.
  An `.mcd` holds every mass that was recorded (134 in the tested file, 43 of them with an antibody or DNA label).
  A name the acquisition lacks raises with all its channels as `name = label`, so `channels: ['?']` shows them.
  Default: every channel, in the file's order.

Neither needs `harness describe`: the snippet's own errors list what the file offers.

## How a deflated .mcd is read

`io.open` cannot read a deflated zip member by range, and the member is far larger than a job may stage. The
member's deflate stream is read from the middle, through range reads of the zip (`io.open` of the zip itself):

1. **A block start.** A deflate block can be inflated from its start. From a guessed place in the stream every bit
   is tried: a dynamic block starts with the bits 0, 0, 1 and two counts of at most 29, a stored block with a
   length and its complement, and zlib then has to inflate 1 MiB from there without an error.
2. **What depends on unseen bytes.** A block may copy from the 32 KiB before it, which were not read. The stream is
   inflated twice, over two made-up histories that differ in every byte. A byte that comes out the same both times
   does not depend on the history; once 32 KiB in a row agree, one run goes on alone and everything after is exact.
   Bytes before that point are never used. Pixel rows are mostly zeros that blocks copy from far back, so this
   point comes late: 5 to 130 MB of inflated bytes after the block start, at the ten block starts placed in the
   tested file.
3. **The XML** is the end of the stream: its last 8 MiB are inflated this way (more where the document is not
   whole in them), and the stream's end says where those bytes lie in the `.mcd`.
4. **Where a block start lies** is told by the pixel rows inflated after it, since each row states its X and Y.
   The row phase is the offset at which 32 rows in a row count on in X and Y. The width at which X starts again and
   the row's Y fit some acquisitions of the XML; block starts already placed bound the offset from both sides (the
   stream is in the file's order). If exactly one acquisition is left, the block start is placed. If several are
   (acquisitions of the same width), the rows are inflated on to the end of their acquisition, and its width and
   height name it. If that still fits several, the read **raises** with their IDs: nothing is guessed.
5. **A read** takes the block start placed nearest before its rows, looking for a new one about 64 MiB (inflated)
   before them when none lies within 160 MiB, on the line between the block starts placed around; inflates from it
   to the rows; and checks every row it hands out against the X and Y the row states (a row of another place
   raises). The rows read last are kept with all channels, so the harness's channel-by-channel reads of one box
   inflate once.

A plain `.mcd` URL or a stored zip member is read by range directly (the XML from its end, the rows by offset).

Costs on the tested file (Zenodo): opening is about 9 MB (the last 8 MiB of the stream, a block start and the
zip's directory); `harness smoke` of two acquisitions with their masks fetched 60 MB,
`harness crop --n 4` over the same two 233 MB. By the file's ratio (4.9 to 1)
a 256-row box is about 17 MB of the zip for its rows, and what lies before them as much again or less; an
acquisition whose width others share is inflated once to its end to be placed (up to 48 MB for a whole one).

## Limits

- An acquisition is told from the middle of the stream by its width, and where others share it by its width and
  height. A file whose acquisitions share both (ROIs drawn at one size) cannot be read from a deflated zip by this
  snippet where block starts placed around do not separate them; the error says which IDs. Range-readable files
  have no such limit.
- An acquisition whose bytes are not width x height x columns x 4 (one that was stopped), or whose values are not
  4-byte floats, is refused at open with what the XML gives it. Nothing is filled in.
- Panoramas and before/after-ablation images of the `.mcd` are not read.
- One `.mcd` per array; the masks of an acquisition are other files, bound with another snippet.
