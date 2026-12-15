# png-zip-colour-contour-fill-i451

Reads objects that were stored as drawn contours: 8-bit RGB PNGs, black, on which every object is outlined by
a line about one pixel wide in a colour of its own. Each file becomes one z plane of integer instance ids of the
**filled** objects (`zyx`, `uint16`), never its R, G, B samples and never the lines alone.

Why it exists: in `figshare-13102958-bcell-fluorescence-contours` the cells and nuclei of each field are stored
as `cell_gt<nnn>.png` and `nucleus_gt<nnn>.png`, one coloured contour per object. The cells lie over each other,
so the contours cross, and a contour drawn later hides the pixels of an earlier one where they meet: 1755 of the
4543 contours do not enclose anything as they are stored. `png-zip-colour-instance-ids-krokicki-287` gives each
colour an id but labels only the lines (0.2 to 2% of a plane, tens of pieces per id);
`png-zip-outline-fill-krokicki-398` fills outlines stored as grey or palette values into classes, not instances.

## What a file becomes

The ids of a plane are made from its file alone, with no colour table.

- Black `[0, 0, 0]` is 0, the background. Every other colour is one object: its contour.
- A **piece** is a set of pixels of one colour that hang together, where two pixels touch by an edge or by a
  corner. A contour that another crosses arrives in pieces.
- A colour that **encloses an area as it stands** is taken as it is.
- Otherwise each piece has two ends (its two pixels furthest apart, walking within the piece), and ends are
  joined in pairs, the shortest joint first:
  1. **through pixels of other colours**, by the shortest path that steps by edges and corners and is at most
     `max_gap` pixels long. Those are the pixels under which the missing stretch can lie: one pixel where a
     contour crosses, a longer run where two objects share a boundary and the later contour was drawn over the
     earlier. The two ends of one piece are joined this way only when the joint is under half the piece's length;
  2. then the ends still open that lie at the image border (the end, or the pixel next to it, touches the
     outermost row or column), **along the outermost rows and columns**. A contour that the border cuts is
     closed along the border, round a corner of the image where it lies in one. Of a contour that the border
     cuts twice, each part is joined to the other, not to itself.
- **No joint crosses black pixels inside the image.** A gap that no other contour and no image border explains
  is not bridged.
- The object is the contour, its joints and everything they enclose: the pixels that cannot be reached from
  outside by steps up, down, left and right.
- A colour is **closed** when it encloses an area and at least three quarters of its pixels lie on the edge of
  that area. The rest may be tails and thick spots of the drawing; they stay part of the object. A colour that
  is not closed raises at `read` (see `skip_unclosed_px`).
- **Where objects overlap** a pixel still holds one id: that of the smallest object covering it, by filled area
  (of two equal ones, the higher id). A small object inside or across a larger one stays whole and the larger
  loses that part, which can leave it in several components. An object that smaller ones cover completely has
  no pixel in the plane.
- Ids run from 1 with no gaps over the colours that are kept, in the order in which a row by row reading of
  the file first meets each colour. They are unique within a plane and say nothing across planes.

The colours are compared exactly. Nothing is smoothed, thresholded or grown: outside the joints, the edge of
an object is the line that was drawn.

- **URLs.** Each url is a zip member glob `<zip url>::<pattern>`, a zip member `<zip url>::<member>`, a glob
  over an HTTP directory index `<dir url>/::<pattern>` or a plain PNG url (`fnmatch` syntax; `*` also crosses
  `/`). A glob is expanded with `io.expand` and sorted by name as strings; several urls are concatenated in
  binding order, and a file named twice raises. A zip glob that matches nothing raises with the zip's folders
  and their file counts.
- **Pairing.** Plane k is the k-th file. A raw over `cell[0-9]*.png` and this snippet over `cell_gt[0-9]*.png`
  pair plane for plane when both lists sort alike, as zero-padded numbers do; the snippet cannot check it
  across arrays, so the binding's `reasons` say why the planes pair.
- **Axes.** Always `zyx`, also for one file. **Dtype.** `uint16`. **Voxel size.** `None`: a PNG's `pHYs` chunk
  is a print resolution, not the microscope's pixel size.
- **Access.** `plane`: an object's pixels depend on its whole contour, so any region of a plane costs fetching
  and decoding its file and filling its objects (about 0.15 s for 1040x1388 with 180 objects). A stored member
  or a plain url is read by range through `io.open`; a deflated member raises `NeedsFetch` and is staged with
  `io.fetch`. The last file read is kept as ids, so the patches of one plane cost one file.

`open_array` expands the urls and reads the first file's PNG header, nothing else. Every file must be an 8-bit
RGB PNG of the first file's height and width; one that is not raises at `read` of its plane, saying what it is.

## Params and how they are chosen

Bind without params first. Both are chosen from this snippet's own error, which a file that needs them raises
at `read`; nothing has to be known about the files beforehand.

```
...nucleus_gt008.png: 1 of the 124 colours do not close to a contour, the largest of 4 px, the smallest first:
[0, 255, 68]: 4 px in 1 piece, open ends (y, x) (473, 73), (473, 70). params.skip_unclosed_px (now 0) leaves
out, as background, the colours of at most that many pixels that do not close ...; params.max_gap (now 32) is
the longest stretch of a contour that may lie hidden under other colours. ...
```

