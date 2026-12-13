# jpeg-zip-binary-masks-glob-krokicki-416

Reads **binary masks that were saved as grey 8-bit JPEGs**, members of a zip, as labels: one mask per z plane,
`uint8`, **1 where the stored grey is 128 or more and 0 elsewhere**.

JPEG is lossy. A mask drawn as 0 and 255 comes back with a few greys next to each of them along its edges (0 to
9 and 246 to 255 in the files this was written for, up to 19 distinct values per file). A reader that returns
the stored values (`jpeg-zip-glob`) hands those on as 15 or 16 label ids with hundreds of specks each. This
snippet returns the two values the mask was drawn with.

It reads masks only. The pictures they belong to are read by a picture reader (`jpeg-zip-glob` in the
example), and this snippet orders its planes the way that reader does.

- **URLs.** Each URL names one zip that holds masks: a plain `<zip url>`, or `<outer zip url>::<inner zip
  member>` for a zip nested in another; an outer member glob (`<outer zip url>::*/masks.zip`) is expanded with
  `io.expand`. Several URLs are concatenated in binding order. The pattern for the masks is a param, not a
  second `::` part, as in `jpeg-zip-glob`.
- **Files.** Baseline or progressive JPEG with one component of 8 bits, as `imagecodecs.jpeg_decode` returns
  it. All masks of one array have the size of the first.
- **Axes.** `zyx` for several masks, `yx` for one (what `jpeg-zip-glob` gives for the same number of grey
  pictures, so the two pair). z is a stack of independent images in member name order, not depth.
- **Values.** 0 and 1, `uint8`. A mask with no pixel at 128 or above is a plane of 0 and is not an error (a
  closed wound, in the example).
- **Access.** `plane`: a JPEG is decoded whole whatever the region; the last mask is kept, so the crops of one
  plane cost one decode. The zip is read by range where `io.open` can (its directory at open, a mask's bytes
  when `read` asks); a deflated inner zip is staged whole with `io.fetch`.
- **Open** reads each zip's directory and the first mask's bytes, of which it parses the frame header (size,
  components, bit depth). It decodes nothing.
- **Voxel size.** `None`: a JPEG's JFIF density is a print size.

## Params and how each is chosen

No param needs `harness describe`: the snippet's own errors list what the zip offers.

- **`glob`**: the `fnmatch` pattern of the masks' member names (`*` also crosses `/`), e.g.
  `wounds_dataset_v1/masks/*/*.jpg` for masks in four subfolders. Run `harness smoke` without it: open fails
  with the zip's folders that hold `.jpg`/`.jpeg` members, how many each holds and one name of each, e.g.
  `'wounds_dataset_v1/masks/mrc5/' 46 (e.g. 'test_MRC-5_E02_C6_000.jpg')`. Choose the folders of the masks
  and anchor the pattern there. A pattern that matches nothing fails the same way.
- **`images`** (optional): the pattern of the pictures in the same zip, which is the `glob` the raw array is
  bound with. Open then checks, from the zip's directory alone, that plane k of the masks is the mask of plane
  k of the pictures. Both lists are sorted by full member name, the order `jpeg-zip-glob` gives its planes. A
  name's **pairing part** is what is left when its pattern's fixed start and end are taken off: the text
  before the pattern's first wildcard and after its last one. `wounds_dataset_v1/masks/*/*.jpg` and
  `wounds_dataset_v1/images/*/*.jpg` leave `mrc5/train_MRC-5_E02_C6_111` of both
  `wounds_dataset_v1/masks/mrc5/train_MRC-5_E02_C6_111.jpg` and
  `wounds_dataset_v1/images/mrc5/train_MRC-5_E02_C6_111.jpg`. The two lists of pairing parts must be equal
  plane by plane. Otherwise open raises with the masks that have no picture, the pictures that have no mask,
  or, when all pair but the names sort differently (a mask suffix such as `_mask` can do that), the first
  plane where they part. Without `images` nothing is checked: the harness compares shapes only, and a
  missing mask would shift every later plane by one. Give it whenever the labels pair with a raw from the
  same zip.

## What raises instead of being guessed

- **A colour JPEG** (three components), at open for the first file and at `read` for any other, before it is
  decoded: `... is a colour JPEG (3 components, 2048 x 2048)`. A grey mask saved as RGB is not read; that is
  another snippet.
- **A picture bound as masks.** A file in which more than 5% of the pixels are greys from 64 to 191 raises at
  `read` with the share and the stored range. A binary mask saved as JPEG has next to none of them (none at
  all in the 445 masks of the example; 0.01 to 0.02% in the JPEG masks of another dataset bound in this
  repository), a bright-field picture most of its pixels (99.5% in the example's first frame). Thresholding
  such a file would give a label that means nothing.
- A member that is not a JPEG (the error shows its first bytes), a JPEG that is not 8-bit, a mask whose size
  differs from the first mask's, a url with two `::`, the same zip named twice.

## Known limits

- The threshold is 128 and bright is 1. Masks drawn dark on white, or with a class per grey level, are not
  read; the mid-grey check refuses the second kind when the classes lie between 64 and 191 and cannot tell
  the first.
- Pixels within a pixel or two of an edge may differ from the mask as it was drawn before JPEG; the snippet
  cannot know.
- Sizes are checked against the first mask at `read`, not at open (one header per file would be one request
  per file).
- `images` compares names in one zip. Pictures in another zip, or paired by anything but a common part of
  the name, are not checked.
- The mid-grey check looks at the whole file, so a picture that is nearly all very dark or very bright
  (below 64 or from 192) passes it.

## Example

`examples/zenodo-24416065-scratchseg-wound-healing-masks.yaml`: ScratchSeg, one 367 MB zip at zenodo.org with
445 bright-field frames of scratch (wound healing) assays in `wounds_dataset_v1/images/<cell line>/` and their
wound masks under the same names in `wounds_dataset_v1/masks/<cell line>/`, all 2048 x 2048 grey 8-bit JPEGs,
deflated members; 200 of the names hold spaces, commas and `%`. The raw is `jpeg-zip-glob`, `zyx` (445, 2048,
2048); the labels are this snippet with `images` set, the same shape, 0/1. 1 is the wound, the cell-free gap
(the white of the masks lies on the smooth area between the cell fronts); 24 planes are all 0 (the wound has
closed). The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name
the commit that adds it); a binding written by the worker names a commit that contains the snippet.
