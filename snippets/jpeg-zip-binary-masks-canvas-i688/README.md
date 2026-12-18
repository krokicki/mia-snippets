# jpeg-zip-binary-masks-canvas-i688

Reads **binary masks saved as grey 8 bit JPEGs that differ in height and width**, members of a zip, as labels:
one mask per z plane (`zyx`, `uint8`), **1 where the stored grey is 128 or more and 0 elsewhere**, each in the
centre of a canvas the binding gives. The pictures the masks were drawn on are JPEG members of **another zip**
(or of the same one), and open checks every mask against its picture: the same name, the same height and width.

It joins two readers that each do half of this:

- `jpeg-zip-binary-masks-glob-krokicki-416` thresholds such masks, but takes the first mask's size for all and
  looks for the pictures in the masks' own zip;
- `jpeg-zip-grey-canvas-glob-krokicki-91` puts pictures of differing size on a canvas, but reads no labels.

A mask of height h and width w lies at row `(H - h) // 2` and column `(W - w) // 2` of its `H x W` plane, which
is where `jpeg-zip-grey-canvas-glob-krokicki-91` (and `jpeg-zip-canvas-glob`) puts a picture of that size on
that canvas. The rest of the plane is 0. Nothing is cropped or resampled.

## What it reads

- **URLs.** Each URL names one zip that holds masks: a plain `<zip url>`, or `<outer zip url>::<inner zip
  member>` for a zip nested in another (an outer member glob is expanded with `io.expand`). Several URLs are
  concatenated in binding order; a zip named twice raises. The mask pattern is a param and not a `::<glob>` part
  of the URL, so that the URL is the zip (one download for `fetch` and `stage`, not one request per mask). A URL
  with two `::` raises with that explanation.
- **Masks** (`glob`). Members whose name matches, stored or deflated, sorted by member name as strings. Each is
  an 8 bit JPEG with one component. A JPEG with three components, a 12 bit one or a file that is not a JPEG
  makes open fail, naming the file and what it is.
- **Pictures** (`images`, `images_urls`). Never decoded: the zip's directory and each picture's frame header
  (height, width) are read, to check the masks against. A picture may have one component or three.
- **Values.** 0 and 1. JPEG is lossy: a mask drawn as 0 and 255 comes back with a few greys next to each (0 to
  26 and 230 to 255 in the example, up to 46 distinct values in a file), which a reader of the stored values
  hands on as dozens of label ids. A mask with no pixel at 128 or above is a plane of 0, not an error.
- **Array.** Axes `zyx`; `z` is there for one mask too, as in the picture reader. It is a stack of independent
  images in name order, not depth. `access` is `plane`. Voxel size `None`: a JPEG's JFIF density is a print
  size.

## What open checks

Open reads the directory of the masks' zip and of the pictures' zip, and the first 4096 bytes of every mask and
every picture (the whole file where the frame header lies later, behind an EXIF block). Nothing is decoded. It
fails unless:

1. **the names pair.** The masks and the pictures, each sorted by member name, are the same names plane by plane
   once each pattern's fixed start and end are taken off: the text before its first wildcard and after its last
   one. `Cells/*.jpg` leaves `100_ACHN` of `Cells/100_ACHN.jpg`, and `[0-9]*_[!B]*.jpg` leaves `100_ACHN` of
   `100_ACHN.jpg`. A mask without a picture, a picture without a mask, or the same names in another order (a
   suffix such as `_mask` can do that) raises, naming them;
2. **every mask is a grey JPEG** (one component of 8 bits);
3. **every mask fits the canvas**;
4. **every mask has its picture's height and width.** A mask is centred by its own size and its picture by its
   own, so a pair of different sizes would not lie on the same pixels; the error names the planes and both sizes.

The harness compares only the shapes of a label array and its raw, and both are the canvas here. These four
checks are what says that plane k of the labels is the mask of plane k of the raw, pixel for pixel.

