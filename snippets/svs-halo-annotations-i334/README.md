# svs-halo-annotations-i334

Reads the polygons of a **HALO `.annotations`** XML file as a semantic label on the full-resolution pixel grid
of the **Aperio SVS** slide they belong to. Written for the SEA-AD quantitative neuropathology slides
(`s3://sea-ad-quantitative-neuropathology`), where each slide folder holds `<slide>.svs` and
`<slide>.annotations` with the cortical layers as HALO annotation layers.

It is a label reader only. The slide's pixels are read by another snippet (`wsi-czi-svs-rgb` in the tested
binding); this one never reads a pixel of the SVS. The catalog's other HALO reader, `czi-jxr-mosaic-halo-xml`,
takes its grid from a CZI and refuses a TIFF.

## Binding: `urls: [<slide>.svs, <slide>.annotations]`, `params: {layers: [<name>, ...]}`

Exactly two plain urls, in any order. Which is which is told by the first bytes (`II`/`MM` = TIFF, `<` = XML),
not by the names.

- **The SVS gives the grid.** Only the tags of its first TIFF page are read: `ImageLength` and `ImageWidth` are
  the `yx` shape, and `MPP = <µm per pixel>` of its Aperio description, times 1000, is the voxel size of `y` and
  `x` (`None` when the description has no positive `MPP`). A TIFF whose first page's description does not start
  with `Aperio` is refused: the pixel frame of the vertices was only checked for an SVS.
- **The annotation file** is `<Annotations><Annotation Name="..."><Regions><Region Type="Polygon"
  NegativeROA="0|1"><Vertices><V X=".." Y=".."/>`: named layers, each a list of polygon regions.
- **The array** is `yx` `uint8`. **The id of a pixel is the 1-based position in `layers` of the layer it lies
  in**, 0 when it lies in none of the listed layers.

### `layers`: how it is chosen

`layers` lists the annotation layers to fill, by `Annotation/@Name` exactly as the file spells it. It is
required, and nothing but this snippet is needed to choose it: **run `harness smoke` with any `layers`, or with
none, and the error lists what the file has**, in file order, with the number of regions of each:

```
ValueError: no annotation layer named ['x']: https://.../H20.33.001-A7-AT.annotations has these layers, in file
order: 'Layer1' (2 regions), 'Layer2' (3 regions), 'Layer3' (2 regions), 'Layer5-6' (1 region), 'Layer4' (9
regions). params.layers takes the names as the file spells them
```

- The order of `layers` is the binding's, not the file's: it decides the ids. Give the same class the same
  position in every binding of a dataset. **Names and file order differ between slides** of the tested dataset
  (see "Tested on"): `Layer1 .. Layer5-6` in one file is `LayerI`, `LayerII`, `LAyerIII`, `LAyer IV`,
  `Layer V-VI` in the next, and the file order is not the anatomical order.
- A layer that is not listed is not in the label and is not checked. List the layers that are classes and leave
  out a layer that only marks a region of interest; say which is which in `reasons`.
- Two `Annotation` elements of one name are one layer (their regions together).
- **Where two listed layers overlap, the one later in `layers` is kept.**

### How a layer is filled

- **A region holds a pixel** when its closed outline (the last vertex joined to the first) winds around the
  pixel's centre, in either direction and any number of times (winding number not 0). For an outline that does
  not cross itself this is its interior. Where a hand-drawn outline crosses itself, every loop it makes is
  inside.
- **Holes.** A pixel lies in a layer when more of the layer's positive regions than of its negative
  (`NegativeROA="1"`) regions hold it. So a negative region is a hole in the positive region around it, a
  positive region inside a hole is an island, overlapping positive regions are their union, and a negative
  region outside every positive one changes nothing.
- **Coordinate frame.** Vertex `X`, `Y` are pixels of the SVS's first page (level 0): x to the right and y down
  from the image corner, an integer coordinate being a pixel corner, so the pixel in row `r` and column `c` is
  tested at `(c + 0.5, r + 0.5)`. Neither file states the frame; see "Tested on" for the check. For an SVS that
  is a crop of the scan (`52832x47451 [0,100 51792x47351]` in the tested slide's description), it is the frame
  of the stored image, not of the scan.
- Polygons are clipped to the grid: a region or a part of one outside the slide leaves no pixel.

### Cost

- **Open** reads the SVS's header and first-page tags by range (the harness's 1 MiB blocks; the tile offset
  tables of a 1.2 GB slide are under 1 MB) and the annotation file whole, parsed as a stream: only the vertices
  of the listed layers are kept, as edge arrays. A file that `io.open` cannot read by range (`NeedsFetch`) is
  staged with `io.fetch`. Tested, with an empty cache: 2.5 s and 2,942,986 bytes, two 1 MiB blocks of the 1.2 GB slide and the
  845,834-byte annotation file; reads fetch nothing more.
