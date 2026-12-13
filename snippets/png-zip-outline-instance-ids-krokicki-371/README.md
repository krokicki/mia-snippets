# png-zip-outline-instance-ids-krokicki-371

Reads instance annotations that were saved as drawings: 8-bit RGB PNGs in which every object is an unfilled
outline, one pixel wide, in a colour of its own on black, the colours chosen file by file. Each file becomes one
z plane of integer instance ids (`zyx`, `uint16`) in which every outline is filled. A plane holds objects, not
lines, and never the R, G, B samples.

Why it exists: in `figshare-13102958-bcell-fluorescence-contours` the ground truth of each field is
`cell_gt<nnn>.png` and `nucleus_gt<nnn>.png`, the contour of every cell or nucleus drawn in its own colour (37
to 189 colours a file, different in every file). `png-rgb-colour-class-ids` wants one colour table for all
files and reads a colour as a class; `png-zip-grey-glob-krokicki-92` wants grey pictures;
`png-zip-colour-instance-ids-krokicki-287` reads objects that are filled with their colour, and would return
these outlines as thin rings, cut wherever another outline crosses them.

## What a file becomes

The ids of a plane are made from its file alone. There is no colour table, in the binding or anywhere else.

- **Background.** Black `[0, 0, 0]` is 0. Every other colour is one object, whatever the colour. A file in
  which more than a quarter of the pixels are not black raises: outlines drawn over the image they mark, or
  filled masks, are not for this snippet.
