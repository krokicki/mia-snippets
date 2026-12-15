# jpeg-zip-binary-masks-canvas-glob-krokicki-439

Reads **binary masks that were saved as grey 8-bit JPEGs and differ in height and width**, members of a zip, as
labels: one mask per z plane (`zyx`, `uint8`), **1 where the stored grey is 128 or more and 0 elsewhere**, each
mask **in the centre of a canvas the binding gives**.

It joins what two earlier snippets do apart:

- `jpeg-zip-binary-masks-glob-krokicki-416` thresholds, but all its masks must have one size;
- `jpeg-zip-grey-canvas-glob-krokicki-91` places grey JPEGs of differing size on a canvas, but returns the stored
  greys. JPEG is lossy: a mask drawn as 0 and 255 comes back with greys along its edges (68 to 83 distinct
  values per file in the example), and read as stored those are dozens of label ids (69 and 71 on two planes
  of the example).

It reads masks only. The pictures they were drawn on are read by `jpeg-zip-canvas-glob`, and this snippet orders
and places its planes as that reader does, so a mask lies on its picture when both arrays are bound with the same
canvas.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is `params.canvas`
(height, width). A mask of h x w sits at row `(height - h) // 2` and column `(width - w) // 2`; the rest of the
plane is 0. Nothing is cropped or resampled.

## What it reads

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another (an outer member glob is expanded with `io.expand`). Several URLs are concatenated in binding
  order; a zip named twice raises. The pattern of the masks is a param and not a `::<glob>` part of the URL, as in
  `jpeg-zip-canvas-glob`; a URL with two `::` raises.
- **Masks** (`glob`). Members whose name matches, stored or deflated, sorted by member name as strings. Each must
  be a JPEG with one component of 8 bits.
- **Array.** Axes `zyx`, also for one mask (what `jpeg-zip-canvas-glob` gives, with `c` for colour pictures: the
  shapes agree on every axis but `c`). z is a stack of independent images in name order, not depth. dtype
  `uint8`, values 0 and 1. A mask with no pixel at 128 or above is a plane of 0 and not an error. `access` is
  `plane`. Voxel size `None`: a JPEG's JFIF density is a print size.
- **Open** reads each zip's directory and the frame header of every mask (and of every picture with `images`).
  It decodes nothing. `read` inflates and decodes the masks of the planes it is asked for, whole (a JPEG has no
  smaller unit); the last one is kept, so the crops of one plane cost one decoding. A region that lies beside
  the mask reads nothing.

## Params and how each is chosen

No param needs `harness describe`: the snippet's own errors (`harness smoke` shows them) state what the zip
offers.

- **`glob`**: the `fnmatch` pattern of the masks' member names (`*` also crosses `/`). Bind without it: open
  fails with the zip's folders that hold `.jpg`/`.jpeg` members, how many each holds and one name of each, e.g.
  `'TSR-CRC-TSR-evaluation-set/image/' 60 (e.g. 'image-100001.jpg'); 'TSR-CRC-TSR-evaluation-set/mask/' 60 (e.g.
  'mask-100001.jpg')`. Anchor the pattern at the masks' folder. A pattern that matches nothing fails the same
  way.
