# asap-xml-class-polygons-svs-i1239

Reads the polygons of an **ASAP annotation XML** file (the annotation format of the ASAP slide viewer,
`computationalpathologygroup.github.io/ASAP`) as a semantic label on the full-resolution pixel grid of the
**Aperio SVS** slide they were drawn on. Written for the gastric biopsy slides of Harvard Dataverse
`doi:10.7910/DVN/NVUCW8` (`images/{URK,HUN}/<slide>.svs` + `<slide>.xml`), where a pathologist outlined the
glandular tissue of each biopsy and, inside it, the regions of intestinal metaplasia, and named each outline.

It is a label reader only. The slide's pixels are read by another snippet (`wsi-czi-svs-rgb` in the tested
binding); this one never decodes a pixel of the SVS. The catalog's reader of Aperio ImageScope XML,
`aperio-xml-class-regions-svs-i722`, refuses an ASAP file (another root element, another layout), and this
snippet refuses an ImageScope file.

## Binding: `urls: [<slide>.svs, <slide>.xml]`, `params: {classes: [...]}`

Exactly two files, in any order, as plain urls or zip members (a glob url is expanded and must leave two files in
all). Which is which is told by the first bytes (`II`/`MM` = TIFF, `<` = XML), not by the names. Nothing in the
XML names its slide: the binding pairs them (the files of one stem in the tested dataset).

- **The SVS gives the grid.** Only the tags of its first TIFF page are read: `ImageLength` and `ImageWidth` are
  the `yx` shape. A TIFF whose first page's description does not start with `Aperio` is refused.
- **The annotation file** is

  ```xml
  <ASAP_Annotations>
    <Annotations>
      <Annotation Name="IM" Type="Polygon" PartOfGroup="None" Color="#F4FA58">
        <Coordinates>
          <Coordinate Order="0" X="2064.97754" Y="3930.27588" />
          ...
    </Annotations>
    <AnnotationGroups />
  </ASAP_Annotations>
  ```

  Every `<Annotation>` under `<Annotations>` is read, its coordinates in the order their `Order` gives.
- **The array** is `yx` `uint8`, access `chunk`. **The id of a pixel is the 1-based position in `classes` of the
  class of the polygon it lies in**, 0 where it lies in none.
- **Voxel size**: an ASAP file states none, so it is the slide's: the `MPP` of the first page's Aperio
  description times 1000 for `y` and `x` (`|MPP = 0.265018|` gives 265.018 nm), the number `wsi-czi-svs-rgb`
  reports for the same slide. `None` when the description states no `MPP` or writes it another way (a decimal
  comma).

### The class of a polygon

The class name of a polygon is the `Name` attribute of its `<Annotation>`, without surrounding white space; `''`
where it has none. In the tested dataset the names are the classes: `1` to `5` are the glandular regions of the
five biopsies of a case, by stomach site (1 lesser curvature of the antrum, 2 greater curvature of the antrum,
3 incisura angularis, 4 lesser curvature of the body, 5 greater curvature of the body), and `IM` marks the
regions annotated as intestinal metaplasia (the dataset's description on Dataverse).

ASAP can also sort annotations into groups (`PartOfGroup`, declared under `<AnnotationGroups>`), and other
datasets state the class there and leave `Name` as `Annotation 0`, `Annotation 1`. The tested files have no
group (`PartOfGroup="None"` throughout, `<AnnotationGroups />` empty), so **a file with an annotation in a group
is refused**, with the groups and names it has: this snippet does not guess which of the two is the class.

### `classes`: how it is chosen

`classes` lists the class names in id order. It is required, and nothing but this snippet is needed to choose it:
**run `harness smoke` with any `classes`, or with none, and the error lists what the file has**, in file order,
with the number of polygons of each:

```
ValueError: params.classes does not list ['1', '2', '3', '4', '5']. https://dataverse.harvard.edu/api/access/
datafile/11800015 has these class names (the Name of an <Annotation>; '' is one without a name), with their
numbers of polygons: '1' (1), '2' (1), '3' (1), 'IM' (5), '4' (2), '5' (1). Every name the file has must be in
params.classes, spelled as the file spells it; names of one class go in one entry, as a list
```

- An entry is one name, or **a list of the names that make one class**: `[1, 2, 3, 4, 5, IM]` gives six ids,
  `[[1, 2, 3, 4, 5], IM]` gives 1 = any numbered region and 2 = `IM`. Names are compared exactly (case
  included) after surrounding white space is dropped.
- **A whole number is a name.** YAML reads an unquoted `1` as a number; it names the polygons called `1`, as
  `"1"` does. (`01` and `1` are different names.)
- **Every name the file has must be listed**; a polygon of an unlisted class is never dropped silently. `''`
  can be listed like any name.
- A listed name that the file does not have is allowed, so **one list serves every file of a dataset** and a
  class keeps its id in all of them. What the ids mean is not in the files: say in `reasons` where it comes
  from.
- **Where polygons of two classes overlap, the entry later in `classes` keeps the pixel**, whatever the order of
  the polygons in the file. Polygons of one class are their union. A class drawn inside another (here `IM`
  inside a numbered region) is therefore listed after it.
- 1 to 255 entries, no name twice.

### How a polygon is filled

- **A polygon holds a pixel** when its closed outline (the last coordinate joined to the first) winds around the
  pixel's centre, in either direction and any number of times (winding number not 0). For an outline that does
  not cross itself this is its interior.
- **Coordinate frame.** `X`, `Y` are pixels of the SVS's first page (level 0): x to the right and y down from
  the image corner, an integer coordinate being a pixel corner, so the pixel in row `r` and column `c` is tested
  at `(c + 0.5, r + 0.5)`. See "Tested on" for the checks.
- Outlines are clipped to the grid. A polygon wholly outside it raises at open: the annotation file was then not
  drawn on this slide's full-resolution level.
- A polygon with fewer than 3 coordinates fills nothing, but its name must still be listed.

### Cost

- **Open** reads the annotation file whole (5 kB to 223 kB in the tested dataset, 81 to 3,410 coordinates) and
  the SVS's header and first-page tags by range; a file that cannot be read by range (`NeedsFetch`: a deflated
  zip member) is staged whole. The raw array of the same slide reads the same header, and the harness cache
  holds it once.
