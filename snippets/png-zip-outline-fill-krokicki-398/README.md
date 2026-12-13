# png-zip-outline-fill-krokicki-398

Reads **outline drawings** as region labels. A drawing is an 8-bit PNG (palette or grey) whose pixels are a
canvas of one value with closed curves drawn on it as lines about one pixel wide, many of them dotted or
broken: an **outer** curve around each object and, inside it, an **inner** curve. One file is one z plane,
chosen by glob from a zip's members or an HTTP directory (`<zip>::<glob>`, `<dir>/::<glob>`), or listed one by
one. A plane is returned as `uint8` class ids on the file's own grid:

| id | pixels |
|----|--------|
| 0 | outside every curve |
| 1 | enclosed by an inner curve, the curve included |
| 2 | enclosed by an outer curve and by no inner one, the curve included |

It also reads the JPEGs the drawings were made on (grey as `zyx`, colour as `zcyx`, told from a PNG by the
first bytes), so that one `exclude` list leaves the same files out of the raw array and of the labels.

Written for `zenodo-5813229-alvarezsaur-bone-osteons`: 584 drawings of osteons in bone thin sections, where
the outer curve bounds the circular lamellar bone (class 2) and the inner curve the vascular canal (class 1).

## How a curve is closed

The curve pixels are grown by r pixels (a square), r = 0, 1, 2, ... What the grown curves cut off from the
rest of the plane is the core of a region, and the core grown back by r + 1 is the region: it ends on the
curve and spans the gaps of a dotted line, which are at most 2r wide.

- **Smallest gap first.** A curve that r encloses takes no part at a larger r. So a solid curve is filled as
  a flood fill would, a dotted one at the gap of its dots, and only a curve that is still open is grown
  further, up to `max_gap` / 2.
- **Neighbours are not merged.** A region is grown back from its core, not closed over, so the background
  between two curves that touch, share a stretch or lie a few pixels apart stays background. A core whose
  rim lies more along regions found earlier than along a curve still open (the pocket between neighbours,
  which seals at a large r as a curve does) is not a region.
- **Inner in outer.** The inner curves are filled first. The outer curves are filled with the inner regions
  as part of their bound, because an inner curve is sometimes drawn over the outer one where both run along
  the image border. Two inner curves in one outer curve are two regions of class 1 in one of class 2.
- **The image border closes nothing.** In the files this was written for, a curve that the border cuts is
  drawn along the border, a pixel or a few inside it, so it is closed like any other. A curve that ends
  open on the border is an open curve.
- **Thin bone.** Where an inner curve runs within 6 pixels of its outer curve, the strip between them is
  class 2 although no core fits there; and enclosed background in pieces under 100 pixels (the nooks of a
  jagged line between a canal and its bone) takes the class beside it.

A canvas without curves is a plane of 0: nothing is drawn, nothing is enclosed.

## What raises instead of being guessed

- **A stored value the binding does not name.** The error lists the values the file stores with their pixel
  counts.
- **An open curve.** Curve pixels that enclose nothing at `max_gap`, and lie more than `max_gap` / 2 + 2
  pixels from every region, are counted; more than `max_open` of them in one file raise, with their number
  and bounding box. (Open pixels beside a region are the end of a stroke overlapping its start, and dots
  off the line.)
- **Nesting that is not inner in outer.** An inner region that lies in no outer curve, or outer curve
  pixels inside an inner region, raise with the place. Values named the wrong way round fail here.
- A PNG that is not 8-bit palette or grey, files of different sizes, stems that do not pair.

## Params and how each is chosen

No param needs `harness describe`: the snippet's own errors list what the file offers.

- `outer_values`, `inner_values`, `canvas` (required for drawings). Run `harness smoke` with any values, e.g.
  `outer_values: [0]`, `inner_values: [1]`, `canvas: 255`: the read fails with
  `the file stores the values {0: 816, 2: 754, 255: 1245214}`. The canvas is the value nearly every pixel
  has. Of the others, the inner curves are the ones enclosed by the other curves; if they are named the
  wrong way round the read raises `the nesting is not inner in outer`. Files of one deposit can store
  different values (here some hold 0 and 2, others 1 and 3), and a value met later raises the same error
  with that file's values: name every value in one of the lists.
