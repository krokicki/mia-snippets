# czi-zip-deflate64-scene-halo-polygons-krokicki-232

One scene of a colour **Zeiss CZI** whole-slide mosaic that a zip holds as a **Deflate64** member, and the
polygons of a **HALO `.annotations`** member of the same zip filled onto that scene's grid. Written for Zenodo
record 7504288 (issue #232): 21 Axio Scan.Z1 slides of mouse liver (H&E and Masson's trichrome, three sections
per slide) and 11 HALO files of granuloma outlines, all Deflate64 members of one 44.2 GB zip.

## Raw: `urls` is one `<zip>::<member>.czi`

- **The zip** is opened as a plain url and read by range; it is never staged. The snippet reads the central
  directory itself (Zip64 included) and the member's local header.
- **The member** must be Deflate64 (zip method 9) or Deflate (method 8). No library on the allowlist inflates
  Deflate64 and Python's `zipfile` refuses it, so `snippet.py` holds an inflater (the one of
  `tiff-zip-deflate64-imod-lines-krokicki-131`: stored, fixed and dynamic blocks; for Deflate64 the 64 KiB
  window, length code 285 with 16 extra bits and distance codes 30 and 31).
- **The CZI** (ZISRAW) is parsed here from the inflated bytes: the `ZISRAWFILE` header, the `ZISRAWMETADATA` XML
  for the pixel size, the `ZISRAWDIRECTORY` subblock directory, and the `ZISRAWSUBBLOCK` segments of the tiles a
  read touches. Tiles must be Bgr24, compressed with JPEG XR (what an Axio Scan writes for brightfield).
- **What is read.** Every full-resolution subblock (tile) of one scene, placed on one canvas at the X and Y
  start the subblock directory gives it, minus the smallest X and Y start of that scene's tiles. `shape` is
  `(3, height, width)` of the scene's bounding box, `cyx` `uint8`. Pyramid subblocks (stored size smaller than
  the extent they cover) are skipped. Nothing is registered, blended or resampled; where tiles overlap, the tile
  with the higher M (mosaic) index is returned, and a pixel no tile covers reads 0.
- **Sample order.** The file's pixel type is Bgr24; `imagecodecs.jpegxr_decode` returns the samples as red,
  green, blue, and that order is `c`. On the tested slide hematoxylin nuclei read blue-violet, the lumen white
  and pigment brown.
- **Voxel size.** `Metadata/Scaling/Items/Distance[@Id=X|Y]/Value`, which CZI states in metres, times 1e9;
  `None` when the file has no such element.

## Label: `urls` hold one `<zip>::<member>.annotations` and the raw's `<zip>::<member>.czi`

The HALO XML (`<Annotations><Annotation Name><Regions><Region Type="Polygon" NegativeROA><Vertices><V X Y>`) is
inflated and parsed at open (a few KB to MB); the CZI's directory gives the grid, so the label is `yx` with its
raw's height, width and voxel size. No CZI pixel is read for a label.

- **Fill.** A pixel belongs to a polygon when the polygon encloses its centre (column + 0.5, row + 0.5; non-zero
  winding, the outline closed from its last vertex to its first). Polygons are filled in file order, so where
  two overlap the later one is read. A `NegativeROA="1"` polygon is a hole: every pixel it encloses reads 0.
- **Coordinate frame.** Vertex X, Y are pixels of the **mosaic of all scenes**: x right and y down from the
  smallest X and Y start of any full-resolution tile of the file, whichever scene it belongs to. The snippet
  moves them onto the chosen scene's canvas by the scene's position in that mosaic. This was settled on the
  tested slide, where the three frames one could think of differ by tens of thousands of pixels: as mosaic
  coordinates both polygons lie inside scene 2 and each follows the border of a granuloma (a dense inflammatory
  infiltrate, in one of them plainly around a schistosome egg) in the H&E pixels; as the file's own tile coordinates (its corner is at x -218880, y 10800) or as coordinates of a
  single scene they lie outside every scene.
