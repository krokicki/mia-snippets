# jpeg-png-voc-zenodo-record-krokicki-444

Colour images kept as loose files of a Zenodo record, each with a Pascal VOC XML of its name (LabelImg's): one
image per z plane, or its `<object>` boxes rasterised on the same plane. Written for
`zenodo-7714497-celegans-microfluidic-yolo-boxes` (issue #444): 423 images and 423 XMLs as 846 loose files, the
images of five sizes, all named `.jpg` and 322 of them PNG data.

## What it reads

- **The file set, from the record's own listing.** A Zenodo record's files have no directory index
  (`https://zenodo.org/records/<id>/files/` answers 404), so no glob url can be expanded. The one url of an array
  is the record's API document, `https://zenodo.org/api/records/<id>`, a JSON object whose `files` name every
  file of the record with its size and md5 (the files listing `.../api/records/<id>/files`, whose `entries` say
  the same, is read too). It is fetched whole (198 kB for the record this was written for). A file named `<name>`
  is then read at `https://<host>/records/<id>/files/<name>`: the url is built from the record's id and the name,
  and no link of the document is followed.
- **Pairs by name.** `images` and `annotations` are `fnmatch` patterns over the file names. An image and the XML
  of the same name without extension (`1000001.025.jpg`, `1000001.025.xml`) are one plane, and the planes are the
  names in sorted order (as strings). The XML's `<filename>` and `<path>` are not read (here they name the files
  as they were on the annotator's disk, `2 (587).png` for `2_587.jpg`).
- **Files without a partner are refused by name.** An image with no XML, or an XML with no image, raises at open
  with the names of all such files; `exclude` then leaves them out. Nothing is skipped silently.
- **Images**: `zcyx`, uint8, c = R, G, B. A file is a PNG or a JPEG by its first bytes, whatever its name: an
  8-bit RGB PNG, an 8-bit RGB PNG with an alpha channel that is 255 everywhere (the alpha is left out; any other
  alpha raises with the number of pixels that are not opaque), or a JPEG of three components. A grey, palette or
  16-bit file raises when it is read, and so does a JPEG whose Exif orientation turns the picture (the XML does
  not say which of the two grids its boxes are on). The samples are returned as decoded, nothing is normalised.
  The XML's `<depth>` is not read: LabelImg writes 1 for an RGB file whose three samples are equal everywhere.
- **Boxes** (`boxes`): `zyx`, uint16, 0 for background. A box covers the pixels `[ymin, ymax) x [xmin, xmax)`,
  cut to its image. `instance` fills it with its 1-based object number in its file (ids restart in every plane),
  `semantic` with the 1-based position of its `<name>` in `classes`. Boxes are painted largest first (by the
  area the XML gives), so the smaller of two overlapping boxes is on top, and the later of two of one area. A
  box that keeps no pixel of its image raises at open.
- **One shape for files of several sizes.** Open reads every chosen XML, so every `<size>` is known before any
  pixel. With `size: [height, width]` the array is the images of exactly that size, in name order, unpadded.
  Without it every plane is a canvas of the largest `<size>` height and the largest `<size>` width: a file sits
  unchanged at the top left of its plane and the rest is 0. An image whose decoded height and width are not its
  XML's `<size>` raises when it is read, naming both.
- `voxel_size_nm` is `None`: JPEG and PNG densities are print sizes and VOC XML has none.
- `access` is `plane`: a region of an image costs its whole file, fetched with `io.fetch` and checked against the
  listing's size and md5. A region that lies on a canvas's fill is answered without the file. A label array
  reads no image at all.

## Cost

`open_array` fetches the listing and every XML that `images` and `annotations` pair (not only those of `size`),
one small file each (301 kB in all for the record this was written for); the arrays of a binding share them
through the cache. The requests are what costs: `io` asks a HEAD and a GET per file, and Zenodo limits the
requests of an address (133 a minute when this was written, counted over every job that shares the address and
`io`'s user agent, and answered with 429 and a wait of a second or two beyond that, which `io` waits). The first
open of the 419 XMLs is 840 requests, seven minutes at best; a later job that finds the files in its cache asks
the 420 HEADs only. When this was tested the limit of `io`'s user agent at the test's address was used up
before the test began (`x-ratelimit-remaining: 0` on its requests while another user agent had 126 left; other
jobs, presumably), the XMLs came at 5 to 12 a minute, and `harness smoke` of the example binding took 35
minutes with 100 of the XMLs already in its cache. An image is fetched when a plane of it is read.

## How the params are chosen

No param needs `harness describe`: bind with what is known and the snippet's own error names the choices.

| param | how it is chosen |
|---|---|
| `images` | Left out, the error lists the record's files as one pattern per extension with its count (`'*.jpg' (423), '*.xml' (423)`). The pattern takes one extension; the format is read from the bytes, not the name. |
| `annotations` | As `images`, for the XMLs. With both set, the error names every image without XML and every XML without image. |
| `exclude` | The names from that error (or a pair that is not to be read). The same list on a raw and its labels. An entry that matches no file of the record raises. |
| `size` | `size: [1, 1]` (a size no file has) lists every `<size>` of the paired XMLs as `[height, width]` with its file count. One array per size keeps every plane free of fill; left out, all images share one canvas, which is mostly fill when the sizes differ much (a 384x512 frame fills 2% of a 2160x3840 canvas). |
| `boxes` | `instance` or `semantic`; left out for the images. The record's annotation says which is meant; boxes are often bound twice. |
| `classes` | `boxes` without `classes` lists every `<name>` the array's XMLs use with its object count. The order is the binding's choice (the record's class order): semantic id = position from 1. Names that no XML of the array uses may be listed, so arrays of several sizes share one list. |

A raw and its labels take the same url, `images`, `annotations`, `exclude` and `size`, so that plane k is the
same file in each.

## Known limits

- The labels are filled rectangles, not outlines of the objects, and one value per pixel: where boxes overlap,
  the larger one is hidden under the smaller.
- `[xmin, xmax)`: LabelImg writes corners from 1 to the image's width and height, so a box may be one pixel
  narrower at its left and top edge than the annotator drew it; the same reading as `png-voc-zip-canvas-krokicki-331`.
- Grey, palette and 16-bit images are not read, nor JPEGs with an Exif orientation of 2 to 8.
- An image's size and kind are checked when it is read, not at open: open reads no image.
- Record ids are numbers (`/api/records/<digits>`), and file names have no folders, as Zenodo's have.
- Every XML of the patterns is read at each open, whatever `size` is.
