# png-zip-colour-outline-fill-krokicki-503

Reads **outline drawings with one colour per object** as **filled instance ids**. A drawing is an 8-bit RGB PNG:
on black, every object is one closed curve about a pixel wide in a colour of its own. The colours belong to the
objects of one file, not to classes, so the binding has no colour table. Objects may overlap: their curves then
cross, and a pixel that two curves share shows only the colour drawn last. One file is one z plane (`zyx`),
chosen by glob from a zip's members.

Why it exists: `png-zip-glob-colour-instance-ids-krokicki-341` reads such files as they are painted, which gives
thin outline ids and leaves the inside of every object 0. `png-zip-outline-fill-krokicki-398` fills outlines, but
of palette drawings with two fixed classes and no crossing curves. This snippet gives each object its area.

## What a file becomes

- **Ids.** Black is 0. The file's other colours, sorted by (r, g, b), are 1..n, numbered anew in every file
  (the numbering of `png-zip-glob-colour-instance-ids-krokicki-341`). Nothing links an object across planes.
  Every colour that is not black is an object: there is no colour that means "no object" besides black.
- **An object** is the pixels of its colour and every pixel they enclose: a pixel from which no walk by edges
  leaves the curve's neighbourhood without stepping on the curve.
- **Hidden pixels.** Where another curve was drawn over this one, the curve has a hole and encloses nothing.
  The missing pixels can only be pixels of other colours, so the curve is grown into the other curves' pixels
  that touch it (by an edge or a corner), one step at a time, and filled after each step. It stops at the first
  step at which at least 80% of the curve's own pixels lie beside what it encloses, and after 16 steps at the
  latest (a hidden run of up to 32 pixels). The pixels it grew into belong to the object only where they lie
  beside what is enclosed. A curve that no other curve touches is filled as it is.
- **A curve that never encloses** (a sliver, a few pixels left of a curve that is hidden) is taken at the
  fewest steps that reach 90% of the most it ever had beside an enclosed pixel. With nothing enclosed the
  object is its own pixels.
- **The image border closes a curve.** A curve that ends on the border encloses what lies between it and the
  border.
- **A line along the border is no object.** A curve pixel on the image's outermost row or column counts only
  where it lies beside what the curve encloses. An object that is nothing but such a line has no pixel, and its
  id is absent from the plane. See "What was measured" for why.
- **Overlap.** One plane holds one id per pixel. A pixel that several objects enclose gets the id of the
  smallest of them (fewest pixels; of equal ones the higher id), so an object lying in a larger one stays whole
  and the larger keeps the rest. `overlap: background` makes such a pixel 0 instead.

Details:

- **URLs.** Each url is a zip member glob `<zip url>::<pattern>`, a zip member `<zip url>::<member>`, a glob
  over an HTTP directory index `<dir url>/::<pattern>` or a plain PNG url (`fnmatch` syntax; `*` also crosses
  `/`, so one glob covers the same file names in several folders). A glob is expanded with `io.expand` and
  sorted by name; several urls are concatenated in binding order, and a file named twice raises. A zip glob
  that matches nothing raises with the zip's folders and their file counts.
- **Axes** `zyx`, also for one file. **dtype** `uint8`: a file holds at most 255 objects. **Voxel size** `None`:
  a PNG's `pHYs` chunk is a print resolution.
- **Access** `plane`. A region of a plane costs the whole file, because what a curve encloses is not known from
  a part of it. `open_array` expands the urls and reads the first file's PNG header, no pixels. `read` fetches
  and decodes the file of each plane it is asked for and keeps the last one. A stored member or a plain url is
  read by range; a deflated member raises `NeedsFetch` and is staged with `io.fetch`.

## What raises

- A PNG that is not 8-bit RGB (the error says what it is), or one with transparent pixels.
- A file of another height or width than the first.
- A file without a black pixel, or with more than 255 colours besides black. The error lists the most frequent
  colours with their pixel counts. In-between colours along the lines (anti-aliasing, JPEG) end here: every
  colour would be an object.
- A file whose colours are areas, not lines: more than 25% of its coloured pixels have a coloured pixel on all
  four sides. A mask of filled objects or a grey picture saved as RGB ends here.
- `overlap` with a value other than the two below; the error names them.

## Params and how they are chosen

No param is needed, and none needs `harness describe`. Bind without params first.

- **`overlap: smallest | background`**, absent `smallest`. It is a choice about the label, not about the file:
  no error asks for it. `smallest` labels every pixel that lies in an object. `background` labels only pixels
  that lie in exactly one object, so no id is arbitrary, and the shared parts are missing from every object
  that shares them. `harness describe --binding` shows the difference as `fraction_nonzero`.

## What was measured on figshare-13102961 (all 600 ground-truth files)

- All are 8-bit RGB, 1040 x 1392. Black and 23 saturated hues, the same 23 in the cell and the nucleus files
  (`[0, 22, 255]` ... `[255, 199, 0]`), and no other colour: no white, no grey, no in-between shade. A file
  holds 9 to 23 of them; 12,393 curves in all (6,345 cells, 6,048 nuclei), a median of 306 pixels per cell
  curve and 142 per nucleus curve.
