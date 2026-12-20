# tiff-channel-pages-zip-paired-canvas-orient-i1634

TIFFs of differing height and width in a zip, one file per z plane on a centred canvas: files whose pages are
channels (`zcyx`) and their masks (`zyx`), in one order and held to the same images, where one of the sets is
stored with its rows and columns laid out differently from the other. `orient` puts that set on the other's grid.

It does what `tiff-channel-pages-deflated-nested-zip-paired-canvas-i1438` does for plain zips, and adds the
operation; it does not read a zip nested in a zip, and supersedes nothing.

## What it reads

Each url names one zip. `glob` chooses its members; every match is one z plane. The file of plane 0 is opened at
open (its header only) and says what the array is; a file of another kind raises when it is read.

| the files | the array |
|---|---|
| pages that the file calls channels: tifffile reads the axes as CYX, or the OME-XML's `Pixels` has `SizeC` = the number of pages and `SizeZ` = `SizeT` = 1 | `zcyx`, the files' dtype |
| one page, axes YX | `zyx`, the file's dtype |

One series and one sample a pixel; anything else raises and says what the file holds. All files of an array have
one dtype and one number of channel pages.

**The operation.** `orient` is applied to every file of the array before anything else: sizes, the canvas and the
checks against partners are all of the oriented image. For a stored image `a` of h x w:

| `orient` | numpy | oriented `[r, c]` is stored | oriented size |
|---|---|---|---|
| `none` (default) | `a` | `[r, c]` | h x w |
| `transpose` | `a.T` | `[c, r]` | w x h |
| `rot90-ccw` | `numpy.rot90(a, 1)` | `[c, w-1-r]` | w x h |
| `rot90-cw` | `numpy.rot90(a, -1)` | `[h-1-c, r]` | w x h |
| `anti-transpose` | `a[::-1, ::-1].T` | `[h-1-c, w-1-r]` | w x h |

These are the four ways an image of h x w lies on a grid of w x h. Values are never changed. The TIFF
`Orientation` tag is not applied (the tested masks say 1, top-left, and the images have none).

**The canvas.** An array has one shape, so every plane is `canvas` = [height, width]. An oriented image of h x w
sits at row `(height - h) // 2` and column `(width - w) // 2` and the rest of the plane is 0. Nothing is cropped or
resampled, so a raw and a mask of the same oriented size, bound with the same canvas, lie on each other pixel for
pixel.

**Order and pairs.** A file's key is what `key`'s groups capture of its base name, and planes are ordered by key,
digit runs comparing as numbers. `pairs` names the other file sets of the same images and `pairs_orient` the
`orient` each of them is bound with. Each array of a binding names the others, so plane i is the same image in the
raw and in each label; a key that a set lacks raises at open, with how many files of each set have no partner and
the first names. When a file is read, its oriented height and width are checked against each partner's, and a
difference raises with both sizes, as oriented and as stored. Where the two are each other's exchange, the error
names the four operations.

`voxel_size_nm` is None (the tested files state no pixel size). `access` is `plane` for a deflated member, which
is staged whole with `io.fetch`: any region of a plane costs its file. Of the staged file only the strips under
the rows asked for are decoded, of the channel pages asked for (a tiled page is decoded whole). A stored member is
read by range and its `access` is `chunk`; the array reports what the file of plane 0 is.

## How the params are chosen

None needs `harness describe`; each is chosen from this snippet's own errors and from `harness smoke`.

- `glob`: bind without it, and the error lists each zip's file counts by folder and extension.
- `key`: a regular expression over the whole base name whose groups hold what a raw and its masks share. A name
  it does not match raises with the base names the glob matches.
- `pairs`: for each array the other sets, as `<zip url>::<glob>`. Sets that do not hold the same keys raise with
  the counts and names.
