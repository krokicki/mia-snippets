# tiff-aperio-xml-regions-krokicki-57

Reads a set of **TIFF images**, one file per z plane, and, as its label form, the **Aperio ImageScope annotation
XML written for each of them**, filled on that image's grid as instance ids. Written for MoNuSeg
(`<TCGA id>.tif` with `<TCGA id>.xml`, 1000×1000 H&E patches with one outline per nucleus):

```xml
<Annotations MicronsPerPixel="0.252500">
  <Annotation Id="1" Name="" Type="4" ...>
    <Regions>
      <Region Id="1" Type="0" NegativeROA="0" Area="863.0" ...>
        <Vertices><Vertex X="68" Y="19"/><Vertex X="75" Y="27"/>...</Vertices>
      </Region>
```

`jpeg-png-cvat-xml-polygons-i239` and `tiff-jpeg-voc-zip-glob` read other XML layouts and refuse this root
element. `image-tiles-glob-krokicki-9` reads the single-page TIFFs but not the seven Aperio files of MoNuSeg's
training zip (below).

Urls are zip members (`<zip url>::<member>`), plain URLs, or globs (`<zip url>::<glob>` over a zip's members,
`<dir url>/::<glob>` over an HTTP directory index; `fnmatch` syntax, `*` also crosses `/`). Each glob stands for
its matches sorted by name; the urls are kept in binding order.

## Image form: `urls: [<TIFFs or globs>]`, no params

- **Array.** `zcyx` for colour files (the samples of an RGB TIFF are `c` 0..2 = R, G, B), `zyx` for grey ones;
  z is the file, also when there is only one. Values and dtype are the file's own, nothing is rescaled.