- **Access `chunk`.** A read fills only the requested rows and columns, and for each region only the part of
  them inside the region's bounding box, in bands of at most 4 million pixels. A 256 x 256 read took 2 ms and a
  2048 x 2048 read 0.17 s on the tested file (22,779 vertices). No whole plane is ever built unless one is
  asked for.

### Refused, with the reason

- urls that are not exactly one TIFF and one XML file; a TIFF that is not an Aperio SVS; XML that is not
  well-formed or whose root is not `<Annotations>`.
- `layers` missing, empty, not a list of distinct strings, or longer than 255: the error lists the file's
  layers. A listed name the file does not have: likewise.
- A listed layer with a region whose `Type` is not `Polygon` (HALO also writes rectangles and ellipses, none of
  which was seen in the tested files) or whose `NegativeROA` is neither 0 nor 1; a vertex without a finite
  numeric `X` and `Y`.
- A region with fewer than 3 vertices fills nothing and is not an error.

## Known limits

- The fill is the snippet's reading of an outline, not HALO's own rasteriser, which is not documented. The
  three plausible rules (winding number not 0, even-odd, and `czi-jxr-mosaic-halo-xml`'s "counted in the
  direction of the whole outline") differ only where an outline crosses itself; of the tested file's 439.7 million
  labelled pixels, even-odd would leave out 1,617 (those an outline goes around twice) and the third rule 5,474
  (loops drawn against the direction of the rest of the outline).
- Whether HALO puts an integer vertex on a pixel corner or a pixel centre is not known; the label can be half a
  pixel off.
- Only `Polygon` regions are read. Other region types of a listed layer are refused, not guessed at.
- The frame was checked on one slide whose annotations are, by all the evidence, a registered copy of outlines
  drawn on another section ("Tested on"), so the check resolves a mirror, a transpose or an offset of some
  hundred pixels, not an offset of tens of pixels.
- The annotation file is held in memory as edges (56 bytes per vertex); a file with many
  millions of vertices in the listed layers opens slowly and takes memory accordingly. The SEA-AD files hold
  about 23,000 vertices.

## Tested on

`aws-sea-ad-quantitative-neuropathology` (examples/): `middle-temporal-gyrus/H20.33.001/H20.33.001-A7-AT/`,
`H20.33.001-A7-AT.svs` (1,249,645,843 bytes; first page 47351 x 51792, RGB JPEG in 240 x 240 tiles,
`MPP = 0.5016`) and `H20.33.001-A7-AT.annotations` (845,834 bytes, CRLF lines): five layers in the file order
`Layer1` (2 regions), `Layer2` (3), `Layer3` (2), `Layer5-6` (1), `Layer4` (9); 17 `Polygon` regions, all
`NegativeROA="0"`, 22,779 integer vertices, 213 to 3,789 per region. Bound with
`layers: [Layer1, Layer2, Layer3, Layer4, Layer5-6]`: `yx` 47351 x 51792 `uint8`, 501.6 nm.

**What the label holds**, at full resolution over the extent of the polygons (x 12077 to 39326, y 12980 to
39093; 711.6 million pixels, filled in 19 s in bands of 128 rows):

| id | layer | pixels of the label | pixels the layer's regions hold |
|---|---|---|---|
| 1 | `Layer1` | 44,229,197 | 44,521,387 |
| 2 | `Layer2` | 55,747,540 | 56,171,250 |
| 3 | `Layer3` | 140,638,063 | 140,876,750 |
| 4 | `Layer4` | 40,133,738 | 40,446,432 |
| 5 | `Layer5-6` | 158,909,022 | 158,909,022 |

439,657,560 pixels are labelled, 17.9% of the slide; everything else is 0, the rest of the section and the
glass alike. The layers are ribbons that meet along hand-drawn lines, and neighbours overlap a little there:
1,267,281 pixels (0.29% of the labelled ones) lie in two layers and none in three (`Layer1`/`Layer2` 292,105,
`Layer2`/`Layer3` 423,710, `Layer3`/`Layer4` 237,667, `Layer4`/`Layer5-6` 312,694, `Layer3`/`Layer5-6` 1,020,
`Layer1`/`Layer3` 85). With the tested order these go to the deeper layer. Slivers between two layers that
neither holds stay 0; they were not counted.

**The fill** was compared with an independent point-in-polygon test (Sunday's winding number, edge by edge over
the whole grid) on synthetic layers: integer and fractional vertices, both drawing directions, a hole, an
island in the hole, an overlapping second region, a hole outside every region, an outline that crosses itself,
a 3,000-vertex outline with sub-pixel edges, regions over the grid's edges, a second `Annotation` of the same
name and an unlisted layer. Equal on every pixel, for the whole plane, for 180 random sub-regions with strides
1, 2, 3, 5 and negative steps, for integer indexes, and with bands of 7, 1,000 and 4 million pixels. On the
real file every band of the full-resolution pass above equals a second fill written in the test script.

**Frame check** against the slide's own 1/16 level (TIFF page 3, 2959 x 3237), with the label read at stride
16. Glass is a pixel whose three samples are all at least 235 (35% of the slide). The measure is the glass
fraction in a 32-pixel rim just outside the label minus that in a 32-pixel rim just inside it: the outside of
`Layer1` is the pial surface, so the rim outside the label holds the glass and the rim inside holds tissue.

| label position | glass outside minus inside, percentage points |
|---|---|
| as the file states | 10.8 (17.6 outside, 6.8 inside) |
| moved 16 px (8 directions) | 9.6 to 11.1 |
| moved 64 px | 6.9 to 11.3 |
| moved 128 px | 3.7 to 11.2 |
| moved 256 px | 2.0 to 10.6 |
| x mirrored, y mirrored, both | 1.5, 5.3, 2.7 |

So the polygons are in the frame of the stored level-0 image with no mirror and no transpose (vertex X reaches
39,326 and Y 39,093, which fit either way, so the extents do not decide it; the mirrors do). The contrast falls
in six of the eight directions and stays level in the two towards smaller x up to 128 px, so an offset of some
tens of pixels is not resolved. Drawn over the 1/16 level, the layers follow the cortical ribbon of the two gyri and
`Layer1` runs along the pial surface, but its outer line is not on the tissue edge everywhere: along the
crown of one gyrus it runs over glass, about 150 px (75 µm) from the tissue by eye.

**The annotations are a copy fitted to each section, not drawn on it.** The annotation files of the same
block's other stains (`H20.33.001-A7-NEUN`, `-GFAP`, `-ASYN`; `-I6` in part) hold the same 17 polygons vertex
for vertex (equal vertex counts per region) at other coordinates: against this slide's, an affine fit leaves
residuals of 63 to 126 px in the median and 271 to 425 px at most, so each file is a non-rigid mapping of one
drawing onto its own section. The label is therefore as good as that mapping, which is what the rim above
shows. Which section the layers were drawn on was not determined.

**Variants seen in those sibling files** (annotation files only; their slides were not bound):

| file | layer names, in file order | regions |
|---|---|---|
| `H20.33.001-A7-AT` | `Layer1`, `Layer2`, `Layer3`, `Layer5-6`, `Layer4` | 17, none negative |
| `H20.33.001-A7-NEUN` | `Layer1`, `Layer2`, `Layer3`, `Layer5-6`, `Layer4` | 17, none negative |
| `H20.33.001-A7-GFAP` | `Layer4`, `Layer5-6`, `Layer3`, `Layer2`, `Layer1` | 17, none negative |
| `H20.33.001-A7-ASYN` | `LAyer IV`, `Layer V-VI`, `LAyerIII`, `LayerII`, `LayerI` | 17, none negative |
| `H20.33.001-A7-I6` | `Layer5-6`, `Layer1`, `Layer2`, `Layer3`, `Layer4` | 18, one negative (a 13 x 24 px polygon in `Layer4`) |

The two with other names or a hole were opened with their own slides (headers only): `-ASYN` with
`layers: [LayerI, LayerII, LAyerIII, LAyer IV, Layer V-VI]` gives 47115 x 49799 with ids 1 to 5 in proportions
like this slide's, and with this slide's names it raises the error that lists its own; in `-I6` (42933 x 51792)
the negative region takes its 72 pixels out of `Layer4` (id 4, or id 1 with `layers: [Layer4]`) and leaves them
0.

`H20.33.001-A7-LFB` and the three other slides of the tested binding (`H20.33.008-A02-NEUN`,
`H20.33.008-A9-ASYN`, `H20.33.008-A12-ASYN`) have no `.annotations` file (404).

A side observation, not used: the HALO analysis mask the record samples
(`analysis_masks/H20.33.001-A7-AT_job77278_analysis.tif`, 23547 x 23423) has exactly the size of the bounding
box of this file's `Layer1` (x 12107 to 35654, y 12980 to 36403), which suggests that each mask covers one
layer's bounding box at the slide's pixel size. The masks were not read.
