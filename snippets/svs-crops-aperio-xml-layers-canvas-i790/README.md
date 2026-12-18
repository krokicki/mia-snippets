# svs-crops-aperio-xml-layers-canvas-i790

Reads a set of **small Aperio SVS files of differing height and width**, one file per z plane, and, as its label
form, the **Aperio ImageScope annotation XML written for each of them**, painted on the same plane as instance
ids or as the class ids of its layers. Written for MoNuSAC 2020 (`<stem>.svs` with `<stem>.xml`: 209 H&E crops
from 81x113 to 1956x1398 and 1422x2162 pixels, cut from TCGA slides with ImageScope, each nucleus outlined in the
layer of its cell type):

```xml
<Annotations MicronsPerPixel="0.252000">
  <Annotation Id="1" Name="" Type="4" ...>
    <Attributes><Attribute Name="Epithelial" Id="0" Value=""/></Attributes>
    <Regions>
      <Region Id="1" Type="0" NegativeROA="0" ...>
        <Vertices><Vertex X="68" Y="19"/><Vertex X="75" Y="27"/>...</Vertices>
      </Region>
```

`tiff-aperio-xml-regions-krokicki-57` reads this XML layout for images of one size and wants its `layers` param
to name `<Annotation>` Ids that every file has; these files hold 1 to 4 layers with Ids 1 to 7, some empty.
`aperio-xml-class-regions-svs-i722` reads one whole slide with the class in each region's `Text`.

Urls are zip members (`<zip url>::<member>`), plain urls, or globs (`<zip url>::<glob>` over a zip's members,
`<dir url>/::<glob>` over an HTTP directory index; `fnmatch` syntax, `*` also crosses `/`). Each glob stands for
its matches sorted by name; the urls are kept in binding order.

## Image form: `urls: [<SVS files or globs>]`

- **Array.** `zcyx` `uint8`: z is the file (independent images, not depth), c 0..2 the red, green and blue
  samples of the file's **first page**, values as decoded, nothing rescaled. The thumbnail, label and macro pages
  that follow are not read. A file that is not an Aperio SVS (description `Aperio ...`, first page tiled, three
  samples a pixel) raises, saying what its first page is.
- **Placement.** Every plane is `canvas` (or the files' own size where they have one). A file sits unchanged at
  the **top left** of its plane: file pixel (y, x) is plane pixel (y, x). The rest of the plane is 0.
- **Reading.** `access` is `plane`. A file is fetched whole once (`io.fetch`; in MoNuSAC every member is
  deflated, 0.3 to 6.4 MB), and a read decodes only the JPEG 2000 tiles its region meets, keeping the tiles of
  the last file read so that its three `c` planes decode it once. A region that lies on the fill reads no file.
- **Voxel size.** `{y, x}` = the `MPP = ` of the files' descriptions x 1000 nm when every file of the array
  states the same one, else `None`.

**MoNuSAC's `.tif` copies are not read, on purpose.** Each crop also comes as `<stem>.tif` (RGBA, LZW). For all
209 crops that file is the first page of the `.svs` byte for byte with **red and blue exchanged** and a constant
alpha of 255. The SVS holds the colours of H&E (pink stroma, purple nuclei); the TIFF read as RGB shows blue
stroma and brown nuclei. Bind the `.svs`: nothing is lost, and a `.tif` url raises.

## Label form: `urls: [<XML files or globs>]`, `params.images`

- **Planes.** The images `params.images` names, in that order, each with the annotation file of its stem (the
  name without folders and extension). Give `images` the urls of the image array exactly as its binding lists
  them, with the same `canvas`, `skip_larger` and `skip_fitting`: plane k of the label is then the annotation of
  plane k of that array. An image without an annotation file, an annotation file without an image, or two files
  of one stem raise at open.
- **Layers.** The regions of **every `<Annotation>` layer** a file has are read, in document order, whatever the
  layers' `Id` and `Name` (in MoNuSAC the Ids run 1 to 7 and the Names are empty, `Layer 4`, `Lymphocytes`, ...,
  neither tells the class). A layer's class name is the `Name` of its one `<Attributes><Attribute>`.
- **Values without `classes`: instance ids.** `zyx`, `uint16` (`uint32` when a file holds more than 65535
  regions). A region is filled with its **1-based position among the regions of its file**; 0 is background and
  the plane beyond the image. Ids restart in every file. The `Id` attribute is not used.
- **Values with `classes`: class ids.** `zyx`, `uint8`: the 1-based position in `classes` of the class name of
  the region's layer.
- **Filling.** `X` and `Y` are pixels of the image with the origin at the top-left corner of the top-left
  pixel. A pixel is inside a region when its centre (j + 0.5, i + 0.5) is inside the closed outline by the
  even-odd rule (a centre exactly on an edge counts as right of it). A region is painted **only within its own
  image**: vertices beyond it are kept and the region is cut at the image's edges, never reaching the fill. A
  region wholly outside its image, or of fewer than three vertices, fills nothing and keeps its number.