- **Access `chunk`.** A read fills only the requested rows and columns (a step is honoured without filling what
  it skips), and for each polygon only the part of them inside the polygon's bounding box, in bands of at most
  about 4 million pixels. On the tested slide a 256 x 256 read takes 0.06 ms (0.8 ms at most), a 2048 x 2048
  read 0.6 ms (100 ms at most), the whole slide at a step of 32 takes 2 ms. No whole plane is ever built unless
  one is asked for.

### Refused, with the reason

- urls that are not exactly one TIFF and one XML file; a TIFF that is not an Aperio SVS; XML that is not
  well-formed, has a DOCTYPE or entity declaration, or whose root is not `<ASAP_Annotations>`; an `<Annotation>`
  outside `<ASAP_Annotations>/<Annotations>`.
- `classes` missing, empty, longer than 255, with a name twice or with an entry that is neither a name nor a
  list of names; a name in the file that `classes` does not list. Both errors list the file's names.
- **An annotation whose `Type` is not `Polygon`**, with the counts. ASAP also writes `Dot`, `PointSet`, `Spline`,
  `Rectangle` and measurements; none is in the tested files, and what a point or a curve means for the classes
  is not known from them.
- **An annotation in a group** (`PartOfGroup` other than `None`), with the groups and names (above).
- A coordinate without finite numeric `X` and `Y`, or whose `Order` is missing, not a whole number or repeated
  within its annotation.

## Known limits

- The fill is the snippet's reading of an outline, not ASAP's. Winding number not 0 and the even-odd rule
  differ only where an outline crosses itself.
- Whether an integer coordinate is a pixel corner or a pixel centre is not decided by the files; the label can
  be half a pixel off. The outlines are drawn by hand with a coordinate every 100 to 200 pixels, so this is far
  below what they resolve.
- The label is as coarse as the annotation. The numbered outlines follow the mucosa of each biopsy loosely and
  take in some glass at its edge (17.9% of the labelled pixels of the tested slide); the dataset says of the
  `IM` regions that they "contain not only glands with intestinal metaplasia but also a non-negligible amount
  of stroma and surrounding tissues". 0 is everything outside the outlines: glass, and the tissue that was not
  outlined (the submucosa and muscle of each biopsy: 30% of the tissue pixels of the tested slide).
- An `IM` outline may pass its numbered region's outline a little (0.2% of the `IM` pixels of the tested slide
  lie in no numbered region); those pixels are `IM` all the same.
- With the six names as six ids, a pixel of `IM` does not say which numbered region it lies in.
- The overlap rule (the later entry of `classes` wins) is the binding's to use well.
- 165 of the dataset's 261 annotation files were read while this was written (below); the 96 others were not.
- `harness describe` is not needed for any param; `classes` is chosen from the snippet's own error.

