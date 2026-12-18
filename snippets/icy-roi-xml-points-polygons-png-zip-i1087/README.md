# icy-roi-xml-points-polygons-png-zip-i1087

A label. Reads the Icy ROI XML files that lie beside PNG images in a zip, as Cytomine exports them, and draws
their ROIs on the images' grid as class ids: the point ROIs as marked pixels (`rois: points`), or the polygon
ROIs as filled regions (`rois: polygons`). One XML file is one z plane, in the order of a reader of the PNGs.

No earlier snippet reads Icy XML. `png-zip-xy-class-points-krokicki-85` wants headerless `x y class` text lines.

## The format

```
Data_NSCLC/Axx_2704_54622.png    the image
Data_NSCLC/Axx_2704_54622.xml    its ROIs, as Icy saves them: the image's name with the extension .xml
```

```xml
<root>
<name>A07_02256.mrxs_2704_54622</name>
<meta> ... <pixelSizeX>0.4861878454685211</pixelSizeX><pixelSizeY>0.4861878454685211</pixelSizeY> ... </meta>
<rois>
<roi>
<classname>plugins.kernel.roi.roi2d.ROI2DPoint</classname>          the kind: the last part of the class name
<name>21027529</name>
<properties><cytomine.terms>Tryptase</cytomine.terms><cytomineid>21027529</cytomineid></properties>
<position><pos_x>406.36366450000014</pos_x><pos_y>500.7753260000027</pos_y></position>
</roi>
<roi>
<classname>plugins.kernel.roi.roi2d.ROI2DPolygon</classname>
<properties><cytomine.terms>Tile</cytomine.terms> ... </properties>
<points><point><pos_x>0</pos_x><pos_y>0</pos_y></point><point><pos_x>512</pos_x><pos_y>0</pos_y></point> ... </points>
</roi>
</rois>
</root>
```

- **Class.** `properties/cytomine.terms`, the name of the ROI's Cytomine term, as text. The files hold names and
  no ids: the ids of the label are the positions of the names in `params.classes`.
- **Coordinates.** `pos_x` is the column and `pos_y` the row in pixels of the image, with fractions, counted
  from the top left corner of the image: pixel (row `r`, column `c`) spans `[c, c + 1) x [r, r + 1)` and has its
  centre at `(c + 0.5, r + 0.5)`. The `Tile` polygon of the example, the frame of a 512-pixel patch, runs from
  `(0, 0)` to `(512, 512)`. A polygon may reach far outside the image (the outline of a region of the slide).
- **Pixel size.** `meta/pixelSizeX` and `pixelSizeY`, in micrometres.
- **Not read.** `id`, `color`, `stroke`, `opacity`, `z`, `t`, `c` (a PNG has one plane), the `<lut>` and the
  rest of `<meta>`. `<name>` is read only with `unclassed: name`.

## What it returns

- **URLs.** Each url names one zip: a plain URL or `<outer zip url>::<inner zip member>` (an outer
  `<zip>::<glob>` over several inner zips is expanded). Several zips are concatenated in binding order. This is
  how `jpeg-png-zip-rgb-glob` takes its urls.
- **Planes.** `zyx`, `uint8`, always with z. The members matching `params.glob` (`fnmatch`; `*` also crosses
  `/`) are the XML files. Each must have its image beside it, `<path>/<stem>.png` for `<path>/<stem>.xml`, and is
  one plane; the planes are sorted by the **image** member name within each zip. That is the order of
  `jpeg-png-zip-rgb-glob` with the glob of the images, so where every image has an XML file the two have the
  same planes. (Sorting the XML names instead could differ where one stem continues another after a dot.)
- **Grid.** The height and width in the PNG header of the first image: an Icy XML file states no image size.
  No pixel is decoded.
