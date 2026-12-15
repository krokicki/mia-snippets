# png-zip-colour-contour-fill-i528

Reads objects that were stored as drawn contours in pictures cut out of a larger one: 8-bit RGB PNGs, black,
on which every object is outlined by a line one pixel wide in a colour of its own, and where a contour that
the image border cuts simply stops there. Each file becomes one z plane of integer instance ids of the
**filled** objects (`zyx`, `uint16`), never its R, G, B samples and never the lines alone.

Why it exists: in `figshare-13102964-simulated-b-cell-nuclei` the ground truth of each simulated field is
`nucleus_gt<nnn>.png`, one coloured contour per nucleus. The nuclei overlap by design (folders `0.00` to
`0.62`), so the contours cross and a contour drawn later hides the pixels of an earlier one, and many nuclei
lie across the image border, often several on top of each other. `png-zip-colour-instance-ids-krokicki-287`
labels only the lines. `png-zip-colour-contour-fill-i451` fills such contours but raises on 74 of the 300
files (141 colours), all at the border, because these files differ from the ones it was written for in three
ways:

- a nucleus that reaches one or two pixels into the image is a line on the outermost row or column that
  encloses nothing (the raw image is bright under it: it is an object, not a stray stroke);
- a contour's last pixels before the border can lie under another nucleus's contour, so closing it takes a
  joint through that colour and then outside the image;
- a contour can run along the border for a pixel or two before it leaves.

## What a file becomes

The ids of a plane are made from its file alone, with no colour table.

- Black `[0, 0, 0]` is 0, the background. Every other colour is one object: its contour.
- A **piece** is a set of pixels of one colour that hang together, where two pixels touch by an edge or by a
  corner. A contour that another crosses, or that the border cuts, arrives in pieces.
- A colour that **encloses an area as it stands** (with at least three quarters of its pixels on the edge of
  that area) is taken as it is.
- Otherwise each piece has two ends (its two pixels furthest apart, walking within the piece), and ends are
  joined in pairs. A joint leaves from an end or from a pixel of its piece next to it, steps by edges and
  corners, and the joint that hides the fewest pixels is made first (of equal ones the shortest):
  1. **ends of different pieces, through pixels of other colours only**, by a path of at most `max_gap` pixels.
     Those are the pixels under which a missing stretch can lie: one pixel where a contour crosses, a longer
     run where two objects share a boundary and the later contour was drawn over the earlier. This strings the
     pieces into chains;
  2. **the ends still open, through pixels of other colours and round the outside of the image**: a ring one
     pixel wide about the picture, whose pixels cost nothing (at most `max_gap` pixels of a joint lie under
     other colours). A contour that the border cuts is closed outside the image, round a corner of the image
     where it lies in one, and also where its last pixels before the border are hidden. Two ends of one chain
     are joined only as the last joint, so the pieces of a colour become **one** closed contour; of a contour
     that the border cuts twice, each part is joined to the other, not to itself. A single piece closes on
     itself through other colours only when the hidden stretch is under half its length.
- **No joint crosses black pixels inside the image.** A gap that no other contour and no image border explains
  is not bridged.
- The object is the contour, the pixels of its joints that lie inside the image, and everything they enclose:
  the pixels that cannot be reached from outside by steps up, down, left and right. An object too thin to
  enclose anything (a nucleus one or two pixels into the image) is its line.
- A colour is **closed** when all its ends are joined and at least three quarters of its pixels lie on the
  edge of the object. A colour that is not closed raises at `read` (see `skip_unclosed_px`).
- **Where objects overlap** a pixel still holds one id: that of the smallest object covering it, by filled area
  (of two equal ones, the higher id). A small object inside or across a larger one stays whole and the larger
  loses that part, which can leave it in several components. An object that smaller ones cover completely has
  no pixel in the plane. The file does not say which nucleus lies on top, and the simulated image adds their
  light.
- Ids run from 1 with no gaps over the colours that are kept, in the order in which a row by row reading of
  the file first meets each colour. They are unique within a plane and say nothing across planes.

