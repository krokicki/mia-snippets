# jpeg-zip-rgb-binary-masks-glob-i516

Reads **black-and-white masks that were saved as colour JPEGs**, members of a zip, as labels: one mask per z
plane, `uint8`, **1 where the mask's grey is 128 or more and 0 elsewhere**.

Such a file has three components, though the mask has one plane: the red, green and blue of every pixel are
the same number. The snippet decodes the file, checks that the three are equal in every pixel, and takes that
plane. A file in which they differ anywhere is a picture or coloured marks and raises.

JPEG is lossy. A mask drawn as 0 and 255 comes back with a few greys next to each of them along its edges (0
to 2 and 253 to 255 in the files this was written for; one of the seven also holds 193 to 197 on the rim of
its regions). A reader that returns the stored values hands those on as 5 to 10 label ids, each in tens to
thousands of specks. This snippet returns the two values the mask was drawn with.

It reads masks only. The pictures they belong to are read by a picture reader (`jpeg-zip-glob` in the
example), and this snippet orders its planes the way that reader does.

- **URLs.** Each URL names one zip that holds masks: a plain `<zip url>`, or `<outer zip url>::<inner zip
  member>` for a zip nested in another; an outer member glob (`<outer zip url>::*/masks.zip`) is expanded with
  `io.expand`. Several URLs are concatenated in binding order. The pattern for the masks is a param, not a
  second `::` part, as in `jpeg-zip-glob`.
- **Files.** Baseline or progressive 8-bit JPEG of three components whose samples are equal in every pixel, as
  `imagecodecs.jpeg_decode` returns them. A JPEG of one component (a grey mask) is taken as it is, so a folder
  that mixes the two reads as one array. All masks of one array have the size of the first.
- **Axes.** `zyx` for several masks, `yx` for one (what `jpeg-zip-glob` gives the pictures, less its `c`, so
  the two pair). z is a stack of independent images in member name order, not depth.
- **Values.** 0 and 1, `uint8`. A mask with no pixel at 128 or above is a plane of 0 and is not an error.
- **Access.** `plane`: a JPEG is decoded whole whatever the region; the last mask is kept, so the crops of one
  plane cost one decode. The zip is read by range where `io.open` can (its directory at open, a mask's bytes
  when `read` asks); a deflated inner zip is staged whole with `io.fetch`.
- **Open** reads each zip's directory and the first mask's bytes, of which it parses the frame header (size,
  components, bit depth). It decodes nothing.
- **Voxel size.** `None`: a JPEG's JFIF density is a print size.

## Params and how each is chosen

No param needs `harness describe`: the snippet's own errors list what the zip offers.

- **`glob`**: the `fnmatch` pattern of the masks' member names (`*` also crosses `/`), e.g. `IMGS/BW_*.jpg`.
  Run `harness smoke` without it: open fails with the zip's `.jpg`/`.jpeg` members by folder and **kind of
  name**, which is the name with each run of digits written `#`, how many each kind has and one name of each:

  ```
  'IMGS/' '#.jpg' 252 (e.g. '1.jpg'); 'IMGS/' '#GT.jpg' 252 (e.g. '100GT.jpg'); 'IMGS/' '#MS.jpg' 252 (e.g.
  '100MS.jpg'); 'IMGS/' '#R.jpg' 252 (e.g. '100R.jpg'); 'IMGS/' 'BW_#.jpg' 7 (e.g. 'BW_00122.jpg'); 'IMGS/'
  'im#.jpg' 7 (e.g. 'im00122.jpg')
  ```

  The kinds are there because masks, pictures and other images may share one folder, as here, and differ in
  their names only. Choose the kind of the masks and anchor the pattern at its folder and at the part of the
  name that sets it apart (`BW_`). A folder with more than 12 kinds of name is one row with its count. A
  pattern that matches nothing fails the same way.
