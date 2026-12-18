# omero-transfer-xml-roi-boxes-i943

Reads the **Rectangle ROIs of an OMERO transfer pack** as a label stack: `zyx`, `uint32`, each rectangle filled
on the z plane of its image's pixel file. A transfer pack is what `omero-cli-transfer` writes: the pixel files
and one OME-XML document, `transfer.xml`, that holds no pixels and states every image, its ROIs and its file.
The label's planes are the pack's image files in the order in which the raw array's snippet takes them.

It was written for "Brightfield images of cells and spheroids in wells annotated with bounding boxes" (Zenodo
13329153, `yolo_omero_dataset.zip`): 1,615 crops `pixel_images/<OMERO image id>.tiff` of 146 x 136, and

```xml
<OME xmlns="http://www.openmicroscopy.org/Schemas/OME/2016-06">
  <Image ID="Image:7912" Name="well_000_t0_x411.15_y3403.08">
    <Pixels ID="Pixels:7912" DimensionOrder="XYZCT" Type="uint8" SizeX="136" SizeY="146" SizeZ="1" SizeC="1" SizeT="1">
      <MetadataOnly/></Pixels>
    <ROIRef ID="lsid:10505"/>
    <AnnotationRef ID="Annotation:10508842192561523509"/>
    <AnnotationRef ID="Annotation:10508842192561523510"/>
  </Image>
  ...
  <StructuredAnnotations>
    <XMLAnnotation ID="Annotation:10508842192561523510" Namespace="openmicroscopy.org/cli/transfer"><Value>
      <CLITransferServerPath><Path>pixel_images/7912.tiff</Path></CLITransferServerPath></Value></XMLAnnotation>
  </StructuredAnnotations>
  <ROI ID="lsid:10505"><Union>
    <Rectangle FillColor="-256" StrokeColor="-65281" StrokeWidth="1.0" Text="spheroid" ID="Shape:129443"
               TheZ="0" TheT="0" TheC="0" X="67.4333357378288" Y="76.3972323841518"
               Width="43.16667022705073" Height="44.333329772949156"/>
  </Union></ROI>
</OME>
```

Why the nearest snippet did not fit: `jpeg-xml-boxes-numbers` and `jpeg-xml-boxes-overhang-i816` read one
VOC-like `<annotation>` file per image (their error on this root element is in issue 943). Here one document
holds the boxes of every image, as ROIs that the images refer to by ID.

## What it reads

- **URLs.** First `transfer.xml`: a plain url or a zip member, one file, not a glob (a deflated member is staged
  whole). Then the image files, written **exactly as the raw array's `urls`**: a zip member glob
  `<zip url>::<pattern>`, a directory glob `<dir url>/::<pattern>`, or plain urls. This snippet takes globs
  (`fnmatch` syntax, expanded with `io.expand`).
- **Planes.** The image files the urls stand for, the urls in binding order and each glob's files sorted by
  name: the order of `tiff-single-plane-glob-i540` (without `suffix` and `skip`) and of the other
  one-file-per-plane readers. Nothing is left out or reordered, so with the raw's urls plane `z` of the label
  is plane `z` of the raw. A file named twice raises.
- **Which image a plane is.** The document says it: an `<Image>` refers by `<AnnotationRef>` to an
  `<XMLAnnotation>` whose `<CLITransferServerPath><Path>` is the image's pixel file, a path from the pack's
  folder (`pixel_images/7912.tiff`). A plane's image is the one whose path, appended to the folder of
  `transfer.xml` (the zip, or the member's folder in it; the url's folder for a plain url), is the plane's url.
  In this pack the file's name is the number of `Image:<id>`, but the id is not what is matched.
- **Files and images pair one to one.** A plane file that is no image's raises (nothing would say that it has
  no box), an image whose file is not among the urls raises, and so do two images with one path or an image
  that states no path. Each error names the files or images, the first and last file of the urls and the first
  image's file.
- **Grid.** The images' `SizeY` x `SizeX` from their `<Pixels>`. No image file is opened: the raw's snippet
  reads them, and the harness compares the two shapes. Images of several sizes raise with the sizes and their
  counts (an array has one shape); an image with `SizeZ` or `SizeT` other than 1 raises.
- **Boxes.** An image's boxes are the `<Rectangle>` shapes in the `<Union>` of every `<ROI>` its `<ROIRef>`
  elements name. `X`, `Y` are the left and top edge and `Width`, `Height` the extent, in pixels of the image, x
  across (columns) and y down (rows), 0 at the image's left and top edge. They are edges, not pixel indices:
  pixel `i` spans `i` to `i + 1`, and a box holds every pixel that its inside reaches into, columns `floor(X)`
  to `ceil(X + Width) - 1` and rows `floor(Y)` to `ceil(Y + Height) - 1` (`X 67.43 Width 43.17` is columns 67
  to 110).
- **Boxes and the image's edge.** A box that reaches over the edge keeps its part inside. A box that lies
  **wholly outside** its image keeps no pixel and is left out, and `outside_boxes` must state how many there
  are; open raises on another number and lists them.
- **Values.** `boxes: semantic` fills a box with the 1-based position of its `Text` in `classes`.
  `boxes: instance` fills it with the number of its ROI's ID (`lsid:10505` is 10505, the OMERO ROI id): the
  value names the ROI in the document, all rectangles of one ROI share it, and no two ROIs of a pack do.