At `read`, a file in which more than 5% of the pixels are greys from 64 to 191 raises: a binary mask saved as
JPEG has next to none (none in the example's 1,852 masks), a picture most of its pixels, and thresholding a
picture gives a label that means nothing.

## Params and how each is chosen

Every choice can be made from this snippet's own errors (`harness smoke` shows them); none needs `harness
describe`.

- **`glob`**: the masks of one array, anchored at their folder (`Cells/*.jpg`; `*` also crosses `/`). Without
  it, or when it matches nothing, the error lists the zip's folders, each with its number of files and its first
  file: `... has Cells/ (926 files, e.g. Cells/100_ACHN.jpg), Nuclei/ (926 files, e.g. Nuclei/100_ACHN.jpg)`.
  One array per folder of masks, i.e. per class.
- **`images`**: the pattern of the pictures, which is the `glob` the raw array is bound with. Without it, or
  when it matches nothing, the error lists the folders of the pictures' zip. Where the pictures' zip holds
  pictures without a mask, the pairing error names them (`0 masks have no picture and 250 pictures no mask
  ('100_Background.jpg', ...)`); narrow the pattern, in the raw array and here alike, until the two pair.
- **`images_urls`**: the zip of the pictures of each URL, in the URLs' order: the URL(s) the raw array is bound
  with. Leave it out when the pictures are members of the masks' own zip.
- **`canvas`**: `[height, width]`, the canvas the raw array is bound with. Bind without it once: the error states
  the masks' sizes, e.g. `the 926 masks are 386 to 2160 pixels high and 512 to 2160 wide (height x width; 37 fit
  512x512, 37 fit 1024x1024, 358 fit 2048x2048, 926 fit 4096x4096); the tallest is Cells/100_ACHN.jpg
  (2160x2160), the widest Cells/100_ACHN.jpg (2160x2160); the smallest canvas that holds them all is canvas:
  [2160, 2160]`. A canvas smaller than a mask gives the same statement and names one mask that does not fit.

**Bind the raw so that it has the same planes.** The raw array must hold exactly the pictures `images` chooses,
on the same canvas, in member name order: with `jpeg-zip-grey-canvas-glob-krokicki-91` that is the same `glob`
and `canvas` and no `skip_larger` or `skip_fitting` (this snippet has no size classes; a raw that leaves
pictures out has other planes than its labels, and the harness sees it only where the plane counts differ).

## Known limits

- **Open costs the start of every picture.** `io` reads in 1 MiB blocks, so where the pictures are smaller than
  that it is every block of their part of the zip: all 540 MB of the example's picture zip. A raw bound with
  `jpeg-zip-grey-canvas-glob-krokicki-91` reads the same blocks at its own open, and the arrays of one job share
  them (the example's smoke fetched 547 MB for the raw and both label arrays together). Members closer together
  than 1 MiB are read in one request of up to 64 MiB, not one per member. A label array opened in a job of its
  own pays for the pictures' zip again.
- Each mask is inflated and decoded whole when a region meets it; the last one decoded is kept, so the patches
  of one plane cost one decoding. A region that lies beside the mask reads nothing.
- The threshold is 128 and bright is 1. Masks drawn dark on white, or with a class per grey level, are not read;
  the mid-grey check refuses the second kind when the classes lie between 64 and 191 and cannot tell the first.
- Pixels within a pixel or two of an edge may differ from the mask as it was drawn before JPEG.
- The mid-grey check looks at the whole file at `read`, not at open, and a picture that is nearly all very dark
  or very bright passes it.
- Masks stored at another scale than their picture are refused (check 4), not resampled. Pictures that are not
  JPEGs cannot be checked and are refused.
- The canvas adds pixels the files do not hold. The 0 around a mask says nothing about the picture there, which
  is the raw reader's fill.
- A deflated inner zip, or a server ignoring Range, is fetched whole at open.
- Baseline JPEG masks, deflated members of a plain zip URL, with the pictures in a second plain zip URL, are the
  example's. Stored members, nested zips, several URLs, pictures in the masks' own zip, a server without Range,
  a frame header behind a long segment and the error paths for unfit files were exercised on synthetic data
  only; progressive JPEGs were not exercised (their frame header has the same layout, and
  `imagecodecs.jpeg_decode` reads them).

## Example

`examples/edmond-3-ajbv1s-evican-cell-nucleus-coco.yaml`: EVICAN (Edmond doi:10.17617/3.AJBV1S), the validation
set. `EVICAN_val2019.zip` (datafile 102911, 540,012,671 bytes) holds 1,176 JPEGs at its top level: 926 pictures
`<n>_<CellLine>.jpg` and 250 `<n>_Background.jpg`, which have no mask. `EVICAN_val_masks.zip` (datafile 102908,
19,207,554 bytes) holds `Cells/` and `Nuclei/`, 926 grey baseline JPEGs each under the pictures' names, all
deflated members.

Measured on all files:

- the pictures and their masks come in five sizes: 2160x2160 (568), 2048x2048 (206), 1038x1376 (70), 1024x1360
  (45) and 386x512 (37), each mask of both folders of its picture's size;
- the masks store 0 to 26 and 230 to 255, and no pixel of any of the 1,852 lies between 64 and 191;
- no mask is empty. The share of 1 within a mask is 1.1% in the median for the cells (at most 25%) and 0.2% for
  the nuclei: only some cells of a picture are outlined, and the pictures show many more.

Bound as one raw (`jpeg-zip-grey-canvas-glob-krokicki-91`, `samples: grey`, canvas 2160x2160) and two label
arrays of this snippet, all `zyx` (926, 2160, 2160). Every one of the 1,852 planes was read through the snippet
and compared with a separate decoding of the downloaded mask zip, thresholded and placed by other code: all
equal. `Cells/100_ACHN.jpg` (2160x2160, plane 0) was read first, then `Cells/204_Caco-2.jpg` (2048x2048, plane
115, at row 56 and column 56) and `Cells/830_MCC.jpg` (1024x1360, plane 810, at row 568 and column 400), and
the same three of `Nuclei/`; on the two smaller planes the raw's pixels are nonzero in exactly those rows and
columns, and the labels are 0 outside them. `harness smoke` passes with 0 warnings. `harness describe --binding
--planes 12` (which raised on the draft's reader) gives one id on ten of its planes, plane 115 (2048x2048) and
plane 810 (1024x1360) among them, and none on two (z 270 and 347, 2160x2160 pictures whose masks lie outside
the central 1024x1024 it measures). `harness crop --n 4` made 4 of 4 crops with each of three seeds, none
rejected. Outlines drawn over the picture on a 2048x2048, a
1024x1360 and a 386x512 plane follow the cells.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
