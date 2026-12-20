# imagelabeler-session-mat5-rectangles-tiff-zip-i1428

Reads a **MATLAB Image Labeler app session** (what "Save Session" writes) together with the images it names:
the session's rectangle ROIs filled on the yx grid of each image, and the images themselves, one image per z
plane (`zyx`). Both arrays come from this snippet so that they hold the same images in the same order.

A session is one object of class `vision.internal.imageLabeler.tool.Session` in a v5 MAT-file. It is not the
`groundTruth` object the app exports (`groundtruth-mat5-pixel-labels-tiff-png-tar-i1162` reads that), and the
file holds no numeric variable: MATLAB keeps a class object's properties in the file's subsystem element (MCOS),
which is decoded here with numpy and zlib, following the object references from the session down to the ROIs.

- **URLs.** Two: the MAT-file (a zip member, deflated or stored, or a plain URL; fetched whole, it is small), then
  the zip that holds the images, `<zip url>` or `<outer zip url>::<inner zip member>`. The image zip is read by
  range where it can be and staged whole with `io.fetch` where it cannot (a deflated member of another zip).
- **What the object says** (as Computer Vision Toolbox 9.3, R2020b, saves it):
  `ImageFilenames{k}`, the path of image k on the machine it was labelled on;
  `ROILabelSet.DefinitionStruct(j)` with `Name`, `LabelID` and `Type` (an enumeration: Rectangle, Line, ...);
  `ROIAnnotations` -> `ROIAnnotationStructManager` -> `AnnotationStructs{1}` -> `AnnotationStruct_(k).<Name>`,
  the ROIs of label `<Name>` on image k: a struct array with `Position` (`[x y w h]`) and `LabelUIDs`, or `[]`.
  A rectangle label saved as an M x 4 matrix is read as well. `FrameHasAnnotations` is not used.
- **Planes.** The session's images that carry at least one ROI of any label, in the order of `ImageFilenames`,
  for the image array and for every label array, whatever `labels` it reads. An image of the zip that the
  session does not list, or lists without an ROI, is no plane: it is not presented as an empty label.