- **Values.** The 1-based position of the ROI's class in `classes`; 0 where there is no ROI.
- **`rois: points`.** Each `ROI2DPoint` marks the pixel it lies in, `(floor(pos_y), floor(pos_x))`. With
  `radius: r` every pixel whose centre is within `r` pixels of that pixel's centre is marked too: a disc
  `2r + 1` pixels across, cut at the image's edge. A pixel in reach of several points takes the nearest, and the
  earlier ROI of the file where two are equally near. The file gives a point no size: a disc is a **marker**,
  not the object's extent.
- **`rois: polygons`.** Each `ROI2DPolygon` is filled: a pixel belongs to it when its centre lies inside, by
  the even-odd rule; an edge counts for the rows from its upper end, included, to its lower end, not included.
  A polygon is cut at the image's edge. Where polygons overlap, the one of the smaller area is on top (area of
  the whole polygon by the shoelace formula, also of its part outside the image; the later ROI of two equal), so
  a region inside another is not hidden by it. A polygon of fewer than 3 points, or one that holds no pixel
  centre, draws nothing.
- **The other kind.** With `rois: points` the polygon ROIs are not looked at, and the other way round: bind
  one label per kind.
- **Region reads.** `read` returns the region it is asked for and draws only the ROIs that reach into it; a
  region is the same pixels as that cut of the whole plane.
- **Voxel size.** `{"y": pixelSizeY * 1000, "x": pixelSizeX * 1000}` nm when every file states the same two
  positive sizes, else `None`. Icy writes 1 where it knows no size, which cannot be told from a true micrometre.