- **`images`** (optional): the pattern of the pictures in the same zip, which is the `glob` the raw array is
  bound with. Open then checks, from the zip's directory alone, that plane k of the masks is the mask of plane
  k of the pictures. Both lists are sorted by full member name, the order `jpeg-zip-glob` gives its planes. A
  name's **pairing part** is what is left when its pattern's fixed start and end are taken off: the text
  before the pattern's first wildcard and after its last one. `IMGS/BW_00*.jpg` and `IMGS/im00*.jpg` leave
  `122` of both `IMGS/BW_00122.jpg` and `IMGS/im00122.jpg`. The two lists of pairing parts must be equal plane
  by plane. Otherwise open raises with the masks that have no picture and the pictures that have no mask,
  together with the pairing parts of each side (`IMGS/BW_*.jpg` against `IMGS/im00*.jpg` leaves `00122`
  against `122`: write the `00` into both patterns or neither), or, when all pair but the names sort
  differently, the first plane where they part. Without `images` nothing is checked: the harness compares
  shapes only, and a missing mask would shift every later plane by one. Give it whenever the labels pair
  with a raw from the same zip.

## What raises instead of being guessed

- **Samples that differ.** A colour JPEG in which the red, green and blue of any pixel are not equal raises
  at `read`, with the share of such pixels and the largest difference: `... the red, green and blue of a pixel
  differ in 100.00% of its pixels (by up to 124 of 255)`. That is a picture, or marks drawn in colour over
  one (the example's `<n>GT.jpg`), and no plane of it is the mask. Equality is exact. A grey image that an
  encoder turns into luminance and two flat chroma planes decodes to three equal samples whatever the
  quality and chroma subsampling, so no tolerance is needed for the files this is for, and none is given.
- **A picture bound as masks.** A file in which more than 5% of the pixels are greys from 64 to 191 raises at
  `read` with the share and the stored range. A binary mask saved as JPEG has next to none of them (none at
  all in the seven masks of the example).
- A JPEG of two or four components (CMYK), a member that is not a JPEG (the error shows its first bytes), a
  JPEG that is not 8-bit, a mask whose size differs from the first mask's, a url with two `::`, the same zip
  named twice.

## Known limits

- The threshold is 128 and bright is 1. Masks drawn dark on white, or with a class per grey level, are not
  read; the mid-grey check refuses the second kind when the classes lie between 64 and 191 and cannot tell
  the first.
- Pixels within a pixel or two of an edge may differ from the mask as it was drawn before JPEG; the snippet
  cannot know. A grey that a file keeps on the rim of its regions (193 to 197 in one mask of the example,
  0.2% of its pixels) is 1 when it is 128 or more.
- The three samples are compared after decoding, so a colour JPEG is decoded to three planes (three times
  the memory of the mask, for the moment of the check).
- Sizes, and the samples' equality, are checked at `read`, file by file, not at open (one header per file
  would be one request per file).
- `images` compares names in one zip. Pictures in another zip, or paired by anything but a common part of
  the name, are not checked.
- The mid-grey check looks at the whole file, so a grey picture that is nearly all very dark or very bright
  (below 64 or from 192) passes it.
- The grey (one component) path was tested on files made for the test, not on a dataset's.

## Example

`examples/zenodo-20149775-pap-smear-nuclei-segmentation.yaml`: one 7.4 MB zip at zenodo.org whose folder
`IMGS/` holds 1022 JPEGs of six kinds. Bound are the seven full Pap smear pictures `im00122..im00128.jpg`
(2040 x 1536 RGB; `jpeg-zip-glob`, `zcyx` (7, 3, 1536, 2040)) and their masks `BW_00122..BW_00128.jpg`, colour
JPEGs with three equal samples (this snippet with `images` set, `zyx` (7, 1536, 2040), 0/1). 1 is a nucleus:
the white of a mask is a filled ellipse over each dark nucleus of the picture, 727 regions in the seven
planes, 0.2% to 2.4% of a plane. The 252 crops `<n>.jpg` of the same folder are the 6 x 6 tiles of those seven
pictures saved again, and are not bound. The example binding's `snippets_commit` is the commit before this
snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a commit
that contains the snippet.
