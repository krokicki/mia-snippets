# tiff-channel-pages-deflated-nested-zip-paired-canvas-i1438

TIFFs of differing height and width in a zip, one file per z plane on a centred canvas: files whose pages are
channels (`zcyx`) and their masks (`zyx`), in one order and held to the images every set has. The zip may be a
large deflated zip inside another zip, which this snippet reads without staging it.

## What it reads

Each url names one zip: a plain URL, or a zip nested in another (`<outer zip>::<inner zip>`). `glob` chooses its
members; every match is one z plane. The file that lies first in its zip is read whole at open and says what the
array is; a file of another kind raises when it is read.

| the files | the array |
|---|---|
| pages that the file calls channels: tifffile reads the axes as CYX, or the OME-XML's `Pixels` has `SizeC` = the number of pages and `SizeZ` = `SizeT` = 1 (tifffile reads such a file of the 2013-06 schema as QYX) | `zcyx`, the files' dtype (unsigned 8 and 16 bits as uint16) |
| one page, axes YX | `zyx`, the file's dtype (unsigned 8 and 16 bits mixed, as uint16) |

One series and one sample a pixel; anything else raises and says what the file holds.

**The canvas.** An array has one shape, so every plane is `canvas` = [height, width]. An image of h x w sits
unchanged at row `(height - h) // 2` and column `(width - w) // 2` and the rest of the plane is 0. Nothing is
cropped or resampled, so a raw and a mask of the same size, bound with the same canvas, lie on each other pixel for
pixel.

**Order and pairs.** A file's key is what `key`'s groups capture of its base name, and planes are ordered by key,
digit runs comparing as numbers. `pairs` names the other file sets of the same images. Each array of a binding
names the others, so all compute the same thing: the keys that are in every set, in key order. Plane i is then the
same image in the raw and in each label. Keys that a set lacks raise at open, with how many files of each set have
no partner and the first names; `unpaired: drop` leaves them out. When a file is read, its height and width are
checked against its partners in zips that are cheap to read (below), and a difference raises.

`voxel_size_nm` is None. `access` is `plane`: any region of a plane costs its file, inflated and decoded whole; the
last file decoded is kept.

## A deflated zip inside a zip

`io.open` cannot read a deflated member by range, and `io.fetch` stages it whole: for an 11.3 GB inner zip that is
all of it before the first plane, and more than a job's byte cap. This snippet reads such a zip (deflated in its
outer zip and larger than 64 MiB there) from the middle of its deflate stream, through range reads of the outer zip:

1. **A block start.** A deflate block can be inflated from its start. From a guessed place in the stream, every
   bit is tried: a dynamic block starts with the bits 0, 0, 1 and two counts of at most 29, a stored block with a
   length and its complement, and zlib then has to inflate 1 MiB from there without an error. (Where the outer
   zip stores a stretch unpacked, that stretch holds the block starts of the inner zip's own deflated members.
   Inflating from one of those runs into the outer zip's next block header within 64 KiB and fails soon after;
   one that got through 1 MiB by chance fails later, and the next block start is taken.)
2. **What depends on unseen bytes.** A block may copy from the 32 KiB before it, which were not read. The stream
   is inflated twice, over two made-up histories that differ in every byte. A byte that comes out the same both
   times does not depend on the history. Once 32 KiB in a row agree, both runs are in the same state and one goes
   on alone. Bytes before that point are not used.
3. **Where it is.** The first local file header inflated after the block start names a member, and the inner zip's
   directory says at which offset that header lies; the end of the stream says it for the last stretch.
4. **The directory** is the end of the stream: the last 1 MiB is inflated this way (more where the directory is
   longer) and `zipfile` reads the directory from it.
5. **A member** is the bytes from its local header on. Its place in the stream is guessed on the line between
   the block starts known around it, a block start a little before is found, and the member is inflated and
   checked against the length and CRC-32 of the directory. A guess that lands after the member is a known place
   above it, and the next guess is made from there.

Nothing is assumed about the stream that is not checked: a wrong block start fails in zlib or at the member's CRC.
A stored inner zip and a plain zip are read by range, and a deflated inner zip of up to 64 MiB is staged with
`io.fetch`; both go through `zipfile`.

## How the params are chosen

None needs `harness describe`; each is chosen from this snippet's own errors.

- `glob`: bind without it, and the error lists each zip's file counts by folder and extension.
- `key`: a regular expression over the whole base name whose groups hold what a raw and its masks share. A name
  it does not match raises with the base names the glob matches, so a suffix nobody expected (here 11 raws named
  `_a0.ome.tiff` among 735 `_a0_full.tiff`) shows up at open.
- `pairs`: for each array the other sets, as `<zip url>::<glob>`. The error without `unpaired` gives the counts.
- `unpaired: drop`: after reading that error and deciding that the files without a partner are to be left out.
  The alternative is a `key` that makes them pair; when two files of one set then share a key, the error names
  them.
- `canvas`: bind the masks (a zip that is not read from the middle of a stream) once without it; open reads every
  file and `harness smoke` reports the shape, whose y and x are the canvas. An array in a deflated nested zip
  needs `canvas` and says so.

## Known limits

- Open reads one file whole (the first in its zip), to learn the number of channel pages and the dtype: for the
  tested raw that is one 13.5 MB member. No region is decoded before `read`.
- A plane of a zip read from the middle of its stream costs its member's packed bytes plus about 1 to 5 MiB, and
  seconds of trial inflation. A stream without a block start in reach (none found by trial up to its end) or a
  member whose bytes stay dependent on unseen history in 12 tries raises; on the tested zip neither happened.
- A partner inside such a zip is not opened to check a size: a mask checks the other masks, the raw checks all
  masks.
- With `canvas` given, a larger image raises when it is read, not at open.
- One image per file and one series; pages that the file does not call channels (a z stack, a time series) raise.
- Each url names one zip; a glob over inner zips is not expanded.

## Tested on

`zenodo-3518284-breast-cancer-imc-single-cell-masks`: `ome.zip` (11,345,528,196 bytes deflated in
`OMEandSingleCellMasks.zip`, 746 OME-TIFFs of 52 float32 pages, each deflated to 1.4 to 35 MB), the 746 single-cell
masks of `Basel_Zuri_masks.zip` and the 746 tumour masks of `TumorStroma_masks.zip`. All raws and single-cell
masks pair by core name; 44 cores have no tumour mask of their name, so with `unpaired: drop` every array has 702
planes: raw `[702, 52, 883, 1032]` float32, labels `[702, 883, 1032]` uint16. `harness smoke` fetched 34 MB, and `harness crop --n 4` wrote 4 crops for 57 MB.
Members at both ends and in the middle of the stream were read and passed their CRC; the stream's place of an inner
offset was within 0.4 MB of the straight line between its ends.