- **Overlaps.** Where regions overlap, **the one whose outline encloses the smaller area is on top** (shoelace
  area; of equals the earlier one), so a nucleus drawn inside or across a larger one is not lost. The order
  depends on the outlines alone: a window of a plane equals the same window of the whole plane. The class id of
  a pixel is the class of the region that holds it in the instance label.
- **Access** is `plane`. `open_array` fetches and parses every annotation file of its planes (MoNuSAC: 10 kB to
  3.3 MB each, 98 MB in all, 7.3 MB as the zip stores them); `read` paints only the rows and columns it is
  asked for and costs no further bytes.
- **Voxel size.** `{y, x}` = `MicronsPerPixel` x 1000 nm when every file of the array states the same positive
  value, else `None`.

## Params, and how each is chosen

No param needs another tool: open's errors state what the files offer.

- **`images`** (label form; list of urls): the raw entry's `urls`, from the binding itself.
- **`canvas`** `[height, width]`: needed where the files differ in size. Open the array without it and the error
  states what the set offers: every size with its number of files or, for more than 12 sizes, the files by the
  squares they fit, each with the params of an array for them and the share of its planes that is image:

  ```
  the files differ in height and width and an array has one shape: set params.canvas [height, width] ... The urls
  stand for 209 files of 197 sizes [height, width]; the canvas that holds them all is [1956, 2162] (11% of it
  image, the rest fill), the smallest file is [90, 98]. To fill less, bind several arrays by size, e.g. by the
  squares the files fit; canvas [250, 254], skip_larger true: 26 file(s) (45% of it image); canvas [512, 512],
  skip_fitting [256, 256], skip_larger true: 68 file(s) (50% of it image); canvas [1024, 1024], skip_fitting
  [512, 512], skip_larger true: 81 file(s) (42% of it image); canvas [1956, 2162], skip_fitting [1024, 1024]:
  34 file(s) (39% of it image)
  ```

- **`skip_larger`** (`true`): leaves the files higher or wider than `canvas` to another array instead of
  raising. **`skip_fitting`** `[height, width]`: leaves out the files that fit that size. Together they bind a
  set as a few arrays by size, each file in exactly one. Any thresholds may be used, not only the ones the error
  proposes; a param that leaves nothing out raises.
- **`classes`** (label form): the class names in id order. Open with any list, e.g. `[x]`, and the error lists
  the names of all the array's files with their numbers of regions and files:

  ```
  params.classes does not list [...]. The 209 annotation files have these class names (the <Attribute Name> of an
  <Annotation> layer that holds regions; '' is a layer that states none): 'Epithelial' (14539 regions in 96
  files), 'Lymphocyte' (15654 regions in 146 files), 'Macrophage' (587 regions in 58 files), 'Neutrophil' (631
  regions in 94 files)
  ```

  An entry is one name or a list of the names that spell one class. Every name of a layer that holds regions
  must be listed; a listed name that no file has is allowed, so arrays of one dataset share a list. The name of
  a layer without regions is not asked for (one MoNuSAC layer without regions is named `Description`).
- **`negative`** (`fill` | `skip`, label form): for regions marked `NegativeROA="1"`. Without it a file holding
  one raises at open and says how many it has. `fill` paints them like any other region; `skip` leaves them out,
  their numbers unused.

## What is refused

- A root element other than `<Annotations>`, XML with a `DOCTYPE` or entity declaration, a `<Region>` outside
  `<Annotations>/<Annotation>/<Regions>`, a `<Vertex>` whose `X` or `Y` is not a number.