- **Which page.** A file is one page of `YX`, `YXS` or `SYX` samples, or an **Aperio file** (its first page
  is tiled and that page's description tag starts with `Aperio`): a region extracted with ImageScope, whose first page is the
  image and whose other pages are its thumbnail, label and macro. The first page is read and the others are
  not. Any other file with more than one page raises.
- **One shape and dtype per array.** `open_array` reads the first file's header only. A file whose shape or
  dtype differs from the first raises when it is read, naming the file.
- **Access** is `plane`: a region costs its whole file. A stored member or a plain file is read by range; a
  deflated member is staged whole with `io.fetch`, once per dataset cache. The last decoded file is kept, so
  the three `c` planes of one image decode it once.
- **Voxel size** is `None`: the resolution tags of these TIFFs are a print size (72 dpi in MoNuSeg's test files).

## Label form: `urls: [<XML files or globs>]`, `params.images`

- **Planes.** The images `params.images` names, in that order, each with the annotation file of its stem (the
  name without folders and extension: `Tissue Images/TCGA-18-5592-01Z-00-DX1.tif` and
  `Annotations/TCGA-18-5592-01Z-00-DX1.xml`). Give `images` the urls of the image array exactly as its binding
  lists them, and plane k of the label is the annotation of plane k of that array. An image without an
  annotation file, an annotation file without an image, or two files of one stem raise at open.
- **Grid.** The XML states no image size. Each plane is on the grid of its own TIFF, whose height and width
  are read from that TIFF's header (no pixel is decoded): the first at open, the others when their plane is
  read. All images must have the first one's height and width.
- **Values.** `zyx`, `uint16` (`uint32` when a file holds more than 65535 regions). A region is filled with its
  **1-based position among the regions of its file**, in document order; 0 is background. Ids restart in every
  file. The `Id` attribute is not used: in MoNuSeg it is unique but not consecutive.
- **Filling.** `X` and `Y` are pixels of the image with the origin at the top-left corner of the top-left
  pixel, so pixel (row i, column j) covers x in [j, j+1) and y in [i, i+1). A pixel is inside a region when its
  centre (j + 0.5, i + 0.5) is inside the closed outline, by the even-odd rule; the outline is closed from its
  last vertex to its first. Vertices outside the image are kept and the region is cut at the image's edges.
  A region of fewer than three vertices (a stray click) fills nothing and keeps its number.
- **Overlaps.** Where regions overlap, the **earlier one keeps the pixel**. This is the rule of the dataset's
  own conversion script (`he_to_binary_mask_final.m`: `mask = mask + zz * (1 - min(1, mask)) .* polygon` over
  the regions in document order), and it makes a window of a plane equal to the same window of the whole plane.
- **Access** is `plane`. `open_array` fetches and parses every XML (they are small: 0.8 to 2.1 MB each,
  about a tenth of that deflated); `read` paints only the rows and columns it is asked for, from the regions
  whose bounding boxes reach them, and costs no further bytes beyond the plane's TIFF header.
- **Voxel size.** `{y, x}` = `MicronsPerPixel` × 1000 nm when every file of the array states the same positive
  value, else `None`: an array has one voxel size. MoNuSeg's files differ (see below), so its arrays state none.

## Params (label form only)

- `images` (list of urls; what makes the array a label): see Planes. Chosen from the binding itself: the raw
  entry's `urls`.
- `negative` (`fill` | `skip`): for regions marked `NegativeROA="1"`. Without it a file holding one raises at
  open and says how many it has, so the choice is made knowingly. `fill` paints them as objects like any other
  region; `skip` leaves them out, their numbers unused. ImageScope means a negative region as an area excluded
  from analysis; in MoNuSeg's training files they are nuclei drawn with the negative pen (below), so `fill`.
- `layers` (list of `<Annotation>` Ids): needed only when more than one layer of a file holds regions. Open
  then fails and lists each layer's Id, Name and number of regions; the regions of the named layers are
  numbered through in document order. A layer without regions needs no param.

None of them needs `harness describe`: the errors name what the files offer.

## What is refused

- A root element other than `<Annotations>`, XML with a `DOCTYPE` or entity declaration, a `<Region>` outside
  `<Annotations>/<Annotation>/<Regions>`, a `<Vertex>` whose `X` or `Y` is not a number.
- A region whose `Type` is not 0 (ImageScope's rectangles, ellipses, arrows and rulers): open raises with the
  count per type, so no annotation is left out silently.

## Known limits

- Region attributes (`Text`, `Area`, `Length`, `Zoom`, ...), `<Attribute>` elements and `<Plots>` are not read,
  so a file whose layers stand for classes gives instance ids only, per chosen layers.
- Even-odd filling leaves the doubly covered part of a self-crossing outline empty.
- Ids are per file. A crop shows the ids of its own plane only, so this is no limit for the harness, but two
  planes' id 1 are different objects. A region that keeps no pixel (fewer than three vertices, smaller than a
  pixel centre, or wholly under earlier regions) leaves its number unused.
- The label form reads each image's header to size its plane. For a deflated zip member that stages the whole
  member; in a binding that also binds the images as raw it is a cache hit.
- Each image is read whole into memory. This is for image tiles: a whole slide (an `.svs` with pyramid levels)
  would be decoded at once, and its annotation painted per requested window but parsed whole.
- The outlines differ from the masks of the dataset's MATLAB script by half a pixel: `poly2mask` takes `X`, `Y`
  as 1-based pixel centres, which puts every outline half a pixel up and left of where it is painted here. On
  the real files the outlines painted as here cover darker pixels than when shifted by any of ±0.5 or ±1 pixel
  in x or y (both zips), so the corner origin is kept.
- A crop holds one `c` plane (the harness samples a plane per crop), so a colour image yields single-sample
  crops.
- Layers (`layers`), `negative: skip`, plain URLs, stored zip members and every refusal were run on synthetic
  files over a local range server only. `uint32` ids (a file of more than 65535 regions) were not run.

## Example

`examples/monuseg-2018-multiorgan-nuclei-he.yaml` binds MoNuSeg's test zip (`MoNuSegTestData.zip`, 14 pairs of
`<TCGA id>.tif` and `<TCGA id>.xml` in one folder, all members deflated): raw `zcyx` 14 × 3 × 1000 × 1000 `uint8`,
label `zyx` 14 × 1000 × 1000 `uint16`.

Checked on the real files, every plane read through the snippet:

- the 14 TIFFs are single-page RGB, PackBits, 1000×1000; each plane equals the file decoded directly;
- every XML has one `<Annotation>` layer of Type 0 regions with `NegativeROA="0"`: 6,697 regions (249 in
  `TCGA-HT-8564-01Z-00-DX1`, 575 in `TCGA-2Z-A9J9-01A-01-TS1`), each of 18 vertices or more. Every plane holds
  exactly the ids 1..n of its n regions;
- 16 regions have vertices up to one pixel outside the image (X or Y of -1 or 1001) and are cut at its edge;
- outlines of touching nuclei cross in 6,667 pixels (0.24% of the 2.76 M labelled pixels, 292 regions); no
  region loses all its pixels;
- the regions lie on the stained nuclei: the mean of 255 − grey is 180 inside them and 99 outside;
- `MicronsPerPixel` is 0.2457 to 0.2527 over the files (eight values), so the array states no voxel size;
- `harness smoke` fetches 5.2 MB (the 14 XMLs and the first TIFF); reading everything costs 42 MB.

**The training zip** (`MoNuSeg 2018 Training Data.zip`, linked from the record's Data page; 37
`Tissue Images/<id>.tif` with 37 `Annotations/<id>.xml`) is not in the example, because the record gives no URL
for it. It was read whole through the snippet with the binding below, and smoke passes
(raw `[37, 3, 1000, 1000]`, label `[37, 1000, 1000]`):

```yaml
raw:
- snippet: tiff-aperio-xml-regions-krokicki-57
  urls: ["<training zip url>::MoNuSeg 2018 Training Data/Tissue Images/*.tif"]
  params: {}
labels:
- snippet: tiff-aperio-xml-regions-krokicki-57
  urls: ["<training zip url>::MoNuSeg 2018 Training Data/Annotations/*.xml"]
  params:
    images: ["<training zip url>::MoNuSeg 2018 Training Data/Tissue Images/*.tif"]
    negative: fill
```

What its files hold that the test zip's do not:

- the zip also has `__MACOSX/.../._<id>.xml` and `._<id>.tif` members (AppleDouble files, not XML or TIFF). The
  globs above start at `MoNuSeg 2018 Training Data/` and so leave them out; a glob beginning with `*` would
  match them, and they then fail to pair or to parse;
- 7 of the 37 TIFFs are Aperio files of four pages (the 1000×1000 image, a 768×768 thumbnail, the slide's label
  and macro); the other 30 are single-page (LZW). All 37 are read as 1000×1000 RGB;
- 21 regions in two files (`TCGA-XS-A8TJ-01Z-00-DX1` 20, `TCGA-HE-7129-01Z-00-DX1` 1) are marked
  `NegativeROA="1"`. Each is a nucleus-sized outline (69 to 240 pixels) on pixels as dark as the other nuclei
  and overlaps no other region, and the dataset's script fills them: hence `negative: fill`;
- 5 regions in four files have two vertices and fill nothing; 3 more are too small to hold a pixel centre. The
  other 24,132 of the 24,140 regions keep pixels, none is wholly under earlier ones (overlaps: 88,300 pixels,
  1% of the labelled pixels);
- `TCGA-HE-7129-01Z-00-DX1` has a second `<Annotation>` layer without regions, which needs no `layers`;
- `MicronsPerPixel` is absent or 0 in 4 files, 0.5005 in 3 and 0.2456 to 0.2527 in the rest.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
