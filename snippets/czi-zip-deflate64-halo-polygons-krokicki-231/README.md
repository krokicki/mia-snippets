# czi-zip-deflate64-halo-polygons-krokicki-231

One **scene** of a colour **Zeiss CZI** whole-slide scan that a zip holds as a **Deflate64** member, and the
polygons of the slide's **HALO `.annotations`** file filled on that scene as instance ids. Written for Zenodo
record 7319849 (issue #231): `1BH_dataset.zip` (36.3 GB, every member zip method 9) with 11 H&E slides
`<mouse>/<slide>_HE.czi`, each with `<slide>_HE.annotations` (one polygon per granuloma), and 10 trichrome
slides `<slide>_TRICH.czi` without annotations.

## Raw: `urls` is one `<zip>::<member>.czi`

- **The zip** is opened as a plain url and read by range; it is never staged whole. The snippet reads the central
  directory itself (Zip64 included) and the member's local header.
- **The member** must be Deflate64 (zip method 9) or Deflate (method 8). No library on the allowlist inflates
  Deflate64 and Python's `zipfile` refuses it, so `snippet.py` holds an inflater: the one of
  `tiff-zip-deflate64-imod-lines-krokicki-131`, with a restart point every MiB instead of every 8 MiB and no
  read-ahead on short reads, because a CZI is read tile by tile and not front to back.
- **The CZI** is parsed here (`struct`; no CZI library is on the allowlist): the `ZISRAWFILE` header, the
  `ZISRAWMETADATA` XML (pixel size, scene names), the `ZISRAWDIRECTORY` subblock directory and the
  `ZISRAWSUBBLOCK` segments of the tiles a read touches. Tiles must be **Bgr24**, compressed with **JPEG XR**,
  one channel, one z, one time: what an Axio Scan writes for a brightfield slide. Pyramid subblocks (stored size
  smaller than the extent they cover) and the attachments (label, slide preview) are not read.
- **One scene is one array**: `cyx` `uint8`, `c` = red, green, blue, shape `(3, height, width)` of the box of
  that scene's full-resolution tiles. Each tile is placed at the X and Y start the directory gives it. Nothing
  is registered, blended or resampled; where tiles overlap (10 % in the tested file) the tile with the higher M
  index is read, the order in which libCZI draws them. A pixel no tile covers reads 0.
- **Why scenes and not the whole mosaic.** The file's SizeX x SizeY (33600 x 194560 in the tested slide) is the
  box of all scenes: three tissue sections side by side with unscanned glass between them, and tiles cover
  about 38 % of it. A scene is one section. A set of sections is one binding entry per scene.
- **A scene's box is not all scanned.** The scanner follows the tissue's outline, so the tiles of a scene cover
  part of its box (about 62 % of scene 0 of the tested slide) and the corners read 0, black. Such crops hold nothing;
  the harness's content filter is what drops them.
- **Values are the stored ones.** The codec (`imagecodecs.jpegxr_decode`) returns the 24bppBGR stream's samples
  as red, green, blue. The camera's values are linear: the file's display setting asks viewers for gamma 0.45,
  which is not applied here, so the pixels are darker and more saturated than the slide looks in ZEN.
- `voxel_size_nm` is the XML's `Scaling/Items/Distance` for X and Y (metres -> nm); `None` when it is missing.

### What a read costs (`access: file`)

A Deflate stream has no index, and the subblock directory of the tested files lies behind most of the tiles
(at byte 796,175,360 of 1,033,276,192). So **opening a CZI inflates the member from its start to the end of
its directory**: that many compressed bytes through `io` (counted and cached by the harness) and that much pure
Python inflating, once per job. The raw and the label of one CZI share the parse. While inflating, a restart
point is kept every MiB (stream position plus the 64 KiB a block may copy from: about 64 MB of memory per GB of
CZI). A `read` then inflates each tile it touches from the restart point before it (at most 1 MiB, plus the
tile, about 0.6 MB each here) and decodes it; 256 MB of decoded tiles are kept. A tile stored behind the
directory (320 of the 1,616 of the tested file) costs the member up to that tile the first time it is read.

Measured on `1BH.5/21-0736_1BH.5_3_HE.czi`: opening inflates 796,678,921 B of the CZI from about 768 MB of
the zip, 3.8 minutes of CPU with the compressed bytes at hand (about 3.5 MB of CZI per second); 754 restart
points. With the download, a pass over the whole member took 16.5 minutes here, because zenodo.org answered
most range requests with 429 and the harness waited as told (about 60 MB a minute). A 256 x 256 crop then takes
0.06 to 0.16 s, and the label opens in 0.01 s once the raw has parsed the CZI.

A job's byte cap must hold the member: the largest H&E slide of the record is 4,259,118,580 B compressed.

The zip's CRC-32 of a member is checked only by a pass that inflates it in file order to its end, which a job
that reads scenes 0 or 1 does not make. A damaged stream fails on its Huffman codes or in the JPEG XR decoder.

## Label: `urls` hold one `<zip>::<member>.annotations` and the raw's `<zip>::<member>.czi`

The annotation file (HALO XML: `<Annotations><Annotation Name><Regions><Region Type="Polygon"
NegativeROA><Vertices><V X Y>`) is inflated and parsed at open; it holds coordinates only, so the CZI gives the
scene's grid and pixel size. Result: `yx` `uint16` (`uint32` over 65,535 polygons) on the raw scene's grid.

- **Instance ids.** Each `Polygon` region with `NegativeROA="0"` of the chosen layers is one instance. Its id is
  its 1-based number among those regions in file order, counted over the whole file and not per scene, so an id
  names the same polygon whichever scene is read. 0 is everything else.
- **Fill.** A pixel belongs to a polygon when its centre lies inside the outline (closed from the last vertex to
  the first), vertex coordinates taken as continuous with pixel `i` covering `[i, i + 1)`. Non-zero winding: an
  outline that crosses itself is filled wherever it winds around. Where two polygons overlap the later one in
  the file is read. `NegativeROA="1"` regions are cut out of every polygon (0).
- **Coordinate frame.** Vertex X, Y are pixels of the **canvas of all scenes**: x right and y down from the
  corner of the box of every scene's full-resolution tiles (the file's SizeX x SizeY image), not from the
  scene's own corner. The snippet subtracts the scene's position on that canvas. How this was settled is under
  "Tested on".
