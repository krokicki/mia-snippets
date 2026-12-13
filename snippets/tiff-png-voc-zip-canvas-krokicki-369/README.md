# tiff-png-voc-zip-canvas-krokicki-369

Reads a zip of TIFF and PNG images that **differ in layout, height and width**, each with a Pascal VOC XML of its
name beside it, as arrays of one shape: one image per z plane with its channels or samples as c (`zcyx`), and
the XML's `<object>` boxes rasterised on the same plane (`zyx`). `tiff-jpeg-voc-zip-glob` needs `<size>` in the
XML, one shape per array and single-page files; the canvas readers (`png-zip-canvas-glob-krokicki-73`,
`tiff-zip-channel-pages-canvas-krokicki-137`) read one layout each and no boxes.

**This snippet adds pixels the files do not hold.** Every plane is a canvas, the largest height and the largest
width among the array's images, measured by the snippet. A file sits unchanged at the **top left** of its plane
(file pixel (y, x) is plane pixel (y, x), so a box's coordinates are plane coordinates) and the rest of the plane
is 0, in the images and in the boxes. Nothing is cropped or resampled.

- **URL.** One url: the zip (a plain URL). The images are chosen by `glob`, not by a `::<glob>` url, which raises.
- **Images.** Told apart by their first bytes, returned as (c, height, width) in the stored values:
  ImageJ and tifffile stacks whose pages are channels (tifffile axes `CYX`, `QYX`, `IYX`), RGB TIFFs with planar
  (`SYX`) or interleaved (`YXS`, extra samples included) samples, grey TIFFs (`YX`), and grey, grey+alpha, RGB and
  RGBA PNGs; `uint8` or `uint16`. An 8-bit ImageJ stack with a colour table is read as its stored values (the table
  is a display colour). A file of several series, pages called Z or T, a palette PNG or another dtype raises.
- **One kind per array.** An array has one channel count and one dtype. Open reads the header of every image the
  glob matches; where they differ it fails and lists the kinds, each with its file count, heights, widths, canvas
  and one file. `channels` and `dtype` keep one kind and leave the others out, for another array.
- **Size classes.** `fits: [h, w]` keeps the images no taller and no wider, `exceeds: [h, w]` the others, so
  small images need not sit on a canvas made for large ones. The canvas is always measured from the images kept.
- **Planes** are the kept images sorted by member name as strings. An array of images and an array of boxes given
  the same `glob`, `channels`, `dtype`, `fits` and `exceeds` hold the same image in the same plane.
- **Boxes** (`boxes` and `classes`): `zyx`, `uint16` (`uint32` for a file of more than 65,535 objects), 0 where
  no box is. The XML is the member with the image's name and `.xml`, in its folder; an image without one raises,
  an XML without an image is never read. `instance` fills each box with its 1-based `<object>` number in its file
  (ids restart in every plane), `semantic` with the 1-based position of its `<name>` in `classes`; a name that is
  not listed raises with all names and their counts. A box covers pixels `[ymin, ymax) x [xmin, xmax)`. One
  reaching past its image is cut to it; one wholly outside raises; one without height or width in the XML covers
  no pixel but keeps its number. Boxes are painted largest first, so where two overlap the smaller is on top.
  `<size>` is not needed and not read.
- **The labels are boxes, not masks.** Whether a binding may call them `instance` or `semantic` is a human's
  decision.
- **Access.** `plane`: a file is taken from the zip in one read and decoded whole whatever the region; the last
  one is kept. A region that lies on the fill reads nothing. **Voxel size:** `None` (see limits).
- **Cost of open.** The zip's directory, then the first 64 KiB of each matched image (members close together in
  one request; about one request of 1 MiB per image for files over 1 MiB), then the XMLs for boxes, which lie
  together. A TIFF whose first IFD is not at its start, or has pages no ImageJ or tifffile description states,
  is read whole at open. `read` raises if a decoded file is not what its header gave.