- **Access.** `plane`. `open_array` reads each zip's directory, the first 24 bytes of the first image and
  **every XML file**: the classes are known only from all of them, and so every file is checked before a read.
  For the example that is 12.9 MB of the 498 MB zip for both labels and a patch of the raw (the 700 XML files
  are 9.3 MB deflated and lie in 11 blocks of 1 MiB) and about 2 seconds per label. `read` reads nothing more
  than, the first time a plane is asked for, the first 24 bytes of its image (through `io` the block of the zip
  they lie in, which the raw's read of that plane fetches too). The zip is read by range through `io.open`; one
  that cannot be (a deflated inner zip, a server without Range) is staged whole with `io.fetch`.

## Params and how each is chosen

None of them needs `harness describe`: the record and the zip's member listing (`harness list <zip url>`) give
`glob`, and the snippet's own errors name the rest.

| param | how it is chosen |
|---|---|
| `glob` | the pattern of the XML files, e.g. `Data_NSCLC/*.xml`, anchored at the folder. |
| `rois` | `points` or `polygons`. Without it the error names the two and what the files hold. |
| `classes` | the `cytomine.terms` names to draw, in the order of their ids. Without it, or with a class of the chosen kind in neither `classes` nor `skip`, the error at open names every class the files hold, per ROI kind, with its number of ROIs over **all** files: `ROI2DPoint: {'CD3': 56308, 'Tryptase': 2069, ...}; ROI2DPolygon: {'Tumor Islet': 1898, 'Tile': 700, ...}`. |
| `skip` | classes of the chosen kind that are left out (`[Tile]`, the frame of the patch). A polygon class that lies inside another is better drawn: left out, its pixels go to the class around it. |
| `radius` | `points` only: default 0 (the one pixel). A marker size, to be chosen smaller than the object and than the distance between neighbours. |
| `outside` | `points` only, and only after the error that asks for it: it gives the number of points of the drawn classes outside the image's pixels, how far beyond the edge the farthest lies, and the first of them. `nearest` where they lie on the edge itself (`pos_x` = width: a patch cut with both edges included), `drop` where they belong to something else. |
| `unclassed` | only after the error that asks for it: it gives the number of ROIs without `cytomine.terms`, the first file and their `<name>`s. `name` where the names are class names, `skip` otherwise. |

## What it does with a file that does not fit

All at open, each a `ValueError` that names the zip member:

- **An XML file without `<stem>.png` beside it**: raises and names the members that share its stem.
- **A file that is not well-formed XML, has a DOCTYPE or entity declaration, or is not `<root>` with `<meta>`
  or `<rois>`**: raises.
- **An ROI without `<classname>`, a `pos_x`, `pos_y` or pixel size that is not a finite number**: raises.
- **A class of the chosen kind in neither `classes` nor `skip`**: raises and names all classes with counts, so
  a class the record does not know is found, not dropped.
- **An ROI of a kind other than `ROI2DPoint` and `ROI2DPolygon`** (a rectangle, an ellipse, an area): its class
  must be in `skip`, else it raises; such an ROI is not drawn.
- **An ROI without `cytomine.terms`**, of the chosen kind or of a third kind: raises until `unclassed` says
  what becomes of it.
- **A point of a drawn class outside the image's pixels**: raises until `outside` says what becomes of it.
- **`radius` or `outside` with `rois: polygons`**: raises.

At `read`: **an image of another size than the first** raises when its plane is first read.

A class in `classes` that no ROI has draws nothing and does not raise, so that arrays over parts of a set can
share one list of ids.

## Known limits

- PNG images only, each beside its XML file under the same stem. An image without an XML file is not a plane:
  a reader of all PNGs then has more planes, and the harness refuses the pair by its shape.
- The grid is the first image's; the size of another image is read when its plane is first read, not at open.
- Class ids only (semantic): there is no instance output. Two points of one class in one pixel are one mark.
- Only point and polygon ROIs are drawn; a polygon is filled, never drawn as an outline.
- Whether a polygon that crosses itself is meant by the even-odd or the non-zero rule is not stated in the
  files; the two give the same pixels for every polygon of the example.
- A point's disc is a marker of a chosen size. Discs of neighbours closer than `2r + 1` pixels meet, and each
  pixel goes to the nearer point.
- A polygon wholly covered by smaller ones leaves no pixel.
- At most 255 classes, `radius` at most 255.
- The class is `properties/cytomine.terms` taken whole; a value that lists several terms is one class name.
- Member names are matched as the zip spells them; the extension `.xml` in any case, `.png` or `.PNG`.

## Example

`examples/zenodo-15705300-nsclc-tumor-microenvironment-patches.yaml`: 700 patches of 512 x 512 pixels of
multiplex immunohistochemistry of lung cancer (one zip, 498 MB), each with its Icy XML file. What was read on
the whole set while testing, not on one file:

- **Files.** 700 XML files, each beside its PNG; the `<name>` of every file ends in its PNG's stem. Pixel size
  0.4861878454685211 um in all. 62,595 ROIs: 59,024 points and 3,571 polygons, no other kind.
- **Points.** CD3 56,308, Tryptase 2,069, Nkp46 445, Ash 178, Mitosis 21, Stroma 1, and 2 without
  `cytomine.terms` whose `<name>` is CD3 (`unclassed: name`). 22 CD3 points have `pos_x` or `pos_y` exactly
  512.0 (`outside: nearest`). 2,840 points repeat the position and class of an earlier point of their file.
- **Polygons.** Tumor Islet 1,898, Tile 700 (the frame of the patch in every file), Tumor 682, Stroma 153,
  Necrotic 63, White 46, Blood vessel 27, Mucin 2. Their vertices reach from -36,350 to 40,659 pixels. Of the
  overlapping pairs of a file, 2,444 are nested and 60 overlap in part.
- **The drawing.** Every plane of both labels equals, in every pixel, a drawing written independently (the
  nearest point by brute force; polygons by counting the crossings of a ray from each pixel centre). 2,160
  region reads equal the same cuts of their plane.
- **Placement.** Overlays show the CD3 markers on the dark brown cells, the Tryptase markers on the teal cells
  and the Tumor Islet regions on the nests of tumour cells; the darkness under the markers against the same
  markers mirrored, transposed, turned or moved is in the binding's `reasons`.
- **Crops.** `harness crop --n 4` made 4 crops with both labels.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