- **A scene without polygons is refused**, with the polygons per scene: the dataset's README says that
  generally the first and last sections of a slide were analysed, so a section without polygons was not
  annotated, and an all-zero label would state that it holds no granuloma.
- `access: file`; a read costs no bytes and rasterises only the polygons whose box meets the region.

## Params

- `scene` (raw and label): the scene index, CZI dimension S, counted from 0 as the file's metadata numbers its
  scenes (`ScanRegion0` is 0). Leave it out for a file with one scene. For a file with several the error lists
  them, for example (label form):
  `0 'ScanRegion0': 32520 x 43360 px (y, x) at canvas y 1080, x 0, 567 tiles, 4 annotation polygons; 1
  'ScanRegion1': 31440 x 43360 px (y, x) at canvas y 0, x 77760, 551 tiles, 0 annotation polygons; ...`.
  Choose the scenes that have polygons; a label takes the scene of the raw it pairs with. The list costs the
  open of the CZI (above), and no other tool is needed.
- `layers` (label only): the annotation layer names whose polygons are the instances. Leave it out for a file
  with one layer; for a file with several, or a name the file does not have, the error lists the layers with
  their region counts.

## Limits

- Zip methods other than 8 and 9, encrypted members and plain (non-zip) urls raise: a CZI at a plain url or in
  a stored member is read by range by `wsi-czi-svs-rgb`.
- Other pixel types, tile compressions, several channels, z planes or time points raise, stating what the file
  has. Scenes are told apart by the S dimension only.
- Regions whose `Type` is not `Polygon` (HALO also writes rectangles and ellipses) raise. A polygon with fewer
  than 3 vertices fills nothing.
- Tiles are placed at the directory's integer positions; ZEN's stitching is not reproduced, so a seam can show
  where neighbouring tiles overlap.
- Whether HALO puts an integer vertex on a pixel corner or a pixel centre is not known: the label can be half a
  pixel off, far below what the frame check resolves.