- **Overlap.** Where boxes of one plane overlap, the smaller one is on top (of two of equal area, the later in
  the image's ROIRef order). An image without `<ROIRef>`, and every pixel outside the boxes, is 0.
- **What else raises.** A root element other than `<OME>`; a DOCTYPE or entity declaration; a ROI shape that is
  not a Rectangle (Polygon, Ellipse, Mask, ..., with the count of each kind); a Rectangle with a `Transform`,
  with `TheZ` or `TheT` other than 0, without area, or whose numbers are not numbers; a `<ROIRef>` to a ROI the
  document does not hold; a ROI that no image refers to; a `Text` outside `classes`.
- **Array.** `zyx` also for one image, `uint32`, access `plane`: the boxes are in memory after open, so a whole
  plane costs no more than a part of it and the harness can look over a plane for its few boxes.
  `voxel_size_nm` is `None`.

## Choosing params

Nothing has to be known about the files beforehand, and `harness describe`'s format parsers are not needed.
The urls are `transfer.xml` from the zip's listing (`harness list <zip url>`) and the raw array's urls, copied.
Each param is chosen from the error that `harness smoke` shows without it:

- `boxes` (required): `semantic` for class ids, `instance` for one id per ROI. Without it open raises with the
  `Text` values of the document and the number of rectangles of each, e.g.
  `'cell' (1688), 'spheroid' (182), 'compacted' (75), 'dead' (6)`.
- `classes` (required with `semantic`): those `Text` values in class id order. The document gives them no
  order, so the order is the binding's choice (the record's class list where it has one) and needs a reason. A
  `Text` that is not listed, or a rectangle without one, raises with every value and its count. A listed class
  that no rectangle has is an id without pixels.
- `outside_boxes` (default 0): the number that the error states. With boxes wholly outside their image open
  raises `4 boxes lie wholly outside their image of 146 x 136 (SizeY x SizeX), not params.outside_boxes 0:
  Image:7877 lsid:9458 Text 'cell' X -30.4726 Y 639.43 Width 179.464 Height 10.3939; ...`. Set it when the
  listed boxes are strays; when most boxes are outside, the document is not of these images.

## What open and read cost

- **Open:** `transfer.xml` (170 kB deflated, staged whole, 3.2 MB parsed) and the zip's directory (once per
  job, kept by the harness).
- **Read:** nothing. A region is painted from the boxes in memory; only the boxes that the region touches are
  drawn.

## Known limits

- The labels are filled rectangles around objects, not outlines. Boxes of neighbouring cells overlap; a pixel
  holds one value, the smallest box's.
- An image without ROIRef is background whether or not anybody looked at it (669 of the 1,615 images here).
- The plane order is the raw's only while the image urls are the raw's and the raw's snippet orders its files
  as described above. A raw bound with a snippet's own choice of files (`skip`, a suffix) is not followed; the
  whole pack is bound, not a part of it. The `<Path>` of each image ties it to a file, so a box cannot land on
  a plane of another file.
- The grid is what the document states. That the pixel files are of that size is checked by the harness, which
  compares the label's shape with the raw's.
- Only Rectangle shapes, on images of one z and t plane; `TheC` is not read (a label has no channel). The
  ROI's `<Description>` is not read: the class is the Rectangle's `Text` (in this pack 1,857 ROIs repeat it as
  Description and 94 have none).
- `PhysicalSizeX`/`PhysicalSizeY` are not read (this pack states none), so `voxel_size_nm` is `None` even for a
  pack that states them.
- A pack whose images state no `<CLITransferServerPath>` raises; nothing else is used to find a file.
- That X and Y are edges from the image's top left corner is the OME model's reading (a shape's coordinates
  are in pixels of its image). The other reading, pixel centres, would move a box by half a pixel.

## Example

`examples/zenodo-13329153-spheroid-cells-bbox-brightfield.yaml`: the 1,615 crops as the raw
(`tiff-single-plane-glob-i540`) and the 1,951 rectangles as class ids, both `(1615, 146, 136)`.

What was checked, through the harness's `io` and loader:

- `harness smoke`: ok, raw and label `[1615, 146, 136]`; the one warning is that the record gives no dtype for
  the boxes (`label 0: dtype uint32 is not the record's ['unknown']`). The same binding with `boxes: instance`
  passes smoke as well.
- The document, with the real `transfer.xml` and the zip's real listing behind a stand-in `io`: 1,615 images
  pair with the 1,615 files; the whole label, in both modes, equals an independent rasterisation (regular
  expressions, pixel by pixel, smallest box on top), and 300 random regions (single indices, negative indices,
  steps, runs of planes) equal the same part of it. 1,951 rectangles: 4 wholly outside and left out
  (`outside_boxes: 4`), 17 cut at the image's edge (16 spheroids and one dead, by up to 16 pixels), 1,947
  painted (cell 1,685, spheroid 181, compacted 75, dead 6), each ROI's value visible on its plane (8553 to
  10505). 945 planes carry a label; 669 images have no ROIRef and Image:8214 has only a stray box.
- Pixels, on 10 crops read through `tiff-single-plane-glob-i540` and this snippet from the zip: drawn on the
  crops, the boxes frame the spheroid, the cells and the dead object, the cut ones at the crop's border; the
  one-pixel box of Image:8055 (a rectangle of 0.25 x 0.28 pixels) is at the crop's right edge on no object.
- Variants and refusals with a stand-in `io`: a stored and a deflated document, a pack in a folder of a zip
  whose file names are not the ids, plain urls in url order, a directory of plain files, a document without
  namespace, a ROI of two rectangles, a ROI on two images, a pack without ROIs, boxes over the edge, touching
  it from outside and overlapping, and every error named above.
- `harness crop --n 4`, `preview`: four crops from four planes, two placed on annotation; in the two overlays
  looked at the box lies on the object. `harness verify` found the PNGs and boxes in order; its one complaint,
  `crop.json has no licence`, comes from the record excerpt of the issue, which carries no licence field.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