The colours are compared exactly. Nothing is smoothed, thresholded or grown: outside the joints, the edge of
an object is the line that was drawn.

- **URLs.** Each url is a zip member glob `<zip url>::<pattern>`, a zip member `<zip url>::<member>`, a glob
  over an HTTP directory index `<dir url>/::<pattern>` or a plain PNG url (`fnmatch` syntax; `*` also crosses
  `/`). A glob is expanded with `io.expand` and sorted by name as strings; several urls are concatenated in
  binding order, and a file named twice raises. A zip glob that matches nothing raises with the zip's folders
  and their file counts.
- **Pairing.** Plane k is the k-th file. A raw over `*/nucleus[0-9][0-9][0-9].png` and this snippet over
  `*/nucleus_gt[0-9][0-9][0-9].png` pair plane for plane when both lists sort alike, as folders and zero-padded
  numbers do; the snippet cannot check it across arrays, so the binding's `reasons` say why the planes pair.
- **Axes.** Always `zyx`, also for one file. **Dtype.** `uint16`. **Voxel size.** `None`: a PNG's `pHYs` chunk
  is a print resolution, not the microscope's pixel size.
- **Access.** `plane`: an object's pixels depend on its whole contour, so any region of a plane costs fetching
  and decoding its file and filling its objects (about 0.1 s for 1040x1392 with 30 objects). A stored member
  or a plain url is read by range through `io.open`; a deflated member raises `NeedsFetch` and is staged with
  `io.fetch`. The last file read is kept as ids, so the patches of one plane cost one file.

`open_array` expands the urls and reads the first file's PNG header, nothing else. Every file must be an 8-bit
RGB PNG of the first file's height and width; one that is not raises at `read` of its plane, saying what it is.

## Params and how they are chosen

Bind without params first. Both are chosen from this snippet's own error, which a file that needs them raises
at `read`; nothing has to be known about the files beforehand.

```
...: 1 of the 2 colours do not close to a contour, the largest of 4 px, the smallest first: [255, 0, 0]: 4 px
in 1 piece, open ends (y, x) (10, 13), (10, 10). params.skip_unclosed_px (now 0) leaves out, as background, the
colours of at most that many pixels that do not close ...; params.max_gap (now 32) is the longest stretch of a
contour that may lie hidden under other colours. ...
```

- **`max_gap`** (int, default 32, at most 512). The most pixels of one joint that may lie under other colours.
  Raise it when the error shows a colour of contour size whose open ends lie further apart than `max_gap`
  along another object's contour (two objects sharing a long boundary). Joints run over pixels of other
  colours and outside the image only, so a larger value never bridges black; it does allow longer detours
  through a tangle of contours.
- **`skip_unclosed_px`** (int, default 0). The error lists the colours that do not close, the smallest first,
  with their pixel counts, pieces and open ends. Where they are strokes of a few pixels inside the image that
  outline nothing, set the param to the largest of them: those colours become background and get no id. Do not
  raise it to get past a colour of contour size: that one is an object whose contour this snippet could not
  close, and leaving it out removes an object. A short line on the outermost row or column needs no param: it
  closes outside the image and is an object.

`smoke` reads plane 0 only. Read every plane before a binding is settled: `harness describe --binding ...
--planes N` with N the number of files reads all of them through the snippet and reports this snippet's error
for each plane that raises.

## Known limits

- A gap over black pixels inside the image is never bridged, however small: a contour drawn dotted, or one
  with a pixel missing where nothing crosses it, raises.
- The files must be cut out of a larger drawing, so that a contour stops at the border. Where contours are
  instead drawn along the border, they close as stored and read the same.
- What lies outside the image is not known. A line on the outermost row or column is read as the object's
  whole visible part; where several nuclei are piled up at the border and one's contour is hidden but for a
  pixel or two, its object is those pixels and what they enclose with their joints, which can be less than the
  nucleus covers.
- One colour is one object. A file that reuses a colour for a second object has a colour of two closed loops;
  it reads as one object of two parts when each loop is closed as drawn, and usually raises otherwise.