- **`canvas`**: `[height, width]`, **the canvas the raw array is bound with**. Bind without it once: the error
  states the masks' sizes, e.g. `the 60 masks are 1978 to 1979 pixels high and 1979 to 1979 wide (height x
  width: 33 of 1978x1979, 27 of 1979x1979); the tallest is .../mask/mask-100002.jpg (1979x1979), the widest
  .../mask/mask-100001.jpg (1978x1979); the smallest canvas that holds them all is canvas: [1979, 1979]`. A canvas that a mask does not fit gives the same
  statement. A canvas larger than the smallest is allowed (the raw's canvas decides).
- **`images`** (optional, give it whenever the raw array is read from the same zip): the pattern of the
  pictures, which is the `glob` the raw is bound with. Open then checks two things for every plane.
  - *Names.* Masks and pictures are each sorted by member name. A name's pairing part is what is left when its
    pattern's fixed start and end are taken off, i.e. the text before the pattern's first wildcard and after its
    last: `.../mask/mask-*.jpg` and `.../image/image-*.jpg` leave `100001` of `mask-100001.jpg` and of
    `image-100001.jpg`. The two lists of pairing parts must be equal plane by plane; otherwise open raises with
    the masks that have no picture, the pictures that have no mask, or the first plane where the two orders
    part. So put what differs between a mask's name and its picture's into the fixed parts: with
    `.../mask/*.jpg` and `.../image/*.jpg` the parts are `mask-100001` and `image-100001`, and open says they do
    not pair.
  - *Sizes.* Each mask must have the height and width of its picture, read from the picture's frame header. A
    mask is placed by its own size, so one that is 1978x1979 beside a picture of 1979x1978 would lie a pixel
    off; open raises and names such pairs.

  Without `images` nothing is checked: the harness compares array shapes only, which the canvas makes equal
  whatever the files hold.
- **`count`**: the number of planes, from a first open (smoke's `shapes`), so a changed zip fails at open
  instead of shifting z.

## What raises instead of being guessed

- **A colour JPEG** (three components) or one that is not 8-bit, at open: `... is a 8-bit JPEG with 3 components
  (1978x1979, height x width) ... Does params.glob name the masks, not the pictures?`. A grey mask saved as RGB
  is not read; that is another snippet.
- **A picture bound as masks.** A file in which more than 5% of the pixels are greys from 64 to 191 raises at
  `read`, with the share and the stored range. The example's 60 masks have none at all (0.05% to 0.67% of their pixels are greys from 10 to 245, all of
  them below 64 or from 192). Thresholding a
  picture would give a label that means nothing.
- A member that is not a JPEG (the error shows its first bytes; a bare `*.jpg` also matches macOS sidecars), a
  mask larger than the canvas, a `count` that is not met, a url with two `::`, the same zip named twice.

## Known limits

- **The pad is label 0.** Where a mask is smaller than the canvas, the rows and columns around it are 0, which
  in a binary label is "not the class". They are not annotated pixels; the raw is 0 (black) there too. In the
  example that is the last row of 33 of the 60 planes (a mask of 1978 rows starts at row (1979 - 1978) // 2 = 0).
- The threshold is 128 and bright is 1. Masks drawn dark on white, or with a class per grey level, are not read;
  the mid-grey check refuses the second kind when the classes lie between 64 and 191 and cannot tell the first.
- Pixels within a pixel or two of an edge may differ from the mask as it was drawn before JPEG; the snippet
  cannot know.
- **Open costs the start of every file it checks.** `io` reads in 1 MiB blocks, and members closer together than
  that are read in one request (of up to 64 MiB) rather than one each. The masks' part of a zip is small (2.1 MB
  in the example). With `images` the start of every picture is read as well, which for pictures of about 1 MB
  stored one after another is the whole zip: 62.3 MB at every open of the example, against 2.5 MB without. The
  blocks are cached within a job, so the raw array's reads of the same pictures cost nothing more.
- `images` compares names and sizes within one zip. Pictures in another zip, or paired by anything but a common
  part of the name, are not checked. It does not look at pixels: a mask of the right name and size that was drawn
  on another picture passes.
- One-component 8-bit JPEGs only.
- Baseline JPEGs, deflated members of a plain zip URL, are the example's (its pictures, of which only the
  frame headers are read here, are stored but for one). Stored masks, nested zips, a server without Range, a
  frame header behind a long segment and most error paths were exercised on synthetic data only;
  progressive JPEGs were not exercised (their frame header has the same layout, and `imagecodecs.jpeg_decode`
  reads them).

## Example

`examples/zenodo-4024676-tsr-crc-tissue-patches.yaml`: TSR-CRC (Zenodo 4024676), `TSR-CRC-TSR-evaluation-set.zip`
(63,327,097 bytes), 60 H&E blocks of colorectal cancer in `image/` (colour JPEGs) and a pathologist's mask of
each in `mask/` under the same number (baseline grey JPEGs, deflated). The raw is `jpeg-zip-canvas-glob` with
canvas `[1979, 1979]`, `zcyx` (60, 3, 1979, 1979); the labels are this snippet with the same canvas, `images` and
`count: 60`, `zyx` (60, 1979, 1979), 0/1.

Measured on all 60 pairs, from `zenodo.org`:

- 33 masks are 1978x1979 and 27 are 1979x1979 (height x width); every mask has the size of its picture.
- Each mask stores 68 to 83 distinct greys; none lies from 64 to 191, so the threshold splits two separate
  groups.
- Every plane read through the snippet, whole and as a region, equals a separate decoding of the downloaded zip
  thresholded at 128 and placed by the rule above; each holds 0 and 1 only. Plane 0, `mask-100001.jpg`
  (1978x1979, its last canvas row pad), was read after plane 1, `mask-100002.jpg`, an ordinary 1979x1979 one.
  The share of 1 is 9% to 92% of a mask (median 55%).
- On planes 0, 15 and 45 (all 1978x1979) the raw read through `jpeg-zip-canvas-glob` is 0 on the row that is
  pad in the label.
- **1 is tumour, 0 is stroma.** Looked at on planes 0 and 45, the picture beside its mask: the white lies on the
  nests of crowded dark purple tumour epithelium, the black on the pink fibrous and lymphocyte-rich tissue
  between them. In all 60 pairs the picture is darker and bluer (lower R - B) where the mask is white than where
  it is black. The deposit does not say which class is white.
- `harness smoke` passes (0 warnings). `harness describe --binding --planes 5` gives 1 id on each plane (z 6,
  18, 30, 42, 54; 1 to 3 components; 29% to 98% of the central 1024x1024), where the unthresholded reader gave 69
  and 71 ids. `harness crop --n 4` made 4 of 4 crops with none rejected, and the preview draws the label's outline
  along the edge of the epithelium.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