## Tested on

`harvard-dvn-nvucw8-gastric-intestinal-metaplasia-wsi` (examples/): slide `images/URK/U140.svs` (117 MB) and
`U140.xml` (57,750 bytes, 11 polygons, 941 coordinates). The SVS is `Aperio Image Library v12.4.7`, page 0
29416 x 41740 x 3 uint8 in 256 x 256 JPEG 2000 tiles, `AppMag = 40`, `MPP = 0.265018`; its description says it
is a cut of a larger scan (`41740x127313 [0,64780 41740x29416]`), and the annotation's coordinates are in the
frame of the cut, the file's own first page.

Bound with `classes: [1, 2, 3, 4, 5, IM]`: the label is `yx` 29416 x 41740 `uint8`, 265.018 nm, access `chunk`.

| id | name | polygons | pixels at full resolution | sum of the polygons' areas |
|---|---|---|---|---|
| 0 | | | 1,112,761,504 | |
| 1 | `1` | 1 | 24,467,951 | 24,468,538 |
| 2 | `2` | 1 | 28,820,456 | 28,819,737 |
| 3 | `3` | 1 | 18,140,539 (19,534,155 before `IM` is painted) | 19,534,289 |
| 4 | `4` | 2 | 17,650,443 (30,154,140 before `IM` is painted) | 30,154,150 |
| 5 | `5` | 1 | 12,053,137 | 12,053,063 |
| 6 | `IM` | 5 | 13,929,810 | 13,929,839 |

9.37% of the slide is labelled (the whole label read in bands of 512 rows, 9 s). **Each name's filled union
equals the sum of its polygons' areas** (shoelace formula) to within 0.003%, so every polygon is filled whole and
the polygons of one name do not overlap. Of the `IM` pixels, 10.0% lie in region 3, 89.8% in region 4 and 0.2% in
no numbered region.

**Against the slide.** The SVS holds its own reduced pages; page 3 is the slide at 1/16 (1838 x 2608). With the
label read at every 16th row and column, 17.9% of the labelled pixels are glass (all three samples at least 215)
and 96.4% of the unlabelled ones. With the label mirrored in x, in y or in both, 83.2%, 64.4% and 73.2% of the
labelled pixels are glass; shifted by 64 or 128 pixels along either axis, 17.6% to 21.0%. Drawn over that page,
outlines `1`, `2` and `3` follow the mucosa of the three biopsies of the top row from left to right and `4` and
`5` those of the bottom row, and the five `IM` outlines lie inside biopsies 3 and 4. So the frame is the first
page's (no mirror, no transpose, no offset of the cut), and the names are the biopsies in the order the dataset
documents.

**The dataset's other annotation files.** 165 of the 261 were read through the snippet's parser (all 112 of
`images/HUN`, `U001` to `U054` of `images/URK`, and `U140`): every one has the root `<ASAP_Annotations>`, only
`Type="Polygon"` and `PartOfGroup="None"` (1,893 polygons), coordinates numbered `0..n-1` in file order, at
least 3 per polygon, and no name but `1`, `2`, `3`, `4`, `5` and `IM`; 98 of them have no `IM` polygon. So
`[1, 2, 3, 4, 5, IM]` binds them unchanged. Only `U140` was opened with its slide. The other 96 files were not
read: the host answered 403 for some minutes after 164 files had been requested in a row, and the survey was
stopped there.

**The fill** was compared with an independent point-in-polygon test (Sunday's winding number, edge by edge over
the whole grid) on synthetic polygons of six classes: integer and fractional coordinates, both drawing
directions, a polygon inside one of another class, overlapping classes, an outline that crosses itself, a
3,000-coordinate outline with sub-pixel edges, repeated coordinates, edges through pixel centres and polygons
over the grid's corners. Equal on every pixel for the whole plane, for 200 random regions (integer indexes,
slices with steps 1, 2, 3, 5 and 32 and negative steps) with bands of 7, 1,000 and 4 million pixels, and
whatever the order the polygons are given in. The same file with its `<Coordinate>` elements shuffled reads the
same (they are taken by `Order`), and so do the urls in the other order.

**Through the harness**: `harness smoke` on the example binding passes (raw `[3, 29416, 41740]`, label
`[29416, 41740]`; its one warning is that the record gives the label's dtype as `unknown`), and `harness crop
--n 4` makes four crops with their labels, two aimed at an annotation. Smoke fails as described, with the file's
names in the error, when `classes` is left out, misses a name of the file (the error quoted above, from the
draft's `classes: [IM]`) or holds a name twice.
