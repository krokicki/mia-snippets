# jpeg-zip-scaled-mask-pairs-canvas-i428

Grey pictures saved as JPEGs in a zip, and their binary masks: JPEGs of the same zip that are stored smaller than
the picture they were drawn on. One pair per z plane, the mask on its picture's grid.

Written for the 28 validation pairs of iOrganoAssay v1.1.0 (Zenodo 20351867), `6.Validation/{Ctrl,DSS}/`:
`<grp>_<nn>_BF.jpg` is a brightfield picture and `<grp>_<nn>_GT.jpg` its manual mask.

| | picture `*_BF.jpg` | mask `*_GT.jpg` |
|---|---|---|
| JPEG | baseline, 3 components | baseline or progressive, 3 components |
| size | 909 to 1082 high, 1116 to 1428 wide, 28 sizes | 606 to 721 high, 744 to 952 wide |
| content | grey; a caption and a scale bar drawn in colour at the bottom | black and white, greys from JPEG |

## What it returns

- `read: image`: the pictures, `zyx` uint8, one per z plane, sorted by member name.
- `read: mask`: the masks, `zyx` uint8, 0 and 1, plane k being the mask of picture k.

Both arrays have the same shape, `(pictures, canvas height, canvas width)`. `access` is `plane` (a region of a
plane costs decoding its file), `voxel_size_nm` is None (a JPEG's density is a print size).

**Pictures are read as grey.** A JPEG of one component is returned as it is. A JPEG of three components is
returned as its green sample, and only when it is a grey picture saved as colour: its red, green and blue samples
may differ in at most 2% of its pixels. In the files this was written for they differ in 0 to 0.6% of the pixels,
all in the bottom 45 rows, where a file name and a scale bar are drawn with coloured fringes; there the green
value is returned. A colour picture raises when it is read. This snippet returns no colour.

**Masks are thresholded at 128.** JPEG leaves greys around black and white (243 to 256 distinct values in each
of these files, 0.1 to 0.3% of the pixels between 64 and 191), so a pixel is 1 where the stored grey is 128 or
more. A mask
of three components must have three samples that are the same (2% of the pixels may differ), else it raises; one
with more than 5% of its pixels between 64 and 191 is a picture or a mask of several classes and raises.

**A frame line is read as 0.** A first or last row or column of a mask that is white from end to end (99% of
it), next to a row or column that is less than half white, is the frame of the export, not annotation. Two of the
28 masks have one, their last row (`Ctrl_01_GT.jpg`, `DSS_06_GT.jpg`); without this the picture's bottom edge
would be labelled over its whole width.

**A mask is put on its picture's grid by nearest neighbour.** For a picture of H x W and a mask stored as h x w,
picture pixel (y, x) takes mask pixel `((2y + 1) * h // (2H), (2x + 1) * w // (2W))`: the mask pixel that the
centre of the picture pixel falls in. Every mask value stays 0 or 1 and nothing is interpolated. This is done
only where the two JPEG headers show that the mask can be the whole picture made smaller: `h <= H`, `w <= W` and
`|h * W - w * H| <= 2 * min(H, W)`, i.e. height and width scaled by one factor to within 2 mask pixels (the sizes
are rounded: here the factors are 1.4978 to 1.5022, and the two of a pair disagree by at most 1.33 mask pixels).
A pair that fails raises, with both sizes and both factors: a mask that is larger than its picture, or that shows
another part of it, cannot be placed without knowing where it lies, and no file says that. A mask of its
picture's size is returned unchanged.

**Every plane is a canvas.** The pictures differ in size and an array has one shape, so a picture, or its mask,
sits unchanged in the centre of its plane, at row `(height - h) // 2` and column `(width - w) // 2`, and the rest
of the plane is 0, in both arrays. The fill is not data. Nothing is cropped.

## Urls

Each url is a member url, `<zip url>::<member name or glob>` (fnmatch; `*` also crosses `/`), which `io.expand`
resolves; the snippet takes globs. Every file is taken whole with `io.fetch(<zip url>::<member>)`: one request for
a member, inflated and CRC-checked by `io`, kept in the dataset cache. The zip itself is never opened or passed to
`zipfile`, so `harness fetch` of the binding's urls caches everything the arrays read (the label array reads the
pictures' headers, which are the raw array's urls). A url without `::` raises, and so does a zip inside a zip.

## Params

- `read`: `image` or `mask`. Needed; without it the error names the two.
- `images` (with `read: mask`): the member pattern of the pictures, in the zip of the masks. It is the glob of
  the raw array's url without the zip url. A mask belongs to the picture whose name is the same between its
  pattern's fixed start and end, the text before the first and after the last wildcard: with the masks' url glob
  `d/6.Validation/*/*_GT.jpg` and `images: d/6.Validation/*/*_BF.jpg`, both `Ctrl/Ctrl_01`. The planes are the
  pictures sorted by member name, so the mask array is in the image array's order whatever the masks are called.
  A mask without a picture, a picture without a mask, or two files with one key raise, naming them. Without
  `images`, or when a pattern matches nothing, the error lists the zip's folders that hold `.jpg`/`.jpeg`
  members, with how many and three names of each, which shows the suffixes to choose from.
- `canvas`: `[height, width]`. Leave it out first: open then fetches every picture and reads its header, takes
  the largest height and width, and for a mask array also reads every mask's header and checks every pair, so a
  pair that cannot be placed fails at open. `harness smoke` reports the canvas as y and x of the shapes. Give
  that canvas to both arrays to spare those requests: open then reads the zip's directory alone, and each pair is
  fetched and checked when its plane is read; a picture larger than the canvas raises there. Nothing else
  chooses it, and no param needs `harness describe`.

With several urls the image array's planes are the urls in order, each sorted by name; the mask array's are the
zips in the order the urls name them, each zip's pictures sorted by name. One glob url per zip gives both the
same order.

## Limits

- Pictures are returned as one grey plane. Colour pictures and masks painted in class colours are refused.
- Binary masks only: one class, thresholded.
- A mask is placed only as the whole picture made smaller. The files do not say how a mask was made; that a mask
  lies on its picture was checked for this dataset by reading it (see the example binding), not by the snippet.
- Edge pixels of a mask are as JPEG and the threshold leave them; on the picture's grid a mask pixel covers 1.5
  picture pixels each way, so an outline is known to about a picture pixel.
- The fill around a picture is 0 in both arrays and cannot be told from data by its value.
- Whole files are fetched: one request for each file of a plane that is read (two for a mask plane: its
  picture's header gives the grid).