- `orient` and `pairs_orient`: bind without them. A read of a plane whose file and partner have height and width
  exchanged raises, says so and lists the four operations. **The shapes do not say which of the four it is**, and
  all four pass every check of this snippet and of the harness. It is proven on pixels, on images that are not
  square: read the same plane of the raw and of the labels under each of the four, and compare a channel that the
  labels outline inside the labels against outside (for cell masks, the DNA channels inside `label > 0` against
  outside). One operation stands far out or none is chosen. The binding's `reasons` give the numbers. The
  operation goes on one set, the one that is cheaper to read, as its `orient`, and into the `pairs_orient` of the
  arrays that pair with it. Square images get the operation of their set; shapes cannot show that one is wrong.
- `canvas`: bind the cheaper set (the masks) once with its `orient` and without `canvas`; open reads every header
  and `harness smoke` reports the shape, whose y and x are the canvas of every array. Give it to all arrays.

## Known limits

- Without `canvas`, open stages every deflated file of the array for its header. For masks that is little; for the
  tested raw it would be all 1.7 GB, and one request and more a file on a host that counts requests.
- A read checks its file against its partners' headers, which stages a deflated partner whole. A label plane read
  by itself therefore costs its raw file as well (the harness reads a label with its raw, where that is free).
- With `canvas` given, a larger image raises when it is read, not at open (the file of plane 0 at open).
- Which operation is right is the binding's claim, proven outside this snippet. The reader checks sizes only.
- One image per file and one series; pages that the file does not call channels (a z stack, a time series) raise.
  All files of an array have one dtype: 8 and 16 bit masks do not mix.
- Each url names one plain zip; a zip nested in a zip is not read.
- A stored member (read by range, `access: chunk`) was tested on zips made for the test only; the record's zips
  are deflated throughout.

## Tested on

`zenodo-8051428-imc-pancreatic-cancer-vascular-niche`: the 35 processed OME-TIFFs of
`Fully_Processed_OME_TIFF.zip` (46 float32 pages of ADOBE_DEFLATE strips, 15 to 84 MB a member, deflated in the
zip) and the 35 whole-cell masks of `Segmentation_Files.zip` (uint16, PACKBITS, one page). The images are stored
with height and width exchanged against their masks (ROI_01 of case 56841: image 1001x1000, mask 1000x1001).

The pixel test, mean of DNA191 + DNA193 (pages 24 and 25) inside `mask > 0` over the mean outside, the mask under
each operation:

| ROI | image | mask as stored | transpose | rot90-ccw | rot90-cw | anti-transpose |
|---|---|---|---|---|---|---|
| 20190517_PDAC56841_ROI_02 | 1001x601 | 601x1001 | **29.6** (852.0 / 28.8) | 1.09 | 1.42 | 0.95 |
| 20190520_PDAC59121_ROI_06 | 901x701 | 701x901 | **22.5** (396.8 / 17.6) | 0.97 | 1.17 | 0.83 |

So the labels are bound with `orient: transpose`. Through the snippet, on the bound arrays: plane 0
(20190517_PDAC56841_ROI_01, the read that failed before) 16.1, and the record's square sample
20190522_PDAC81936_ROI_03 (500x500) 21.2, against 1.22 for its mask as stored.

Arrays: raw `[35, 46, 1102, 1002]` float32, labels `[35, 1102, 1002]` uint16; the canvas [1102, 1002] is what the
labels measure after the operation, bound without `canvas`. Four planes (the square sample first, then plane 0 and
the two ROIs of the pixel test) were read whole and by box through the loader and are equal to tifffile's reading
of the same files, the masks transposed. On zips made for the test, each operation was compared with numpy's on
files of strips and of tiles, deflated and stored, whole planes and boxes with steps.

`harness smoke` of the example binding reads plane 0 (image 1001x1000, mask 1000x1001) and is ok for 68 MB, the
image's member and its mask. `harness describe --binding` measures five label planes on the raw's 1102 x 1002, each
with 1385 to 5547 ids of one component (one id of 3887 on one plane has two), for 239 MB: a label plane read by
itself stages its raw file for the size check.