- **Which member is which image.** By name, never by the order of either list. A session path's base name (after
  its last `/` or `\`) is looked for among the members' base names, compared as text with the extension, so a
  `.jpg` of the same stem is not the `.tif`. Where the deposit renamed its files, `session_key` and `member_key`
  give each name a key (the capture groups of a regular expression over the whole base name) and equal keys
  pair; `pairs` names the member of an image that neither pairs. No member, several members, or one member for
  two images raise.
- **A rectangle** is MATLAB's `[x y w h]` in pixels of the image as loaded, counted from 1, spanning x - 0.5 to
  x + w - 0.5: it covers the pixels whose centre lies in it, columns `x-1 .. x+w-2` and rows `y-1 .. y+h-2`
  here for whole numbers. The part beyond the image is cut; one that keeps no pixel raises.
- **`boxes`**: `instance` fills each rectangle with its 1-based number among its image's read rectangles (the
  read labels in definition order, each label's ROIs in saved order; numbers restart in every plane);
  `semantic` fills it with its label's `LabelID`. Where rectangles overlap the one covering fewer pixels is on
  top, the later one among equals.
- **Images** are single-page grey TIFFs of integers (MINISBLACK). A member is inflated whole (zipfile checks its
  CRC) and only the strips or tiles under the region are decoded. MATLAB's `imread` and tifffile both ignore the
  Orientation tag, so the grid is the one the ROIs were drawn on.
- **Shape** `(images, height, width)`; images of several sizes are one array per `size`. **dtype** the TIFFs'
  (image), `uint16` (label). **Access** `plane`. **Voxel size** `None`: a session states none and the example's
  TIFF tags say 96 dpi, a default.

## Choosing params

Nothing needs another tool: each error states the choices.

- `array`: `image` for the raw, `label` for a label. Without it the error states the session: toolbox version,
  number of images and of images with an ROI, every label definition (name, LabelID, type, ROIs, images that
  have one) and four of its paths.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; the error names the two.
- `labels`: leave it out to read every label; name some to leave classes out or to bind a class by itself.
- `session_key`, `member_key`, `pairs`: bind without them first. If the session's base names are the members',
  that is all. If not, the error lists the session's unpaired names, the zip's unpaired members and the zip's
  folders; write the two expressions around what the names share and bind again. What is left unpaired on both
  sides is then listed (the members that `member_key` matches first), and goes into `pairs` when there is
  evidence for it; say in the binding what that evidence is.
- `glob`: only where the error says an image has several members in different folders.
- `size`: only where the error lists several sizes.

## Known limits

- One layout of the session object: the one named above. Another release's that differs raises with what the
  object holds; it is not guessed.
- Rectangle labels only. Line, polygon, pixel and scene labels raise when they are among the labels read;
  sublabels and attributes are ignored.
- Images are single-page grey integer TIFFs; anything else raises with what the file is.
- Open inflates every paired TIFF once to reach its directory (the example's lie behind the pixels): 49 members,
  400 MB, a few seconds; the sizes are then remembered for the job's other arrays. The image zip is needed by the
  label array too, for the member names and the grid.
- A session image with no member raises; there is no option to leave it out.
- Names pair as text: `0.03` and `0.030` are different keys.
- Instance numbers restart in every plane and depend on `labels`. The label is boxes, not outlines.
- Exercised only on constructed inputs, not on a real file: base-name pairing that succeeds, `glob`, a label
  saved as a matrix, fractional rectangles. Not exercised at all: images without ROIs being left out, several
  sizes, a rectangle that reaches beyond its image, a plain (not nested) image zip read by range.

## Example

`examples/mendeley-gtcb8j5gcb-laser-cutting-tool-sem-defects.yaml`: backscatter SEM images of laser-processed
tungsten carbide surfaces. `SEM Labeling Session.mat` (96,812 bytes, created 10 Jun 2021) holds a session of 49
images, all with ROIs, and seven labels, all of type Rectangle, 1,991 rectangles in all:

| LabelID | Name | rectangles | images |
|---|---|---|---|
| 1 | dissociation | 51 | 28 |
| 2 | spherical_pore | 110 | 21 |
| 3 | splatter | 268 | 24 |
| 4 | crack | 829 | 39 |
| 5 | balling | 506 | 36 |
| 6 | voids | 102 | 20 |
| 7 | porosity | 125 | 17 |

Every `Position` is four whole numbers; x 8..1997, y 9..1496, x + w at most 2045 and y + h at most 1537, so
every rectangle lies inside 1536 x 2048 read as above (rows up to 1535), and one would reach a row past the
image if `[x y w h]` were read as corner to corner. Between 2 and 87 rectangles an image.

The session's paths are `C:\Users\...\Crack Density\SEMtif\fl<a>fr<b>.tif`; the deposit's nested zip holds the
same 7 x 7 grid of parameters as `L<a>_F<b>_V500_D0.02.tif`, seven of them with a suffix (` (2).tif`, ` (3).tif`,
` (2_.tif`) where a JPEG has the plain name: `L0.149_F5_V500_D0.02` occurs as `.jpg` and as `.tif`, which is why
`member_key` ends in `\.tif`. The 12 `.jpg` and 17 `.jpeg` are not in the session and get no label. The keys
pair 48 of the 49 as text. The last, `fl0.149fr78.tif`, has no `F78` in the zip, and `L0.149_F75_V500_D0.02.tif`
is the one TIFF left over: `pairs` names it. **The pairing rests on the names**, so it was checked against the
pixels: for each of the 49 sets of rectangles and each of the 49 TIFFs, the mean over the rectangles of (standard
deviation inside the rectangle minus that of a 12-pixel frame around it). The set scores highest on its own
image for 41 of the 49 (chance: 1 of 49), `fl0.149fr78.tif` among them, and within the best 9 for the other
eight. Drawn on the images, the `balling` rectangles frame the bright spheres and
the `crack` rectangles the cracks.

Tested: every plane of the image array equals tifffile's read of the member paired by a separate script, and
every plane of four label bindings (`semantic`, `instance`, `instance` of `crack`, `semantic` of `voids` and
`balling`) equals a separate decode of the MAT-file rasterised by a per-pixel test, also on boxes within planes
and stepped slices. `harness smoke` passes and `harness crop --n 4` (seed 1) made 4 of 4 crops, none rejected.
The example's `snippets_commit` is the commit before this snippet's own.
