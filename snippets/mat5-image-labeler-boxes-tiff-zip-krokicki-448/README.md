# mat5-image-labeler-boxes-tiff-zip-krokicki-448

Reads the rectangle labels of a MATLAB **Image Labeler session** as a label array: one image per z plane (`zyx`,
`uint16`), each plane the rectangles of that image filled on the image's own grid. It reads **labels only**; the
images are bound with a TIFF snippet (`tiff-zip-channel-pages-canvas-krokicki-137` with the same glob gives the
same z order).

It exists because no catalog snippet reads a MATLAB class object: the catalog's mat5 snippets read plain
variables, and of this file they see only an unnamed `uint8 [1, 431752]` array.

## The file

What the Image Labeler app of the Computer Vision Toolbox writes with *Save Session*: a MATLAB v5 MAT-file whose
one variable is an object of class `vision.internal.imageLabeler.tool.Session`. MATLAB stores such an object (an
"MCOS" object) as a reference, and keeps the contents of all objects in the file's *subsystem*: a second, embedded
MAT-file holding a `FileWrapper__` cell array. Its first cell is a table (names, classes, objects and their
property blocks), the following cells are the property values, the last one each class's defaults. Objects refer
to each other by `uint32` arrays that start with `0xDD000000`.

The snippet parses all of that itself with numpy and `zlib` (no scipy, nothing is constructed from a class name)
and walks the session:

| what | where in the session |
|---|---|
| image file names | `Session.ImageFilenames` (cell of paths on the labeller's computer) |
| labels: name, id, ROI type | `Session.ROILabelSet.DefinitionStruct(i).Name`, `.LabelID`, `.Type` (a `labelType` enumeration) |
| ROIs per image and label | `Session.ROIAnnotations.ROIAnnotationStructManager.AnnotationStructs{1}.AnnotationStruct_(image).<label>(k).Position` |

A `Rectangle` label's `Position` is `[x y w h]`. Nothing here is assumed from the paper or from the deposit's
name: the class names, their ids, the ROI type and the coordinates are what the file states.

## Params

- **urls**: exactly two, in either order (no globs): the session `.mat` (a plain URL or `<zip>::<member>`) and
  the **zip that holds the images** (a plain URL, or `<outer zip>::<inner zip>` for a zip nested in a zip). They
  are told apart by their first bytes.
- **`images`** (always needed): `fnmatch` pattern over the image zip's member names (`*` also crosses `/`) that
  stands for the labelled images, e.g. `<folder>/*.tif`. Every match is one z plane, in the order of the member
  names sorted as strings. **How to choose it:** leave it out and the error lists the zip's folders with their
  file counts by extension, and the file names the session stores. It must match exactly the images the session
  names: see pairing below.
- **`boxes`** (required): `instance` fills each rectangle with its 1-based position among all rectangles of its
  image (labels in the session's definition order, each label's ROIs in stored order); ids restart in every
  plane. `semantic` fills it with its label's `LabelID`, as the session defines it.
- **`labels`** (always needed): the names of the session's labels to paint: one name for an array per class, all
  of them for every rectangle. **How to choose it:** leave it out and the error lists every definition, e.g.
  `'crack' (LabelID 4, Rectangle, 829 ROIs in 39 of 49 images)`. A name the session does not define, or a label
  whose type is not `Rectangle`, raises with the same list. Ids do not depend on it: an instance id counts all
  rectangles of the image (so the per-class arrays of an image have disjoint ids), a semantic id is the `LabelID`.
- **`pair_by`** (optional): the session stores the paths the images had on the labeller's computer, and a deposit
  may have renamed them. By default an image and a session entry pair when their file names without folders and
  extension are equal. `pair_by` is a regular expression (Python `re`, searched in that name): they pair when it
  finds the same text in both, the text of its groups when it has any. It must find something in every name and
  no two names of one side may give the same text. **How to choose it:** bind without it; the error lists the
  session entries without an image and the images without an entry, and the rule shows in the two lists.
- **`renamed`** (optional): `{file name in the session: file name in the zip}` for single pairs that neither rule
  gives. These pairs are made first; both names must exist. **How to choose it:** only for what the same error
  still lists after `pair_by`, and only with a reason for each pair that does not rest on the names alone.

`images` and `labels` are declared `required: false` in `snippet.yaml` although the snippet refuses to open
without them: the loader rejects a missing `required` param before the snippet runs, and then the error could not
list what the files offer.

**Pairing is one to one or open fails.** Every image the glob matches must get exactly one session entry and
every session entry exactly one image; the error lists both leftovers. So an unlabelled image is never an
all-background plane by accident, and a session entry is never dropped silently.

## What a plane is

- **Grid.** Each plane's grid is its own image's, from the first page of that TIFF's header (height, width; no
  pixel is decoded). `open_array` reads the first image's header; `read` checks the header of every image it
  paints and raises, naming the file, on another size.
