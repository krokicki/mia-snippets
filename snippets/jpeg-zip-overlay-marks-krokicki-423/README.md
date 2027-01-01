# jpeg-zip-overlay-marks-krokicki-423

Reads **marks drawn in colour on a copy of a picture** as a label array. The files are JPEG *overlays* in a
zip: each is a colour picture again, with some pixels painted in a few pure colours, and the picture it was
drawn on lies beside it in the same folder. One overlay is one z plane; a plane is `uint8` ids on the
picture's grid, 0 where nothing is drawn and the id of the mark's colour elsewhere.

Written for `zenodo-20149726-herlev-pap-smear-nuclei`: 200 folders of a Pap smear image set, each with
`Original.jpg` and `GroundTruth.jpg`, the latter being the original with a solid disc about 25 pixels across
painted on each annotated nucleus, in blue or in red.

`jpeg-zip-glob` opens such an overlay but returns the painted picture itself (three `c` planes).
`png-tint-overlay-mask-glob` needs a grey picture and a lossless file: here the picture is coloured (every
pixel's samples differ) and both files are lossy, so a painted pixel does not hold the mark's colour exactly.

## The rule

Both files are decoded, and for each pixel and each mark colour the snippet computes how far the pixel's
colour has moved from the picture's colour towards the mark's colour:

    a = (overlay - picture) . (mark - picture) / |mark - picture|^2

`a` is 0 where the overlay still shows the picture and 1 where it shows the pure mark colour; JPEG noise
between the two files moves it by a few hundredths. A pixel is a mark of the colour with the largest `a` when

- that `a` is at least `alpha`, and
- the pixel differs from the picture by at least `min_diff` in its most different sample (so a pixel whose
  picture colour is already close to the mark colour, where `a` means little, is not a mark).

Nothing else is done to the mask: no smoothing, no filling, no removal of small pieces. It is what was
drawn, be that a marker, a filled shape or an outline.

**The check.** Pixels that differ from the picture by `min_diff` or more and are neither a mark nor within 3
pixels of one (the blurred rim of a mark) are counted. More than `max_unmarked` of them in a plane raise at
`read`, with their number, bounding box and colours. That is how a mark colour the binding does not name is
found, and an overlay that is not the named picture with marks on it.

## URLs, order, axes

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another (an outer member glob is expanded with `io.expand`). `glob` picks the overlays inside it;
  it is a param and not a second `::` part because the harness resolves one `::` level of a binding URL.
  Several URLs are concatenated in binding order.
- **Order: by the picture.** The planes of one zip are ordered by the member name of the picture each
  overlay was drawn on (`<overlay's folder>/<image>`), which is how `jpeg-zip-glob` orders a glob over those
  pictures. So a raw bound as `<top>/*/Original.jpg` and a label bound here as `<top>/*/GroundTruth.jpg` with
  `image: Original.jpg` pair plane for plane. A picture without an overlay makes the label array shorter
  than its raw, which smoke reports.
- **Axes** `zyx`, or `yx` with one overlay. **dtype** `uint8`. **Voxel size** `None`: a JPEG's JFIF density is
  a print size.
- **Access** `plane`: a plane costs both JPEGs of its folder, decoded whole, whatever the region; the last
  plane is kept. A zip that `io.open` reads by range (a plain URL, a stored member) is read that way: its
  directory at open, two members per plane at `read`. A deflated inner zip, or a server without Range, is
  staged whole with `io.fetch`. `open_array` reads the zips' directories and the first overlay's JPEG header
  (size, sample count); it decodes nothing.
- **Files.** 8-bit three-sample JPEGs (YCbCr or RGB as libjpeg returns them), overlay and picture of one
  size, every pair of one array the same size. Grey, CMYK and 12-bit files raise.

## Params and how each is chosen

No param needs `harness describe`; the snippet's own errors list what the file offers.

- `glob` (required): `fnmatch` pattern over member names (`*` also crosses `/`) that matches the overlays. A
  pattern that matches nothing raises with the zip's file names and their counts
  (`'GroundTruth.jpg' (200), 'Original.jpg' (200), ...`) and its first members; `harness list <zip url>`
  shows the same.
- `image` (required): the file name of the picture, looked for in each overlay's folder. A wrong name raises
  with the names that folder holds. A file that is in the folder but is not the picture the overlay was drawn
  on (another rendering) differs everywhere and raises at `read` through the check above.
- `colors` (required): the mark colours as `[r, g, b]`. Take them from the record or from looking at one
  overlay; if a colour is missing, the read of a plane that has it raises, e.g. `528 pixels differ ... Their
  colours in the overlay, each sample rounded to 0, 128 or 255, with pixel counts: [255, 0, 0]: 375,
  [128, 0, 0]: 145` - add `[255, 0, 0]`. Smoke reads plane 0 only, so a colour that first appears in a later
  plane shows at crop time or with `harness describe --binding`.
- `ids` (optional): the value each colour gets, in the order of `colors`. Default `1, 2, ...`, class ids by
  colour (`segmentation_type: semantic`). `[1, 1]` gives one binary mask of both colours.
- `alpha` (optional, default 0.5): 0.5 is the edge of an opaque mark that JPEG has blurred. Marks that are
  not fully opaque, or dithered, reach less than 1 inside, and their edge is at about half of what they
  reach. To choose it, read one plane at 0.3, 0.4 and 0.5: the mark's area changes by a pixel of rim per
  step; a value too high for the file leaves holes inside marks or breaks one in pieces.
- `min_diff` (optional, default 40): above the noise between the two JPEGs, below the change a mark makes.
- `max_unmarked` (optional, default 100): well under the size of one mark, above stray specks.

## Known limits

- **It reads what was drawn.** In the example the marks are discs of one size put on nuclei: they say where
  a nucleus is and which colour it was given, not what its outline is. The snippet has no `fill` param
  because there is nothing to fill; an overlay with outlines would be read as outlines.
- The edge of a mark is known to about a pixel: it depends on `alpha`, and JPEG stores colour more coarsely
  than brightness. Marks of two colours that touch share a blurred rim that goes to the nearer colour.
- A mark the same colour as the picture under it cannot be seen. A mark colour that is not pure (the picture
  shining through evenly) reaches a lower `a` everywhere and wants a lower `alpha`.
- Up to `max_unmarked` unexplained pixels per plane pass without error, so a mark of an unnamed colour
  smaller than that is missed. Stray pixels that reach `alpha` (4 single pixels in the example) are kept.
- The picture is needed: an overlay whose picture is not in the zip cannot be read, since colour alone
  does not separate a blurred mark from a stained picture.
- Two JPEGs are decoded per plane and the whole plane is computed for any region. No pyramid levels.
- On real data only a plain zip URL with deflated members was read (by range). Stored members, a nested zip
  (staged and by range), several URLs and the refusals were exercised on a local range server.

## Example

`examples/zenodo-20149726-herlev-pap-smear-nuclei.yaml`: one 66 MB zip at Zenodo, 200 folders
`HERLEV BRYEL 2/<class>/<class><n>/` (classes inter, let, mod, para, super, svar), each with `Original.jpg`
and `GroundTruth.jpg`, 568 x 768 RGB. Raw is `jpeg-zip-glob` over `*/Original.jpg`, `zcyx`
(200, 3, 568, 768); the label is this snippet, `zyx` (200, 568, 768), bound binary with `ids: [1, 1]`.

What the record says and what the files hold differ in two ways, found by reading all 200 pairs:

- The marks are **solid discs**, not nucleus outlines: one disc about 25 pixels across (25 x 25 bounding
  box) on each annotated nucleus, the same size whatever the nucleus's size. Nuclei the authors did not
  annotate (leukocytes, debris) carry none.
- There are **two colours**. 257 discs are blue and 257 red; 112 overlays have blue discs only, 50 red only,
  38 both. The record's sample folder (inter10) has blue only. Per class folder, blue / red: inter 75 / 0,
  para 40 / 0, super 61 / 1, let 58 / 99, mod 15 / 87, svar 8 / 70. The deposit states no legend. Red is
  found almost only in the dysplasia folders (let, mod, svar) and the deposit's paper is on identifying
  abnormal nuclei, so red probably marks abnormal nuclei and blue normal ones; that is an inference. The
  example binds both colours as one binary mask, which needs no legend; the default `ids` gives 1 = blue,
  2 = red instead.

Measured through the snippet on the real zip (`alpha: 0.4`, `min_diff: 40`, all 200 planes, 66 MB):

- Every plane has marks, 0.10 % to 1.37 % of its pixels (mean 0.26 %). The 514 discs are 514 separate
  pieces of 314 to 493 pixels (median 449, the area of a disc of radius 12; 5th to 95th percentile 426 to
  465). Besides them there are 4 single stray pixels, and 59 pixels inside discs are 0 (dither holes).
- `alpha`: inside a disc `a` reaches about 0.86 where the disc is solid and about 0.7 where it is speckled
  (the discs of some files are dithered, e.g. let3, mod51, svar64), so the edge is near 0.4. The median disc
  is 488, 449 and 423 pixels at 0.3, 0.4 and 0.5. At 0.5 the speckled discs get about 300 hole pixels and
  one disc of let3 shrinks to 209 pixels; at 0.3 a few more specks beside discs are taken.
- `min_diff`: more than 4 pixels from a disc the two JPEGs differ by 5 to 14 at the 99.9th percentile of a
  plane, and by 57 at most, except dither specks near one disc of let49 (88). No pixel that reaches `alpha`
  is dropped by `min_diff`: the least difference of such a pixel is 50.
- The check: with both colours named, 9 planes have unexplained pixels, 16 at most (let49). With blue only,
  88 planes raise, each with 476 or more.
- Pairing: member k of the raw glob is the picture of plane k for all 200 planes (the two snippets' file
  lists compared), and test crops show each disc on a nucleus of its raw crop.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
