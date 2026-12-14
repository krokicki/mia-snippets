# jpeg-zip-masks-green-outlines-krokicki-233

Reads **labels that a zip holds as JPEG pictures**, one member per z plane, as `uint8` 0/1 (`zyx`, or `yx` for
one file). It reads two kinds of file, chosen by `read`:

- `read: mask`: a two-valued mask that was saved as a lossy JPEG, grey or with three equal samples. A pixel is 1
  where its grey value is 128 or more.
- `read: outline` and `read: region`: an **overlay**, a copy of a colour picture with the annotation drawn over
  it as thin green lines. The annotation is in no file by itself, so the overlay is read together with its
  picture from the same zip, and a pixel is a mark where the overlay is greener than the picture. `outline`
  gives the mark pixels. `region` gives the marks and every pixel they close off: an outline drawn round an
  object, filled.

It reads no raw pictures. Bind those with `jpeg-zip-glob` and pair each array of this snippet with it.

## Params

Every array needs `read` and `glob`; `outline` and `region` also need `suffix`. None is marked required, so that
the snippet's own error says what the zip offers. Nothing here needs `harness describe`: an error about `glob` or
`suffix` lists the zip's member names with each run of digits written `<n>` and counted, e.g.
`IMGS/<n>.jpg (252), IMGS/<n>GT.jpg (252), IMGS/<n>MS.jpg (252), IMGS/<n>R.jpg (252), IMGS/BW_<n>.jpg (7),
IMGS/im<n>.jpg (7)`.

- **URLs.** Each URL names one zip. It is read by range (its directory at open, a member's bytes when a plane is
  read, deflated members included); a server without Range raises `NeedsFetch` and the zip is staged whole with
  `io.fetch`. Several URLs are concatenated in binding order.
- **`read`**: `mask`, `outline` or `region`, as above. Any other value raises with the three choices. Which of
  them a file is cannot be read from its name; look at one file. A mask is black and white. An overlay looks
  like its picture with lines on it. Use `region` when the lines are closed outlines round the objects and the
  label is to be the objects, `outline` when the lines themselves are wanted.
- **`glob`**: an `fnmatch` pattern over the member names of each zip (`*` also crosses `/`). It picks the masks or
  the overlays, never the pictures. A zip with no match raises.
- **`suffix`** (`outline`, `region`): the text an overlay's member name has before its extension and its
  picture's name lacks: `GT` where `IMGS/1GT.jpg` is drawn on `IMGS/1.jpg`. An overlay whose name does not end
  with it, or whose picture is not in the zip, raises, naming the file. `mask` refuses a `suffix`.

**Order of the planes.** Masks are sorted by member name. Overlays are put in the order of their *pictures'*
names, so an overlay array has the planes of a `jpeg-zip-glob` array whose glob matches exactly those pictures
(`IMGS/[0-9][0-9]GT.jpg` with suffix `GT` pairs with `IMGS/[0-9][0-9].jpg`). The two orders can differ: `10GT`
sorts before `1GT`, `1` before `10`. For masks the binding's author checks that the two sorted lists pair
(`BW_00122.jpg` .. `BW_00128.jpg` against `im00122.jpg` .. `im00128.jpg`).

## Values

**`mask`.** A grey JPEG `(Y, X)`, or a three-sample one whose samples agree within 8 (their mean is used); a
file whose samples differ by more is a colour picture and raises. The plane is 1 where the value is at least
128. A two-valued mask saved as JPEG holds values near 0 and near 255, so a plane with more than 2% of its
pixels from 64 to 191 raises: it is a grey picture, and a threshold would cut through it.

**`outline`.** Overlay and picture must both be three-sample JPEGs of one size. With `g = G - (R + B) / 2`, a
pixel is a mark where `g` of the overlay exceeds `g` of the picture by more than 40. This is a change of chroma
towards green, whatever the picture's own colour and brightness there. The two files are separate JPEG
encodings, so they differ a little everywhere: in the example's 106 crops without any mark `g` moves by at most
7 and a sample by at most 8, and the marks move `g` by 40 to 180. A pixel whose sample changes by more than 64
without being a mark is a change of another colour; more than 0.2% of a plane of those raises (the overlay is
of another picture, or its marks are not green).