- **Pixels of a rectangle.** `[x y w h]` covers columns `x .. x+w-1` and rows `y .. y+h-1`, counted from 1 (the
  Computer Vision Toolbox's box convention), i.e. `[y-1, y-1+h) x [x-1, x-1+w)` in numpy terms. A rectangle with
  a fractional number raises (which pixels it covers would be a guess), as does one that is empty or reaches
  outside its image; there is no clipping.
- **Overlaps.** Rectangles are painted largest first, so where two overlap the smaller one is on top (their order
  breaks ties). An overlapped pixel carries one value. Background is 0.
- **Orientation.** An image with rectangles whose TIFF `Orientation` tag is not 1 raises.
- **The labels are boxes, not masks**: where a rectangle was drawn, not the outline of the object.
- **Access** `plane`. **dtype** `uint16`. **Voxel size** `None`: a session states none.
- **Cost.** `open_array` reads the session (whole; at most 64 MiB, inflating to at most 256 MiB), the image
  zip's directory and the first image. A plane costs its image, read whole from the zip for the header (a TIFF's
  header may be anywhere in the file). An image zip that is a deflated member of an outer zip cannot be read in
  part and is staged whole once (`io.fetch`), which the raw's snippet needs as well.

## Known limits

- One session per array, of the layout above, written by Computer Vision Toolbox 9.3 (R2020b): the only one read
  on real data. Sessions of other releases, Video Labeler / Ground Truth Labeler sessions and exported
  `groundTruth` objects are other layouts; the snippet raises, naming the part that is not as expected. MCOS
  table versions 2 to 4 are accepted, version 3 was read.
- `Rectangle` labels only. Line, polygon, pixel and scene labels, sublabels and attributes are not painted.
- Images are TIFF files in one zip. A session that names JPEG or PNG files needs another snippet.
- Shapes and orientations of images beyond the first are checked at `read`, not at `open`.
- More than 65,535 rectangles in one image raise.
- On real data the session was a member of a zip and the images were in a deflated zip nested in that zip. A
  stored nested zip (read by range), a plain image zip and a plain `.mat` URL go through the same code and were
  exercised on a local range server with the real session and synthetic TIFFs only; a big-endian MAT-file was
  never read.

## Example

`examples/mendeley-gtcb8j5gcb-laser-cutting-tool-sem-defects.yaml`: Mendeley Data `gtcb8j5gcb`, backscatter SEM
images of laser-processed tungsten carbide cutting tools. The deposit zip holds `SEM Labeling Session.mat`
(96,812 bytes) and, as a deflated member, a 381 MB zip of 49 TIFFs (1536x2048 `uint16`), 17 `.jpeg` (1576x2048)
and 12 `.jpg` (1536x2048). The raws are the draft's three arrays, the TIFFs first; the labels are seven per-class
instance arrays and one class-id array, all on the TIFFs.

What the session turned out to hold (the issue asked for each to be read from the file):

- **Classes**: `dissociation` (LabelID 1, 51 ROIs), `spherical_pore` (2, 110), `splatter` (3, 268), `crack`
  (4, 829), `balling` (5, 506), `voids` (6, 102), `porosity` (7, 125); all of type `Rectangle`; 1,991 ROIs, every
  one `[x y w h]` in whole numbers, x 8..1997, y 9..1496, w 24..1103, h 26..567.
- **Which images carry labels**: the 49 TIFFs and nothing else. The session names 49 files,
  `C:\Users\...\Crack Density\SEMtif\fl<L>fr<F>.tif`, and every one has at least one ROI. No JPEG is named, so
  the question which rows the boxes of the 1576-row `.jpeg` files refer to does not arise. No session entry is
  without a file.
- **Pairing**: the deposit renamed the files (`fl0.030fr17.5.tif` is `L0.030_F17.5_V500_D0.02.tif`, some with a
  suffix such as ` (2)` or ` (2_`), so base names do not pair, and the two sort orders differ (position does not
  pair either). `pair_by` finds the two laser settings in both names and pairs 48; the last entry,
  `fl0.149fr78.tif`, and the last TIFF, `L0.149_F75_V500_D0.02.tif`, are paired by `renamed`.
- **Checked on pixels**: for 36 of the 49 entries the contrast between the inside of the entry's rectangles and
  a ring round them is highest on the image it is paired with, out of all 49; overlays of three entries, the
  `renamed` one among them, show the rectangles tight round balls, cracks and pores. The largest `y+h-1` is
  exactly 1536, the last row, which is what the from-1 convention gives for a box drawn to the edge.
- **Overlaps**: 155 pairs of rectangles of one class and 140 pairs of different classes overlap; none is hidden
  completely. The rectangles cover 18.7 % of the pixels.

Tested on the real deposit: smoke passes (raws `[49, 1, 1536, 2048]`, `[17, 1576, 2048]`, `[12, 1536, 2048]`;
eight labels `[49, 1536, 2048]`; 381.7 MB fetched), a 4-crop run wrote crops with all eight labels, and every
plane of the instance, semantic and one-class arrays equals a second, separately written reading of the file.
The parser was also run on 3,000 damaged copies of the session (bytes changed, file cut): each either raised a
`ValueError` or parsed.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