- Where a stretch is hidden, the joint follows the path that hides the fewest pixels, which is the hidden
  stretch itself for a crossing and for a shared boundary, and can cut a corner by a pixel where several
  contours meet. A hidden stretch within a few pixels of the border, with other contours leading from both its
  ends to the border, can be closed outside the image instead when that hides fewer pixels and it is the
  contour's last joint.
- Overlap is settled by size, not by which object lies on top; the file does not say that. A large object
  under several small ones can be left in several components.
- Only black is background, and the lines must be flat colours. Anti-aliased lines give a rim of many colours,
  each a colour that does not close, and the read raises.
- Only the first file is looked at when the array is opened. A later file of another size or kind, or with a
  colour that does not close, shows at `read` of its plane.
- 8-bit RGB only. RGB with alpha, 16 bit, grey and palette PNGs raise, and so does an RGB file with a `tRNS`
  chunk, for which the decoder makes an alpha sample.
- Each file is fetched and decoded whole (`imagecodecs`), and the ends and joints are found in Python, a
  contour at a time: this is for fields of view with tens to hundreds of objects, not for whole slides.

## Example

`examples/figshare-13102964-simulated-b-cell-nuclei.yaml`: 300 simulated fields of DAPI-stained B cell nuclei
(1040x1392), 30 for each of 10 degrees of overlap, each as an image `nucleus<nnn>.png` (grey stored as RGB,
read by `png-zip-grey-glob-krokicki-92`) with the contours `nucleus_gt<nnn>.png`, all members of one zip. One
raw and one label array, both `(300, 1040, 1392)`; no params.

While the snippet was written all 300 contour files were fetched (4.4 MB) and read:

- they hold 8660 colours, 18 to 30 a file. 4383 enclose an area as drawn; 4277 are closed by 1 to 12 joints
  (11246 joints, 821 of them outside the image only); none is left open;
- the most pixels of one joint under other colours is 19 (2 joints hide more than 16, none more than 24), so
  the default `max_gap` of 32 stays;
- 8658 of the 8660 colours have pixels in their plane (two are covered completely by smaller objects). Objects
  have 1 to 2826 pixels, median 1695; 33 have at most 10; planes are 1.9 to 4.3%
  labelled (the lines alone were 0.2 to 0.4%);
- on the 226 files that `png-zip-colour-contour-fill-i451` reads, 217 planes are identical to its ids and 9
  differ in one pixel each (a joint through another pixel of equal cost);
- on five raw images that were fetched (`0.00/nucleus018`, `0.00/nucleus020`, `0.12/nucleus004`,
  `0.23/nucleus008`, `0.62/nucleus011`) the mean of the image under the labelled pixels is 152 to 184 and 66
  elsewhere, which is what labels that lie on their image give; under the one-pixel lines on the outermost
  row of `0.00/nucleus020` the image is bright as well (70 to 130 against 55 beside them);
- the border cases were looked at in the files, pixel by pixel: arcs cut by one border and by a corner, lines one and two pixels
  deep, contours hidden under another before the border, and piles of four to six nuclei at the border.

Synthetic drawings (discs outlined on a larger canvas and cut out, later ones drawn over earlier) checked the
rules one at a time, each read compared with the discs themselves: a closed circle; two and three crossing
circles with the smaller on top; a circle cut by one border, by a corner, and by both borders beside a corner
(two arcs); slivers one, two and three pixels deep; piles of four and five discs at a border and at a corner;
two discs crossing at the border. All read with no pixel differing from the discs. A circle with a gap over
black raises with its colour and open ends; a stroke of 4 pixels raises without `skip_unclosed_px: 4` and is
background with it.

`harness smoke` on the binding is `ok` (it reads the first image and the first contour file, 2.35 MB when
they are not cached; it warns
that the label dtype `uint16` is not the record's `uint8`, which describes the stored RGB samples). `harness
describe --binding --planes 300` reads all planes of the label array without an error; on the 100 planes its
report lists (the central 1024x1024 of each) 2222 of the 2223 ids are one component and the other is two.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
