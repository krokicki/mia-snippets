# tiff-imagej-shaped-movie-i1458

Reads one multi-page TIFF at an HTTP(S) URL whose pages are the frames of a movie and presents it as **one
array with a t axis (`tyx`), every frame in it**, with the file's own frame count and dtype. The file is read
by range and never staged. It reads the files of two writers, told apart by page 0's description:

| file | page 0's description | axes come from |
|---|---|---|
| an ImageJ stack, big- or little-endian | `ImageJ=1.54p`, `images=61`, `frames=61`, `finterval=3` | the header: no params |
| a tifffile 'shaped' TIFF | `{"shape": [61, 2304, 2304]}`, no axes named | the binding: `axes: tyx` |

It was written for BioStudies S-BIAD4019 (*Pseudomonas aeruginosa* and macrophages, spinning disk, a frame
every 3 s). Under `BacteriaMacrophageContacts/` each movie is a raw `Bacteria_raw_images/<date>/<stem>.tif`
(ImageJ 1.54p, big-endian, 61 pages of 2304x2304 uint16, 100 nm/px, 648 MB) and a mask
`Bacteria_masks/<date>/<stem>.tif` (Omnipose instance ids written by tifffile, little-endian, the same shape,
no axes and no pixel size stated). The record is 2D+t; `tiff-timelapse-stacks-http-glob-i938` and
`tiff-shaped-pages-i676` present such files as `zyx`, and `tiff-shaped-axes-i1043` reads one time point (`t`).

`supersedes` is null. The issue names `tiff-shaped-axes-i1043` as superseded "for a series", but a superseded
snippet is hidden from every binding, and that one also reads what this one refuses: compressed `zyx` and
`zcyx` stacks, which is what its own example binds. A series is this snippet's; those stacks stay its.

## What it does

**Open** costs one HEAD, the file's first 1 MiB block (the first IFD, its description, ImageJ's page labels)
and its last block. Both writers leave the IFDs of pages 1.. together behind the pixels (186 bytes a page
here: 11 kB for 60 pages), so they are one request for the end of the file. Every IFD is read at open: each
must describe a page like page 0 (size, dtype, stored raw in strips of whole rows), and the number of pages
must be the one the header states (`images=61`, or the product of the stated shape's leading numbers). The
frame count is therefore each file's own, and a header that does not match its file raises. No pixel is read.
A file whose IFDs lie between its pages is walked only as far as a read needs (one request per IFD: such a
movie is `tiff-pages-movie-i1306`'s). An ImageJ stack too long for 32-bit offsets has one IFD and its pages
one behind the other from page 0's offset, as ImageJ writes it; the pages are then counted against the file's
length.

**The frames are the pages, in the order they have in the file**, an index in the file. Nothing is sorted and
nothing is taken from a name. The pages count the axes before y and x with the last one fastest: t, z, c for
ImageJ, the stated shape's order for tifffile. What says that the page order is the time order:

- the ImageJ raw states it: `frames=61`, and its page labels (tags 50838/50839) number the times,
  `c:2/2 t:1/61` ... `c:2/2 t:61/61`. Where every page has such a label the reader checks that the times count
  up with the frames, and raises if they do not;
- the shaped mask names no axis, so the binding does, and its reason says why. For S-BIAD4019: a mask has its
  raw's 61 x 2304 x 2304 and the same `<date>/<stem>` path, and the deposit's
  `BacteriaMacrophageContacts_bacterial_tracks_during_contact_annotation.tsv` names it as the image TrackMate
  tracked (xml log: `T = 0 - 60`, `dt = 3.0`). Mask page i is raw page i.

**A read** names one frame (`t` is an index) and asks for the rows its box covers, full width, by range, at
the offsets that the page's own IFD gives; the columns are cut from them. `access` is `chunk`. The values are
the file's (a big-endian file is returned in native order, the dtype unchanged). A colour table beside
MINISBLACK pixels, which ImageJ writes for its display LUT, changes no value.

What the reads of the example cost (blocks of 1 MiB, as `io` asks for them):

| | bytes | requests |
|---|---|---|
| open | 1,048,576 + the last block (723,630 of the 647,695,022-byte raw) | HEAD, 2 GET |
| a 256x256 box of a 2304x2304 uint16 frame (1.18 MB of rows) | 2 or 3 blocks | GET |

`harness smoke` on the example (2 raws, 2 labels) fetched 9,070,817 bytes.

**`voxel_size_nm`**: ImageJ's calibration, `unit` of the header (micron, um, nm, mm, cm, m) over the
resolution tags, and `spacing` for z: `{y: 100, x: 100}` for the bacteria stacks. `None` where the header has
no unit, and for a shaped file, whose description states none (its resolution tags are 1/1); take it from the
raw.

**Other stacks.** The array has the axes the file states, so an ImageJ hyperstack is `tzyx`, `tcyx` or
`tzcyx` and a z stack `zyx`, read the same way. A file of one page (the deposit's macrophage frames, an ImageJ
header without a page count) is `yx`, or a movie of one frame, `[1, y, x]`, under `axes: tyx`.

## Params

`axes` needs no `harness describe`: `harness smoke` on a binding that names the snippet prints the error, and
the error states what the file says (the ImageJ header's counts or the stated shape, page 0) and the values
that fit.

- **`axes`**: what the numbers before y and x are, one letter of `tczyx` each, `y` and `x` last: `tyx` for a
  movie whose pages are frames.
  - a shaped file that names no axes needs it;
  - an ImageJ file that states `frames=N` or `channels=N`, or several of frames, slices and channels, has its
    own axes: leave it out (the same value is accepted, another is refused with the file's);
  - an ImageJ file that only says `images=N` needs it, unless its page labels number the times; one that says
    `slices=N` is `zyx` without it and takes `tyx` where the record says the pages are time points (ImageJ
    calls the pages of a stack slices until someone sets the axis). Reason required in the binding;
  - a file of one page takes leading axes of length 1.

One file is one array. A binding has one raw per movie and one label per mask file, paired by path
(`pairs_with`); movies are separate recordings and are never joined along t. It takes no glob and no zip
member.

## Limits

- Pages stored raw in strips, grey, one sample: a compressed, tiled, RGB or palette page raises with what the
  page is (`tiff-shaped-axes-i1043`, `tiff-movie-pages-i1245` read compressed files, whole).
- A file with neither an ImageJ header nor a shaped description (OME-TIFF, Micro-Manager, a plain stack)
  raises with what its description says.
- The page order is taken as the time order on the header's word (and the labels', where there are any); a
  shaped file's on the binding's.
- The TrackMate `.xml` tracks of S-BIAD4019 are not read here; `tiff-imagej-movie-trackmate-xml-polygons-i1400`
  paints a TrackMate 7 document's spot outlines as a `tyx` label and was not tried on them.
- A host that gives no size or ignores Range has the file staged whole (`access: file`); EBI serves ranges.

## Tested

`harness smoke` on `examples/s-biad4019-pseudomonas-macrophage-segmentation-tracking.yaml`: ok, raws and
labels `[61, 2304, 2304]`, no warnings. Boxes of frames 0, 37 and 60 of `20260115/popB_5min` (raw and mask)
equal tifffile's decode of the same pages. `harness crop --n 4` made 4 crops on which the mask outlines lie on
the bacteria.