## Choosing params

No other tool has to look into the files; each error states the choices.

- `glob`: leave it out and the error lists the zip's folders as patterns with file counts. Members ending `.xml`
  or `.txt` are never images, so `folder/*` works; anchor the pattern so that it matches no other file (a matched
  file that is neither TIFF nor PNG raises and is named).
- `channels`, `dtype`: bind with the glob alone; if the images differ, the error lists
  `channels: C, dtype: D (N files, heights, widths, canvas [H, W], e.g. <file>)` for each kind.
- `fits`, `exceeds`: from the heights and widths in that list.
- `boxes`, `classes`: leave `classes` out and the error lists every `<name>` with its object count.

## Tested on

`zenodo-10476880-cochlear-hair-cells-bbox` (HCAT, one 4.6 GB zip, every member deflated). Every one of the 636
images but Stepanyan/031 (see limits) was opened and read through the snippet from a downloaded copy, with both label forms; 8 files of 8 layouts
were compared value for value with a separate `tifffile`/`imagecodecs` reading. Kinds per folder under
`to_zip/hcat-data/`, as (channels, dtype): files, height x width:

| folder | kinds |
|---|---|
| Confocal/Ballesteros | (2, uint16): 7, 1818x1842 to 6669x6516 |
| Confocal/Bird | (4, uint16): 34 and (3, uint16): 1, all 918x682 |
| Confocal/Cunningham | (3, uint16): 116, 1024x1024 |
| Confocal/Liberman/Human | (3, uint16): 41, up to 2664x2664; (3, uint8): 99, 470 to 2000 high, 1563 to 2664 wide |
| Confocal/Liberman/Primate, Rat | (3, uint8) PNG: 24, 650 to 950 x 1024; 41, 512 to 1024 x 1024 |
| Confocal/Indzhykulian/whole_cochlea | (3, uint8): 17, 6565 to 8772 high, 6520 to 8838 wide |
| Confocal/Manor/Spinning Disk | (3, uint8): 1, 9342x9315 |
| Confocal/Zhao | (3, uint8): 89, 966x1296 (first IFD at the end: read whole at open) |
| Confocal/Walters, Ricci | (2, uint16): 40, 2048x2048; Ricci 3 of (2, uint16) and 3 of (3, uint16), 1660x1660 |
| Confocal/Stepanyan | (4, uint16): 29, 1216x1920; file 031 see limits |
| Epifluorescence/Richardson-and-Kros | (3, uint8): 30, 720x960; (2, uint8): 8, 600x800 to 758x1011 |

In all: (2, uint16) 50, (2, uint8) 29, (3, uint16) 169, (3, uint8) 304, (4, uint16) 72, (4, uint8) 5,
(5, uint16) 6 files (Edge, Genedeva, Landegger, Manor/Airyscan, Rutherford, Shrestha, Tarchini and Velez are in
these counts; the error of a bind without `channels` lists them).

## Known limits

- **Fill.** A plane beyond its image is 0, which the file does not say. Size classes or one folder per array
  keep it small; the example's Liberman/Rat array is 40% fill.
- **`Confocal/Stepanyan/031_stepanyan_mouse_confocal.tif`** was saved as an array of [1216, 1920, 2], which
  tifffile stored as 1216 pages of 1920x2. It is read as stored, a kind of its own (channels: 1216), so
  `channels` leaves it out of every array; its boxes then lie outside the 1920x2 pages and raise.
- **Voxel size is not reported.** An array holds images of many pixel sizes and has one value to give. Each
  image's TXT states a pixel size (free text, not read by the snippet); the TXTs' `Image Shape` lines are wrong or
  permuted for about 100 files, which is why sizes come from the image headers.
- 8 of the 66,011 boxes have no height or width in the XML and cover no pixel; 22 reach past their image by a
  few pixels and are cut.
- BigTIFF, tiled or pyramidal files are decoded whole by tifffile, never by region.