- **`skip_unclosed_px`** (int, default 0). The error lists the colours that do not close, the smallest first,
  with their pixel counts, pieces and open ends. Where they are strokes of a few pixels that outline nothing,
  set the param to the largest of them: those colours become background and get no id. It is a size, so it
  cannot drop an object's contour by mistake unless set near a contour's length (the contours here have 53 to
  446 pixels, the strokes 4 and 8). Do not raise it to get past a colour of contour size: that one is an object
  whose contour this snippet could not close, and leaving it out removes an object.
- **`max_gap`** (int, default 32, at most 512). The longest stretch of one contour that may lie under other
  colours. Raise it when the error shows a colour of contour size whose open ends lie further apart than
  `max_gap` along another object's contour (two objects sharing a long boundary). Joints run over pixels of
  other colours only, so a larger value never bridges black; it does allow longer detours through a tangle of
  contours, which the three-quarters rule then has to catch.

`smoke` reads plane 0 only. Read every plane before a binding is settled: `harness describe --binding ...
--planes N` with N the number of files reads all of them through the snippet and reports this snippet's error
for each plane that raises.

## Known limits

- A gap over black pixels is never bridged, however small: a contour drawn dotted, or one with a pixel missing
  where nothing crosses it, raises. That is another kind of file (see `png-zip-outline-fill-krokicki-398` for
  dotted outlines stored as values).
- One colour is one object. A file that reuses a colour for a second object has a colour of two closed loops;
  it reads as one object of two parts when each loop is closed as drawn, and usually raises otherwise.
- Where a stretch is hidden, the joint follows the shortest path over the pixels of other colours, which is
  the hidden stretch itself for a crossing and for a shared boundary, and can cut a corner by a pixel or two
  where several contours meet.
- Overlap is settled by size, not by which cell lies on top in the specimen; the file does not say that. A
  large object under several small ones can be left in several components (in the example at most 5; 97.7% of
  the cell ids and 99.8% of the nucleus ids are one component).
- A tail of the drawing (a stroke that overshoots the contour) stays part of the object, a line one pixel wide.
- A contour cut by the border is closed along the border. An end more than two pixels from the border is not.
- Only black is background, and the lines must be flat colours. Anti-aliased lines give a rim of many colours,
  each a colour that does not close, and the read raises.
- Only the first file is looked at when the array is opened. A later file of another size or kind, or with a
  colour that does not close, shows at `read` of its plane.
- 8-bit RGB only. RGB with alpha, 16 bit, grey and palette PNGs raise, and so does an RGB file with a `tRNS`
  chunk, for which the decoder makes an alpha sample.
- Each file is fetched and decoded whole (`imagecodecs`), and the ends and joints are found in Python, a
  contour at a time: this is for fields of view with hundreds of objects, not for whole slides.

## Example

`examples/figshare-13102958-bcell-fluorescence-contours.yaml`: 21 widefield fields of murine B cells
(1040x1388), each as an F-actin image `cell<nnn>.png` and a DAPI image `nucleus<nnn>.png` (grey stored as RGB,
read by `png-zip-grey-glob-krokicki-92`) with the contours `cell_gt<nnn>.png` and `nucleus_gt<nnn>.png`, all
members of one zip. Two raws and two labels, all `(21, 1040, 1388)`; the nucleus labels set
`skip_unclosed_px: 8`.

While the snippet was written the zip was staged whole and all 42 contour files were read:

- they hold 4543 colours, 37 to 189 a file. 2784 enclose an area as drawn; 1755 are closed by 1 to 13 joints
  (957 of them by 2, the two crossings of one other contour), every one through other colours or along the
  border; 4 do not close: single horizontal strokes of 4, 8, 4 and 4 pixels in `nucleus_gt008`, `013`, `015`
  and `016`, which `skip_unclosed_px: 8` leaves out;
- the longest hidden stretch is between 17 and 24 pixels: five files raise at `max_gap: 16`, none at 24, so the
  default of 32 stays;
- all 2227 cell colours and 2312 of the 2316 nucleus colours have pixels in their plane (no object is covered
  completely);
- cell planes are 10 to 43% labelled and nucleus planes 3 to 20% (the lines alone were 0.2 to 2%);
- the mean of the paired raw image under the labelled pixels is 4.9 to 23.7 times its mean elsewhere for the 21
  cell planes and 8.4 to 17.9 times for the 21 nucleus planes, which is what labels that lie on their image
  give;
- overlays of the ids with the stored lines were looked at in the densest clusters: every line runs along the
  edge of its object or, under a smaller object, across it.

Synthetic drawings checked the rules one at a time: a closed circle reads as its disc; two and three crossing
circles as their discs with the smaller on top; two boxes sharing 20 pixels of a side both read whole, and
raise at `max_gap: 10`; a circle cut by one image border, by a corner and by two borders is closed along them;
a circle with a gap over black raises with its colour and open ends, also with `skip_unclosed_px: 8`; a stroke
of 4 pixels raises without `skip_unclosed_px: 4` and is background with it; a tail does not open a contour.

`harness smoke` on the binding is `ok` (0.55 MB fetched; it warns that the label dtype `uint16` is not the
record's `uint8`, which describes the stored RGB samples). `harness describe --binding --planes 21` reads all
planes of both label arrays without an error: median 1 component per id on every plane, at most 5.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