**`region`.** The marks, and every pixel that they separate from the outside. The outside is the largest
4-connected piece of the pixels without a mark; everything else is 1. So a closed outline is filled, and an
outline that the picture's edge cuts is filled up to the edge. If the largest piece is less than half of the
plane, the snippet raises instead of guessing which side is outside. A plane without marks is all 0.

`dtype` is `uint8`, `voxel_size_nm` is `None` (a JPEG's JFIF density is a print size). `access` is `plane`: a
file is decoded whole whatever the region, and the last plane made is kept, so the regions of one plane cost
one decode. `open_array` reads each zip's directory and decodes the first file for the plane size; a file of
another size raises when it is read.

## What was found in the example's files

`examples/zenodo-20149775-pap-smear-nuclei-segmentation.yaml`: one 7.4 MB zip at zenodo.org, 1022 JPEGs in
`IMGS/`. The issue asked whether the ground-truth marks are contours or filled regions, and whether the `BW`
masks mark nuclei. Measured on all files of a downloaded copy:

- **The `<n>GT.jpg` marks are contours**: closed ellipses, one pixel wide, drawn in green round each nucleus on
  a copy of crop `<n>.jpg`. They are not filled. Read as `region`, the 252 crops hold 694 separate regions (the
  Zenodo description states 711 nuclei; ellipses that touch count once), every one with pixels inside its line,
  30 of them cut by the crop's edge and closed by it. 106 crops have no mark and give an empty plane. A region
  is at most 5.3% of a crop.
- **The detected line is wider than the drawn one.** The JPEGs store chroma at half resolution (4:2:0), so the
  green of a one-pixel line spreads over 2 to 4 pixels. Brightness would give the thin line but leaves gaps (60
  of the outlines no longer close), so chroma is used. A region therefore reaches about one pixel beyond the
  drawn line.
- **The `BW_00122..00128.jpg` masks are filled blobs on the nuclei** of `im00122..00128.jpg`, seen by drawing
  their edges on the images. They hold the values 0 to 2 and 253 to 255, three equal samples; `BW_00123.jpg`
  also has a one-pixel rim of 193 to 197 round each blob, which the threshold counts as the blob. 0.2% to 2.4%
  of a plane is 1.
- **The crops are tiles of the full images**: crop `n` is image `122 + (n-1) div 36`, column
  `((n-1) mod 36) div 6`, row `(n-1) mod 6` of a 6 by 6 grid of 340 by 256 tiles, encoded again (mean
  difference 0.01 to 1.6 grey levels). So the same nuclei are annotated twice, by the `BW` blobs on the full
  images and by the `GT` ellipses on the crops. The two are different drawings (overlap of 0.46 to 0.59 as
  intersection over union per image, a few objects in one and not the other). The Zenodo description does not
  say who drew which.

## Known limits

- Green marks only, and the check on changes of another colour is a guard, not a test of the colour. The zip's
  `<n>R.jpg` overlays carry white and red outlines: 192 of the 252 are refused by it; the other 60 have no
  outline or few enough to stay under its 0.2%, and 11 of them give some mark pixels where a white line crosses
  a red cell. Do not bind them.
- An outline with a gap is not filled: `region` then gives its line alone. None of the example's has one.
- `region` fills whatever the marks close off, a ring's hole included, and gives one class: touching or nested
  outlines are one region. It does not number objects.
- The thresholds (128; 40, 64, 0.2%, 50%) are constants measured on the example, not params.
- Lossy masks: a blob's edge is where the stored value crosses 128, which JPEG may have moved by a pixel.
- The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
  commit that adds it); a binding written by the worker names a commit that contains the snippet.