- `max_gap` (default 16): the read that fails with `... curve pixels enclose nothing when gaps of up to
  params.max_gap = 16 pixels are bridged` has a curve with a wider break. A larger value closes it, and
  changes only curves still open at the smaller one, but see Limits: above about 16 it can fill the
  background between neighbours. Leaving the file out (`exclude`) is the other choice.
- `max_open` (default 100): the open pixels a file may have away from every region. Border-cut objects
  leave strips a pixel or two wide that enclose nothing; here they come to 74 pixels in one file at most,
  where an open curve has 150 or more.
- `pair_urls`, `pair_suffix`: the raw array's urls exactly as its binding lists them, and what a drawing's
  stem ends with after the raw file's stem (`_label` for `<stem>_label.png` beside `<stem>.jpg`). Plane k is
  then the drawing of raw file k; open fails unless stems pair one to one.
- `exclude`: stems (less `pair_suffix`) to leave out, for drawings whose read raises and that a person has
  decided to leave out. Give the same list to the raw array (this snippet reads the JPEGs too) and to the
  labels. A stem that no file has raises.

## What was measured on zenodo-5813229 (all 584 drawings)

- Stored values: 0, 1, 2, 3 and 255. Per file: {0, 2}: 275 files, {1, 3}: 56, {0, 1, 2, 3}: 53, {0, 1, 3}: 1,
  {1}: 1, 255 only: 198. 255 is the canvas (98.4 to 100 % of every file).
- 0 and 1 are outer curves, 2 and 3 inner curves: curves of 2 lie inside curves of 0, curves of 3 inside
  curves of 1. 0/2 and 1/3 are two kinds of object (the 1/3 objects are the larger ones). The deposit and
  the paper name no class per value, so this snippet gives both kinds the same two classes.
- Lines are dotted with gaps of 1 to about 9 pixels; curves close at r = 1 to 4 in nearly every file.
- At `max_gap` 16, four files raise for one curve each that is open by 20 to 40 pixels
  (`MD-Experiment-0001_p15_0_1`, `MD-Experiment-0002_p10_0_1` outer; `5xnormal pin_p13_1_1`,
  `MD-Experiment-0001_p03_1_0` inner). At `max_gap` 40 they close, but 12 other files gain false square
  regions of 900 to 4500 pixels in the passages between neighbouring objects (seen in
  `MD-Experiment-0002_p08_0_1`), so the example binding keeps 16 and leaves the four files out.
- Two files raise at any `max_gap`, for nesting: `banykus_p04_0_0` has an object whose outer curve is drawn
  with value 3 around an inner curve of 2; `banykus_p11_0_1` has an inner curve of 2 with no outer curve.

## Limits

- A region is as exact as its line: a dotted curve is followed across its gaps in straight pieces, and a
  part of a region narrower than the gap bridged for it (2r + 2 pixels: a thin neck, a sharp tip) is cut
  short, except bone beside a canal. A curve that needed a wide gap (`max_gap` above about 16) has its
  region rounded at that scale.
- `max_gap` above the default is not safe where objects are packed: the open pixels left beside regions
  (stroke ends, dots) are grown too, and at a large r they make the passage between neighbouring regions
  look enclosed by a curve. Measured here at 40: false regions in 12 of 584 files.
- An object that shares more than half of its outline with objects closed before it is taken for the
  pocket between them and stays background; its curve pixels then count as open.
- Open pixels up to `max_open` per file are dropped without an error: a stray dot, a strip along the
  border, but also a very small open curve.
- A drawing is filled whole on every read (about 0.3 to 1.5 s for 968 x 1288): `access` is `plane`.
- 8-bit PNGs only; 1-, 2- and 4-bit palette files and 16-bit files raise.
- `voxel_size_nm` is `None`: neither file type states a pixel size.