- The labels of the tested record are not exhaustive: by its README only granulomas around a single egg were
  outlined.
- The labels are sparse: the 4 polygons of the tested slide cover 0.61 % of scene 0 (8,574,776 of 1,410,067,200
  pixels). A scene has more pixels than the harness searches whole for an annotation, so a crop holds a polygon
  only when its drawn box meets one: `harness crop --n 4` on the example binding made 4 crops, none on a
  polygon, after 40 draws without one.

## Tested on

`zenodo-7319849-schistosoma-liver-histology-1bh` (examples/): `1BH.5/21-0736_1BH.5_3_HE.czi` (1,033,276,192 B,
996,533,758 B in the zip, Deflate64) and `1BH.5/21-0736_1BH.5_3_HE.annotations` (70,121 B).

**The CZI**: 1,616 full-resolution subblocks of 1600 x 1200, Bgr24, JPEG XR, on a grid of 1440 x 1080 steps, in
three scenes: 0 `ScanRegion0` 32520 x 43360 (567 tiles) at canvas y 1080, x 0; 1 `ScanRegion1` 31440 x 43360
(551) at y 0, x 77760; 2 `ScanRegion2` 28200 x 41920 (498) at y 2160, x 152640. The canvas of all scenes is
33600 x 194560, the XML's SizeY and SizeX; Scaling 219.595 nm. Glass reads (210, 207, 222); among tissue
pixels the darkest tenth (nuclei) is (40, 17, 105) and the brighter part (128 to 150, 67 to 91, 171 to 182):
blue against red is strongest in the nuclei, as haematoxylin makes it, so `c` 0 is red.

**The annotations**: one layer, `Layer 1`, 4 polygons (286 to 619 integer vertices, 255 to 461 um across), all
in scene 0.

**Frame check.** Across the 11 annotation files of the zip, vertex X runs to 201,056 on slides whose scenes
are about 43,000 wide (and to 349,034 on the largest slide), in three groups that match the three scenes, so
the vertices cannot be in a scene's own frame. On the tested slide all four polygons lie in scene 0, where
the canvas frame and the scene's own frame differ by 1080 px in y only; pixels decide between them. For each
polygon, on the raw at 1/8 scale: red minus blue (granulomas are packed with nuclei, so they are bluer than
liver) averaged inside the outline, minus the same in a ring around it (the outline scaled 1.5 times), tissue
pixels only, with the outline shifted over a grid:

| polygon | canvas frame, no shift | shifted 120 px (8 directions) | scene's own frame (1080 px up) | strongest of all shifts |
|---|---|---|---|---|
| 1 | -5.01 | -4.67 to -4.08 | -0.19 | no shift |
| 2 | -4.72 | -4.37 to -2.99 | +0.68 | no shift |
| 3 | -6.65 | -5.96 to -4.68 | +0.09 | no shift |
| 4 | -3.54 | -3.20 to -2.11 | +0.69 | no shift |

(shifts on a 120 px grid within 1440 px in y and x, 625 positions; shifts of 600 px or more give -3.1 to +3.7.
On a 24 px grid within 120 px the strongest contrast is within 24 px of no shift for all four, and differs
from it by less than 0.1: hand-drawn outlines do not resolve less.)

The contrast is strongest at no shift in the canvas frame for every polygon and is gone in the scene's own
frame. Seen at 1/8 scale, the canvas-frame outline of polygon 1 follows the edge of a granuloma with the egg
at its centre; in the scene frame it cuts through it.

**Reads.** Eight 256 x 256 crops of scene 0 read through the harness `io` (restart points, range reads of the
zip) equal the same crops read from the member inflated to a local file in one pass, whose size and CRC-32 the
zip's directory confirmed. `harness smoke` on the example binding: ok.

**Inflater and fill on synthetic input**: Deflate zips (zlib levels 0, 1, 6, 9: stored, fixed and dynamic
blocks) of 14 MB of mixed random and repetitive data, 60 random ranges each and the whole member, byte for byte;
the polygon fill against a plain winding-number point-in-polygon test on 200 random polygons (integer and
fractional vertices, self-crossing included), equal on every pixel, also for sub-windows.