- A region whose `Type` is not 0 (ImageScope's rectangles, ellipses, arrows and rulers), with the count per type.
- With `classes`: a layer that holds regions and states several `<Attribute>` names.
- Files of differing sample type; `classes` or `negative` without `images`.

## Known limits

- **Fill.** An array has one shape and these crops have 197, so planes are padded with 0 to the right of and
  below each image, in the raw and the label alike. A crop that crosses an image's edge shows that fill; the
  harness's content filter rejects a crop that is fill only. Arrays by size keep the fill to about half of each
  plane; one array per size would have none but is 197 arrays here.
- **Open reads every image's first-page tags**, because nothing else states a file's size, and an IFD costs its
  whole member where the members are deflated. The first open of MoNuSAC's 209 SVS and 209 XML members is 418
  range requests, 278,935,898 bytes; Google Drive answered each in about 0.75 s, so it took 5 min 44 s. After
  that the dataset cache holds every member and an open costs no bytes.
- Region attributes (`Text`, `Area`, a region's own `<Attributes>`) and `<Plots>` are not read: the class is the
  layer's.
- Even-odd filling leaves the doubly covered part of a self-crossing outline empty.
- Ids are per file. A region that keeps no pixel leaves its number unused.
- Whether ImageScope means an integer vertex as a pixel corner or a pixel centre is not known; the label can be
  half a pixel off (see the darkness check below).
- A crop holds one `c` plane (the harness samples a plane per crop), so a colour image yields single-sample
  crops.
- `negative: skip`, grouped `classes` entries and every refusal above were run on the real files or on the
  errors they raise; `uint32` ids, plain urls and HTTP directory globs were not run. Only tiled first pages are
  read (all 209 are: 240, 128 or 256 pixel tiles).

## Example and what was checked

`examples/grandchallenge-monusac-2020-multiorgan-nuclei.yaml` binds the training zip
(`MoNuSAC_images_and_annotations.zip`, 545,564,883 bytes, 46 patient folders, 209 `.svs` + 209 `.tif` + 209
`.xml`, all deflated) as four image arrays by size, each with an instance and a class label: `zcyx`
26 x 3 x 250 x 254, 68 x 3 x 512 x 512, 81 x 3 x 1024 x 1024 and 34 x 3 x 1956 x 2162.

Checked on the real files, all 209 planes read through the snippet (as one array on canvas [1956, 2162]):

- **Images.** Every plane equals the file's first page decoded directly with tifffile at its top left and is 0
  beyond it; 627 random windows (integer and sliced `c`, steps 1, 2, 3, -1, -2, windows reaching into the fill)
  equal the same windows of the whole plane. All files: 4 pages, first page RGB `uint8`, JPEG 2000 (compression
  33005). Every `.tif` equals its `.svs` with the samples reversed (difference 0 for all 209).
- **Annotations.** 806 layers (196 files with 4, 2 with 3, 5 with 2, 6 with 1), 412 of them empty, each with one
  `<Attribute>`; 31,411 regions, all `Type="0"`, 3 to 406 integer vertices, 2 to 772 regions a file. 25 regions
  in 6 files are marked `NegativeROA="1"`: nucleus-sized outlines (55 to 126 vertices, 150 to 841 pixels) in the
  layers of their cell types, 18 of them the neutrophils of one crop, hence `negative: fill`.
- **Labels.** Every plane's labelled pixels are the union of its regions and nothing lies on the fill; the class
  label equals the class of the instance id at every pixel. 16,374,814 pixels are labelled (Epithelial
  10,360,535, Lymphocyte 3,968,639, Macrophage 1,707,046, Neutrophil 338,594); 32,186 of them (0.2%) lie under
  more than one region. 31,407 regions keep pixels; the 4 that do not lie wholly outside their image. 66
  regions have vertices beyond their image (by up to 120 pixels) and are cut at its edge. 120 random label
  windows (steps 1 to 3) equal the same windows of the whole plane.
- **The fill** was compared with an independent point-in-polygon test (crossing number per pixel centre, edge by
  edge over the whole image) on 12 planes (2,752 regions) and on 300 synthetic outlines (fractional and
  half-integer vertices, self-crossing, horizontal edges, beyond the window): equal on every pixel.
- **Against the tissue.** The mean of 255 - grey is 139.9 inside the regions and 80.3 outside, and lower than
  139.9 with the labels shifted by one pixel in any of the four directions (139.6, 138.9, 139.4, 139.0). The
  preview overlays of `harness crop` lie around the nuclei.
- **The issue's files**, each opened as an array of its own (no canvas needed for one file):
  `TCGA-55-1594-01Z-00-DX1_001` (layers Id 1 to 4; 1024 x 1024, 251 ids, classes 1 and 2),
  `TCGA-B9-A8YI-01Z-00-DX1_4` (one layer of Id 1, `Neutrophil`; 283 x 221, 6 ids, class 4), `..._5` (one layer
  of Id 5, `Macrophage`; 273 x 232, 7 ids, class 3) and the record's sample `TCGA-69-A59K-01Z-00-DX1_001`
  (182 x 177, 9 ids, class 3; 246.8 nm from `MicronsPerPixel`, the record's voxel size).
- **Through the harness**: `harness smoke` on the example passes from an empty cache (the cost above), with the
  warning that the labels' `uint16` and `uint8` are not the record's `unknown`; `harness crop --n 4` makes 4
  crops with both labels (two aimed at an annotation, one draw rejected as fill), and `harness verify` finds
  nothing but the licence that the issue's record block does not carry.

`MicronsPerPixel` is one value per patient folder and 11 values over the set (0.19448 to 0.2527), so the
example's arrays state no voxel size; an array of one folder states its own. 133 of the 209 SVS descriptions
state no `MPP`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