- **Ids.** `uint8` (`uint32` when an id passes 255). With `ids: region` (default) each polygon has its own id,
  counted from 1 in file order over the chosen layers and over the whole file, so an id does not depend on the
  scene. With `ids: layer` a polygon has the 1-based position of its layer in `layers`.
- A label on a scene in which no polygon lies is refused, and the error counts the polygons per scene.

## Params

No param needs anything but this snippet's own errors to be chosen.

- `scene` (int): one scan region of the slide (the S index of the subblock directory). A file with one scene
  needs none. For a file with several, leave it out once: the error lists the scenes with their tile count, size
  and position in the mosaic. A label takes the scene of the raw it pairs with; to find the scenes that hold
  polygons, open the label with any scene: if that one has none, the error counts the polygons of each.
- `layers` (list, label only): the annotation layer names to fill. Default: every layer of the file. A name the
  file does not have is an error that lists its layers and their polygon counts. Leave out a layer that is not
  a class (HALO files often carry an "analysed area" layer).
- `ids` (label only): `region` (default; `segmentation_type: instance`) or `layer` (`semantic`), see above.

## What a read costs

A Deflate stream has no index, and a CZI keeps its subblock directory **after** its tiles. So opening a CZI
member inflates it from its start to the directory, once per job: the member's compressed bytes are fetched
(they count against the job's byte cap; a member larger than the cap cannot be opened) and inflated in pure
Python. While doing so the inflater keeps a restart point every 4 MiB of inflated data (the stream position and
the 64 KiB a block may copy from). After that, `access` is `chunk`: a tile read restarts at most 4 MiB before
the tile and inflates up to its end, from compressed bytes the harness has cached. A label in the same job
reuses the CZI its raw opened (the last two opened are kept), so the pass is not repeated.

Measured on `1BL.2/21-0737_1BL.2_3_HE.czi` (1,119,128,896 B inflated from 1,085,674,778 B; directory at 79 % of
the file): `harness smoke` of the example binding (raw and label, one
pass) fetched 857,159,477 B of the zip and took 13 min 56 s, of which 42 s were CPU time (inflating and all else)
and the rest the download from Zenodo, at about 1 MB/s. After the pass, reading a 1300 x 1200 window (restart,
inflate and JPEG XR decoding of the tiles it touches) took 0.8 to 0.9 s.

The first pass that reaches the member's end checks its size and CRC-32 against the zip's; since the directory
lies before the end (attachments follow it), that pass is normally not made, and the bytes read are not checked
against the CRC. A damaged stream fails on its Huffman codes or on the CZI's segment ids.

## Limits

- Bgr24 JPEG XR tiles only; grey, 16-bit, uncompressed, JPEG, LZW or zstd tiles raise, stating what the file has
  (`czi-jxr-mosaic-halo-xml` reads grey CZIs at plain urls). One channel, z plane and time point per scene.
- One scene per array. The mosaic of all scenes (the record's shape) is not offered as one array: on the tested
  slide it is 59520 x 183040 with most of it never scanned.
- A CZI or annotation file at a plain url, or a stored member, is not read here (`wsi-czi-svs-rgb`,
  `czi-jxr-mosaic-halo-xml`). Zip methods other than 8 and 9, encrypted members and split zips raise.
- HALO regions other than `Polygon` (rectangles, ellipses) raise. A hole clears every pixel it encloses, also
  those of an island drawn inside it.
- The CZI's pyramid, label and preview attachments are not read: every read is at full resolution.
- Only one slide of the dataset was read; whether HALO's frame is the mosaic corner for every CZI (e.g. one
  whose scenes were exported separately) is not established beyond it.

## Tested on

`zenodo-7504288-schistosoma-liver-histology-1bl`, slide `1BL.2/21-0737_1BL.2_3_HE`: scene 2 opens as cyx
3 x 42240 x 31840 uint8 at 219.595 nm, and the label on the same grid holds the file's two granuloma polygons
as ids 1 and 2.
