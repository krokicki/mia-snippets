# aperio-xml-class-regions-svs-i722

Reads the regions of an **Aperio ImageScope annotation XML** file as a semantic label on the full-resolution
pixel grid of the **Aperio SVS** slide they were drawn on. Written for the annotated whole-slide images of the
BACH challenge (`zenodo.org/records/3632035`, `ICIAR2018_BACH_Challenge.zip::.../WSI/A01..A10.{svs,xml}`), where
each region is a lesion and states its class in words.

It is a label reader only. The slide's pixels are read by another snippet (`tiff-tiled-page-http-i139` in the
tested binding); this one never decodes a pixel of the SVS. The catalog's other reader of this XML,
`tiff-aperio-xml-regions-krokicki-57`, fills instance ids (a region's position in its file), does not read the
class a region states, and fails on these slides.

## Binding: `urls: [<slide>.svs, <slide>.xml]`, `params: {classes: [...]}`

Exactly two files, in any order, as plain urls or zip members (a glob url is expanded and must leave two files in
all). Which is which is told by the first bytes (`II`/`MM` = TIFF, `<` = XML), not by the names. Nothing in the
XML names its slide: the binding pairs them (the files of one stem in the tested dataset).

- **The SVS gives the grid.** Only the tags of its first TIFF page are read: `ImageLength` and `ImageWidth` are
  the `yx` shape. A TIFF whose first page's description does not start with `Aperio` is refused.
- **The annotation file** is `<Annotations MicronsPerPixel="..."><Annotation><Regions><Region Type="0"
  NegativeROA="0" Text="..."><Attributes><Attribute Value="..."/></Attributes><Vertices><Vertex X=".." Y=".."/>`.
  The regions of all its `<Annotation>` layers are read.
- **The array** is `yx` `uint8`, access `chunk`. **The id of a pixel is the 1-based position in `classes` of the
  class of the region it lies in**, 0 where it lies in none.
- **Voxel size**: the annotation file's `MicronsPerPixel` times 1000 for `y` and `x`, `None` when it states no
  positive number. The SVS's own `MPP` is not used: in the tested slides it is a nominal `MPP = 0,500000`,
  written with a decimal comma, where the annotation files say `0.466667` and the dataset's paper 0.467 µm.

### The class of a region

ImageScope lets an annotator type a region's description in two places, and the tested files use both:

- the `Text` attribute of the `<Region>` (`Text="Invasive carcinoma"`, nine of the ten tested files), or
- where `Text` is empty, the `Value` of the region's own `<Attributes><Attribute Name="1" Id="0" Value="Benign"/>`
  (`A01.xml`; the column is declared as `<AttributeHeader Id="1" Name="Description">`).

The class name of a region is its `Text` without surrounding white space; where that is empty, the one `Value`
its attributes state; `''` where it states neither. A region that states two different names (a `Text` and
another `Value`, or two `Value`s) is refused.

### `classes`: how it is chosen

`classes` lists the class names in id order. It is required, and nothing but this snippet is needed to choose it:
**run `harness smoke` with any `classes`, or with none, and the error lists what the file has**, in file order,
with the number of regions of each:

```
ValueError: params.classes does not list ['Carcinoma in situ']. https://.../WSI/A01.xml has these class names (a
region's Text, or the Value of its <Attribute> where Text is empty; '' is a region that states neither), with
their numbers of regions: 'Benign' (28), 'Carcinoma in situ' (4), 'Invasive carcinoma' (8). Every name the file
has must be in params.classes, spelled as the file spells it; names of one class go in one entry, as a list
```

- An entry is one name, or **a list of the names that spell one class**. Annotators spell a class differently
  from file to file: the tested dataset has `Carcinoma in situ` and `In situ carcinoma`, `Invasive carcinoma`
  and `Carcinoma invasive`. Names are compared exactly (case included) after surrounding white space is dropped.
- **Every name the file has must be listed**; a region of an unlisted class is never dropped silently. `''`
  can be listed like any name, to give regions without a description a class.
- A listed name that the file does not have is allowed, so **one list serves every file of a dataset** and a
  class keeps its id in all of them. Say in `reasons` where the order comes from.
- **Where regions of two classes overlap, the entry later in `classes` keeps the pixel**, whatever the order of
  the regions in the file. Regions of one class are their union.
- 1 to 255 entries, no name twice.

### How a region is filled

- **A region holds a pixel** when its closed outline (the last vertex joined to the first) winds around the
  pixel's centre, in either direction and any number of times (winding number not 0). For an outline that does
  not cross itself this is its interior.
- **Coordinate frame.** Vertex `X`, `Y` are pixels of the SVS's first page (level 0): x to the right and y down
  from the image corner, an integer coordinate being a pixel corner, so the pixel in row `r` and column `c` is
  tested at `(c + 0.5, r + 0.5)`. `Z` is ignored. See "Tested on" for the checks.
- Outlines are clipped to the grid. A region wholly outside it raises at open: the annotation file was then not
  drawn on this slide's full-resolution level.
- A region with fewer than 3 vertices fills nothing, but its class name must still be listed.

### Cost

- **Open** reads the annotation file whole (the tested files are 80 kB to 1.3 MB, 1,947 to 30,626 vertices) and
  the SVS's header and first-page tags. A plain url or a stored zip member is read by range. **A deflated zip
  member cannot be read by range (`NeedsFetch`), so it is staged whole with `io.fetch`**: all ten tested slides
  are deflated members of 157 to 288 MB, and their first IFD lies near the end of the file (offset 278,824,500
  of 300,001,884 bytes in `A04.svs`), so even a stream of the member would have to be read almost to its end.
  The raw array of the same slide stages the same member, and the harness cache holds it once: after the raw is
  open, the label costs only its XML (9,667 and 92,859 bytes for the two tested files, as the zip stores them).
- **Access `chunk`.** A read fills only the requested rows and columns (a step is honoured without filling what
  it skips), and for each region only the part of them inside the region's bounding box, in bands of at most
  about 4 million pixels. On the tested slides a 256 x 256 read takes about 1 ms (3 ms at most), a 2048 x 2048
  read 1 to 48 ms, the whole slide at a step of 32 takes 0.02 s. No whole plane is ever built unless one is
  asked for.

### Refused, with the reason

- urls that are not exactly one TIFF and one XML file; a TIFF that is not an Aperio SVS; XML that is not
  well-formed, has a DOCTYPE or entity declaration, or whose root is not `<Annotations>`; a `<Region>` outside
  `<Annotations>/<Annotation>/<Regions>`.
- `classes` missing, empty, longer than 255, with a name twice or with an entry that is neither a name nor a
  list of names; a name in the file that `classes` does not list. Both errors list the file's names.
- **A region whose `Type` is not 0 or whose `NegativeROA` is not 0**, with the counts. ImageScope also writes
  rectangles (1), ellipses (2) and regions drawn with the negative pen; none is in the tested files, and what a
  negative region means for the classes (a hole in which class?) is not known from them.
- A vertex without finite numeric `X` and `Y`; a region that states two different class names.

## Known limits

- The fill is the snippet's reading of an outline, not ImageScope's. Winding number not 0 and the even-odd rule
  differ only where an outline crosses itself: at every fourth row and column of the ten tested files they
  differ on 1 pixel of `A02.xml` and on none of the others.
- Whether ImageScope puts an integer vertex on a pixel corner or a pixel centre is not known; the label can be
  half a pixel off.
- The overlap rule (the later entry of `classes` wins) is the binding's to use well. In the tested dataset only
  `A10.xml` has regions of two classes that overlap (in situ regions partly inside the invasive one, 649 pixels
  of the 1/32 ground-truth thumbnail), and the dataset's own mask gives those pixels to the invasive class,
  which is also the later region in the file. So the files do not tell "the later class" from "the later
  region"; with the classes ordered benign, in situ, invasive both give the dataset's mask.
- The label is as coarse as the annotation: lesions are outlined by hand at low zoom (`A04.xml` is one outline
  of 1,947 vertices around 2 x 10^9 pixels, including some glass at the tissue edge), and tissue outside every
  region is 0, which the dataset calls normal but which is also glass and unannotated tissue.
- Layers are not told apart: the regions of every `<Annotation>` are read, and a layer's `Name` is not a class
  (it is empty in all tested files).
- `harness describe` is not needed for any param; `classes` is chosen from the snippet's own error.

## Tested on

`zenodo-3632035-bach-breast-histology` (examples/): `ICIAR2018_BACH_Challenge.zip` (10.4 GB), folder `WSI/`.
`A04.svs` and `A01.svs`, the two slides opened, are Aperio SVS files converted from Leica SCN400 scans (`Aperio
Image Library v12.4.0`, JPEG 2000 in 240 x 240 tiles, 4 pages, `MPP = 0,500000`); each of the ten `ANN.xml` has
one `<Annotation>` layer, `MicronsPerPixel="0.466667"`, all regions `Type="0"`, `NegativeROA="0"`, integer
vertices with `Z="0"`.

Bound, in this order: `A04` (class in `Text`) and `A01` (class in `<Attribute Value>`), each with
`classes: [Benign, [Carcinoma in situ, In situ carcinoma], [Invasive carcinoma, Carcinoma invasive]]`.

| slide | label array | regions by class name | id 0 | id 1 | id 2 | id 3 | labelled |
|---|---|---|---|---|---|---|---|
| `A04` | `yx` 45808 x 64703 `uint8`, 466.667 nm | `Invasive carcinoma` 1 | 984,957,466 | 0 | 0 | 1,978,957,558 | 66.77% |
| `A01` | `yx` 42113 x 62625 `uint8`, 466.667 nm | `Benign` 28, `Carcinoma in situ` 4, `Invasive carcinoma` 8 | 2,103,230,315 | 237,988,445 | 8,176,932 | 287,930,933 | 20.25% |

The pixel counts are of the whole label at full resolution (read in bands of 256 rows, 23 s and 12 s).

**Against the areas ImageScope wrote.** Each `<Region>` carries its `Area` in pixels. Summed per class they are
1,978,959,158 for `A04` (the fill: 1,978,957,558, 0.0001% less) and 237,988,877, 8,177,020 and 287,930,673 for
the three classes of `A01` (the fill: 237,988,445, 8,176,932 and 287,930,933), so the regions are filled whole,
with the right class, and no region is lost.

**Against the dataset's own masks.** `WSI/gt_thumbnails/ANN.png` is the organisers' mask of each slide at 1/32
(red benign, green in situ, blue invasive, black the rest; `A04`'s is 1432 x 2022 for 45808 x 64703). The fill of
all ten annotation files, read at rows and columns 0, 32, 64, ... of a grid 32 times the thumbnail (the two
bound slides have the real grid), with the classes above:

| file | class names in the file (regions) | pixels of the thumbnail that differ | labelled pixels of the thumbnail |
|---|---|---|---|
| `A01` | `Benign` 28, `Carcinoma in situ` 4, `Invasive carcinoma` 8 (all in `<Attribute Value>`) | 362 | 521,855 |
| `A02` | `Carcinoma in situ` 8, `Benign` 6, `Carcinoma invasive` 3 | 168 | 622,126 |
| `A03` | `Carcinoma in situ` 8, `Invasive carcinoma` 2 | 99 | 63,806 |
| `A04` | `Invasive carcinoma` 1 | 123 | 1,932,700 |
| `A05` | `Benign` 10, `Invasive carcinoma` 3, `In situ carcinoma` 2 | 81 | 501,526 |
| `A06` | `Benign` 5, `Invasive carcinoma` 1 | 58 | 578,416 |
| `A07` | `Benign` 6, `Invasive carcinoma` 1 | 51 | 702,845 |
| `A08` | `Invasive carcinoma` 84, `In situ carcinoma` 7, `Benign` 1 | 130 | 92,186 |
| `A09` | `In situ carcinoma` 23, `Invasive carcinoma` 5, `Benign` 1 | 203 | 341,276 |
| `A10` | `In situ carcinoma` 8, `Invasive carcinoma` 1 | 63 | 301,056 |

1,338 of 5,657,792 labelled thumbnail pixels differ (0.02%), every one of them on a boundary between two ids
(of the thumbnail or of the fill), which is what two ways of thinning a mask to 1/32 leave. So the frame (no
mirror, no transpose, no offset of 32 pixels or more), the two places a class is read from, the four spellings
and the ids (1 benign, 2 in situ, 3 invasive, the numbering of the challenge) agree with the organisers' masks
on all ten files. With the overlapping regions of `A10` painted the other way round, 712 pixels differ in place
of 63. Only `A04` and `A01` were opened with their slides; the eight others were filled from their XML alone.

**Against the tissue.** Drawn over the slide thumbnails `WSI/thumbnails/A04_thumb.png` and `A01_thumb.png`
(1/32), the outlines follow the tissue: `A04`'s region is the tumour mass and leaves out the skin and dermis
above it, `A01`'s regions sit on separate lesions. Glass (all three samples at least 215) makes up 5.8% of the
thumbnail pixels under `A04`'s label and 60.3% of those outside it; with the label mirrored in x, in y or in
both it is 10.5%, 9.7% and 9.3% under the label. For `A01`, 2.9% of the pixels labelled invasive are glass, and
22.3%, 15.9% and 24.6% with the mirrors.

**The fill** was compared with an independent point-in-polygon test (Sunday's winding number, edge by edge over
the whole grid) on synthetic regions of three classes: integer and fractional vertices, both drawing directions,
a region inside one of another class, overlapping classes, an outline that crosses itself, a 3,000-vertex outline
with sub-pixel edges, repeated vertices, horizontal edges and regions over the grid's corners. Equal on every
pixel for the whole plane, for 200 random regions (integer indexes, slices with steps 1, 2, 3, 5 and 32 and
negative steps) with bands of 7, 1,000 and 4 million pixels, and whatever the order the regions are given in.

**Through the harness**: `harness smoke` on the example binding passes (shapes above; the label's 256 x 256
patch of `A04`), `harness crop --n 4` makes four crops with their labels (two aimed at an annotation, both all
id 3 in `A01`; two as drawn, both all 0). Smoke fails as described, with the file's names in the error, when
`classes` is left out, misses a name of the file (the error quoted above) or holds a name twice, and when the
urls are two XML files or one file. The urls in the other order open the same array.