- At most 0.53% of a file's pixels are coloured, and at most 0.24% of those have a coloured pixel on all four
  sides (a raw image of the same zip: 99.7%).
- 12,179 curves enclose (6,251 cells, 5,928 nuclei). Away from the border a cell has 72 to 15,978 pixels
  (median 9,551) and a nucleus 403 to 2,972 (median 2,061). The median cell area stays between 8,344 and 8,984
  in all ten folders, so curves close as well with overlap as without.
- 214 curves do not enclose: 211 touch the image border and 3 lie a pixel from it (5 to 38 curve pixels). 158
  of them (52 cells, 106 nuclei; 7,106 curve pixels) are lines on the outermost row or column alone and get no
  pixel. The other 56 are slivers and partly enclosing pieces of at most 1,551 pixels.
- **Border lines.** A cell cut by the border is drawn in one of two ways: its curve ends open on the border, or
  a straight line of its colour runs along the border, often past both ends of the curve. Some objects are
  such a line and nothing else. Of 1,823 nuclei checked against the cell of their colour, 7 lay outside it, and
  all 7 were lines on the outermost row or column: one is 52 pixels long and runs 18 pixels past the end of
  its cell. So the
  line is a curve that left the image, drawn at its edge, and not where the object is. That is why the border
  closes a curve and a line along it counts only beside enclosed pixels.
- **Overlap.** Of the labelled pixels, those that several objects enclose are 0.03% in folder `0.00` (cells
  that touch) and rise to 32.2% in folder `0.56` for cells (12.3% over all folders), and from 0.0% to 11.4%
  for nuclei (1.9% over all). No object that encloses loses all its pixels under `smallest`.
- **The nucleus lies in its cell.** A cell and its nucleus have the same colour in `cell_gt<n>` and
  `nucleus_gt<n>`. In folders `0.00`, `0.29` and `0.56` the filled nucleus has 99.2%, 99.7% and 99.99% of its
  pixels inside the filled cell of its colour (and 0.9%, 11.6%, 65.8% inside the best other cell; measured
  before lines along the border were left out, which were the only exceptions). The two fills are made from
  different files, so this checks both.
- **Synthetic check.** 1,204 random blobs, some cut by the border, drawn as one-pixel perimeters over each
  other and filled back: mean intersection over union with the true blob 0.996. 6 objects above 300 pixels
  fall below 0.97 (0.94 to 0.97, each with an extra pocket).
- Filling costs 0.08 s per file on average and 0.16 s at most, after decoding.

Tested through the harness loader and `io` on the real zip: `simulated cell images/0.00/cell_gt000.png` (23
colours, 23 ids, 219,339 labelled pixels from 7,394 curve pixels) and `simulated cell images/0.56/cell_gt005.png`
(19 colours, 19 ids, 98,366 labelled pixels; `overlap: background` leaves 41,541 of them out), and the same two
nucleus files. A 256 x 256 region equals the same region of the whole plane. The label globs' file lists equal
the raw globs' with `cell_gt` replaced by `cell` and `nucleus_gt` by `nucleus`, plane for plane.

`harness smoke`: ok, two raws and two labels of `[300, 1040, 1392]`, no warnings. `harness describe --binding
--planes 5`: 21 to 23 ids per central window, one 4-connected component per id (median 1; at most 4 in folder
`0.56`, where smaller objects cut a larger one), `fraction_nonzero` 0.13 to 0.18 for cells and 0.033 to 0.036
for nuclei. `harness crop --n 4` made 4 crops; in their previews the label edges run along the cells.
`harness verify` passed every check but one, `crop.json has no licence`: the record block of the issue carries
no licence.

## Limits

- **An overlapped object is cut.** Under `smallest` a large cell under several smaller ones keeps only what
  they leave, which can be a sliver or several pieces. The file knows every object whole; one id plane cannot
  hold that. `background` cuts all of them instead.
- **Crossings are a few pixels off.** Where a curve was closed through another curve's pixels, the object's
  edge follows those pixels: the true pixel may lie one beside. Pixels of the other curve that stick out of
  the object by one step can be included.
- **A pocket can be added.** When much of a curve is hidden, the pixels it grows into can enclose a pocket
  between two other curves. In the synthetic check this added 3 to 6% to 6 of 1,204 objects.
- **A hidden run longer than 32 pixels is not bridged.** The object is then its visible pixels alone, an
  outline. Here every curve away from the border that has more than 38 pixels encloses, but nothing raises
  for one that does not.
- A curve drawn broken or dotted is not closed: holes are bridged only through other curves' pixels.
- Holes are filled: an object with a hole in it, drawn as two curves of one colour, is read without the hole.
- Ids do not carry over from file to file. An id is turned back into its colour only with the file.
- Exact colours, one background (black), one height and width for all files. Only the first file's header is
  read when the array is opened; a later file that does not fit raises at `read` of its plane.
- Each file is fetched and decoded whole (`imagecodecs`). Over HTTP every deflated member is its own request.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