- **An object is its outline and everything the outline encloses.** A pixel is enclosed when it cannot be
  reached from outside the outline by steps over pixel edges without crossing it. Pixels of the outline's
  colour that enclose nothing (a spur, a line along the image's edge) belong to the object as well.
- **The image's edge closes an outline.** An outline that ends on the edge of the image encloses what lies
  between it and the edge. (In the example the outlines of objects cut by the edge run along the edge
  themselves, so this is not needed there.)
- **Outlines hidden by other outlines.** A file is one flat picture: where two outlines cross, or run along
  each other, the one drawn later takes the pixels, and the other is no longer closed in its own colour (1756
  of the example's 4543 outlines). Before it is filled, such an outline is completed over the pixels that hide
  it. A *loose end* is a pixel of the outline whose neighbours of its own colour (of the 8 around it) lie on one
  side of it, or that has none. From each loose end the pixels of other colours are searched, breadth first, for
  the nearest other loose end of the same outline, and the shortest ways are taken first, each end once. Ends of
  different pieces of the outline are joined before the ring is closed, so that a short piece between two
  crossings is not joined to itself. Black pixels are never crossed: only a pixel that another outline covers
  can be a hidden pixel. The pixels of the ways are part of the object, like its outline.
- **An outline that still encloses nothing** (no way between its ends, or too little of it left) is the object
  of its own pixels: a thin line with its id. Nothing raises; in the example these are 4 remains of 4 to 8
  pixels of nucleus outlines that are almost wholly covered.
- **Overlap.** Objects whose outlines cross overlap, and a plane has one id per pixel. Objects are painted
  largest first (by filled pixel count; the lower id first among equals), so a pixel inside several objects has
  the id of the smallest, and an object drawn inside another stays whole. The larger object loses those
  pixels and can fall into several parts; one that is wholly covered by smaller ones has no pixel.
- **Two objects of one colour** in one file are one object: the id is the colour's. Each of their outlines is
  filled if it is closed; if not, their loose ends may be joined to each other. The example has none (every
  filled object is one connected piece).
- **Ids** run from 1 with no gaps over the colours of the file, in the order in which a row by row reading
  first meets each colour. They are unique within a plane and say nothing across planes: id 7 of one plane and
  id 7 of the next are unrelated objects.

The colours are compared exactly: a colour that differs by one step in one sample is another object. The
snippet does not smooth or threshold.

- **URLs.** Each url is a zip member glob `<zip url>::<pattern>`, a zip member `<zip url>::<member>`, a glob
  over an HTTP directory index `<dir url>/::<pattern>` or a plain PNG url (`fnmatch` syntax; `*` also crosses
  `/`). A glob is expanded with `io.expand` and sorted by name as strings; several urls are concatenated in
  binding order, and a file named twice raises. A zip glob that matches nothing raises with the zip's folders
  and their file counts.
- **Pairing.** A raw read by `png-zip-grey-glob-krokicki-92` over `cell[0-9]*.png` and this snippet over
  `cell_gt*.png` pair plane for plane when both lists, sorted by name, run through the same numbers. The snippet
  cannot check that across arrays, so the binding's `reasons` say why the planes pair.
- **Axes.** Always `zyx`, also for one file (a stack of one plane), as `png-zip-grey-glob-krokicki-92` reads
  the images.
- **Dtype.** `uint16`. A file with more than 65535 colours raises.
- **Access.** `plane`: an id depends on every pixel of its file, so any region of a plane costs fetching and
  decoding the file and filling its outlines (0.02 to 0.6 s a file in the example). A stored member or a plain
  url is read by range through `io.open`; a deflated member raises `NeedsFetch` and is staged with `io.fetch`,
  one request for the member. The last file read is kept as ids, so the patches of one plane cost one file.
- **Voxel size.** `None`. A PNG's `pHYs` chunk is a print resolution, not the microscope's pixel size.

`open_array` expands the urls and reads the first file's PNG header, nothing else. Every file must be an 8-bit
RGB PNG of the first file's height and width; one that is not raises at `read` of its plane, saying what it is.

## Params and how they are chosen

None. The background is black, every outline is filled, and nothing about a file has to be known before
binding; `harness describe`'s format parsers are not needed. Whether a set of files is of this kind shows in
the files themselves: a decoded file is black but for thin lines of a few hundred pixels per colour. A binding
that wants the outline pixels alone, or the objects that overlap kept apart, needs another reader.

## Known limits

- A pixel has one id. Where objects overlap, the larger loses the shared pixels (in the example 3.6 to 11.6 %
  of the labelled pixels of a cell plane and 0.7 to 5.0 % of a nucleus plane lie in more than one object), and
  the ids say nothing about which cell lay on top.
- A hidden stretch of an outline is replaced by the shortest way over the outlines that hide it, which need not
  be the way the outline went. At a crossing that is the one hidden pixel; where a long stretch is hidden (up
  to 48 pixels in the example, 1 pixel in most), the object's edge there is a guess, and a corner of the object
  can be lost or gained.
- Loose ends are found on lines one pixel wide. An outline drawn thicker has none; it is filled if it is closed
  and left as it is if not.
- A gap that no other outline covers (an outline that was drawn open) is not closed, except by the image's
  edge.
- A concave object that ends on the image's edge in two places is filled up to the edge between them.
- Only black is background, and outlines with blended edges (anti-aliased lines, JPEG-like noise) have a rim of
  many colours, each of which becomes an object; the number of ids in a plane, against the number of objects
  expected, shows it.
- Only the first file is looked at when the array is opened. A later file of another size or kind shows at
  `read` of its plane.
- 8-bit RGB only. RGB with alpha, 16 bit, grey and palette PNGs raise, and so does an RGB file with a `tRNS`
  chunk, for which the decoder makes an alpha sample.
- An array has one height and width; files of another size are bound as an array of their own.
- Each file is fetched and decoded whole (`imagecodecs`), and its coloured pixels are walked in Python, so this
  is for fields of view with some tens of thousands of outline pixels, not for whole slides.
- Over HTTP every deflated member is its own request, made when its plane is first read.

## Example

`examples/figshare-13102958-bcell-fluorescence-contours.yaml`: 21 widefield fields (1040x1388) of murine B
cells, F-actin (`cell<nnn>.png`) and DAPI (`nucleus<nnn>.png`), each with its contour ground truth
(`cell_gt<nnn>.png`, `nucleus_gt<nnn>.png`), in one 16.9 MB zip of deflated members. Two raws read by
`png-zip-grey-glob-krokicki-92` and two labels read by this snippet, all `zyx`, `(21, 1040, 1388)`.

While the snippet was written the zip was staged whole and every file of it was looked at:

- all 42 ground truth files are 8-bit RGB, 1040x1388, with no chunks besides `IHDR`, `IDAT` and `IEND`; every
  pixel whose three samples are equal is black, so the outlines are on black, with no blended edges; a file has
  37 to 189 colours, 4543 in all;
- 1756 of the 4543 outlines enclose nothing in their own colour, and 7121 hidden pixels were found for them;
  4539 objects are filled, each one connected piece, and 4 are the remains described above;
- every colour of every file has its id in the plane (4543 ids);
- the mean image value under the labelled pixels is 4.9 to 23.7 times the mean elsewhere in the 21 cell pairs
  and 8.4 to 17.9 times in the 21 nucleus pairs, which is what labels that lie on their own image give;
- a crowded region of `cell_gt019` was drawn as image, outlines and filled ids side by side and looked at, and
  so were single outlines of `cell_gt003`, `cell_gt004` and `cell_gt012` with their loose ends and the ways
  found between them.

`harness smoke` on the binding is `ok` (0.55 MB fetched for the four first planes; it warns that the label
dtype `uint16` is not the record's `uint8`, which describes the stored RGB samples). `harness describe
--binding --planes 21` reads every plane of both label arrays without an error: 1749 ids with 1709 in one
4-connected component on the planes' central 1024x1024 pixels for the cells, 1756 with 1752 for the nuclei; the
others are objects that a smaller object lying on them cuts into parts.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
