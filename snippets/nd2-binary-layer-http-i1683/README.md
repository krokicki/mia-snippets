# nd2-binary-layer-http-i1683

Reads one Nikon ND2 file (NIS-Elements, the chunked "Ver3.0" container) from any URL `io` can open, as one of
two arrays:

- **without params: the image frame as `cyx`**, one uncompressed 8- or 16-bit frame with its components as `c`,
  exactly as `nd2-http` reads it;
- **with `params.layer`: one NIS-Elements binary layer as `yx`**, a uint32 label on the frame's Y x X grid.
  Binary layers are the masks NIS-Elements keeps inside the ND2 beside the image (thresholds, NIS.ai
  segmentations, object classes). `0` is background; every other pixel carries the id of the object it belongs
  to, as the file stores it.

Exactly one URL per array. A dataset whose masks are binary layers binds each file twice: once as the raw, once
per layer as a label with `pairs_with` that raw. Written for BioImage Archive S-BIAD2080 (mouse fetal ovary
sections, 141 ND2 files, the segmentation only inside the ND2).

## What is read

- **Container.** Parsed by the snippet with numpy and the standard library (the `nd2` package is not on the
  allowlist). An ND2 file is a run of chunks: a 16-byte little-endian header (magic `0x0ABECEDA`, name length,
  data length), a NUL-padded name ending in `!`, then the data. The file starts with the chunk
  `ND2 FILE SIGNATURE CHUNK NAME01!` (data `Ver3.0`) and its last 40 bytes are `ND2 CHUNK MAP SIGNATURE 0000001!`
  and the offset of the chunk map, which lists every chunk's name and offset. Each chunk the snippet uses is
  checked at its offset (magic, name, length within the file) before it is believed.
- **`open_array`** reads the signature, the chunk map, `ImageAttributesLV!` and `ImageCalibrationLV|0!` (Nikon's
  binary "lite variant": typed, named entries in nested levels) and the 16-byte header of the chunk it will
  read; with `layer` also `CustomDataVar|BinaryMetadata_v1!`. No pixels and no layer data. On the files tested
  that is the first and the last one or two 1 MiB blocks of the file (1.1 to 1.9 MB).
- **Image frame.** Shape `(uiComp, uiHeight, uiWidth)` and uint8 or uint16 (`uiBpcInMemory`) from
  `SLxImageAttributes`; components in file order (for a multi-channel acquisition the channels in the order
  NIS-Elements lists them). `ImageDataSeq|<frame>!` holds an 8-byte timestamp and then `uiHeight` rows of
  `uiWidthBytes` bytes, components interleaved per pixel, little-endian; row padding is dropped. Values are the
  stored numbers. Channel names (`ImageMetadataSeqLV|0!`) are not read; a binding takes them from the record.
- **The list of layers.** `CustomDataVar|BinaryMetadata_v1!` is a variant document, XML in the files tested
  (`<variant><BinaryMetadata_v1><BinaryItem>...`) and decoded from the lite variant encoding as well (synthetic
  files only). Each item gives a layer's name (`strName`) and the tag of its data (`strFileTag`, e.g.
  `RleZipBinarySequence_3_v1`); the layers are taken in the order the document lists them. An XML document with a
  DOCTYPE is refused.
- **A layer's data** for a frame is the chunk `CustomDataSeq|<tag>|<frame>!`: a uint32, the length of what
  follows once inflated, then one zlib stream. Inflated, everything is little-endian uint32:
  - a header of 7: `3` (the encoding), columns, rows, number of objects, bytes that follow, one value the
    snippet does not use, `0`;
  - per object a record of 9: id, first column, first row, last column, last row (the object's box, inclusive),
    bytes of the record, number of rows, one value not used, `0`; then per row `(row, runs)` and per run
    `(first column, length)`.

  A chunk that is the single byte `0` is how NIS-Elements writes a layer with no object in the frame; it reads
  as all `0`.
- **What is checked before a layer is believed**: the stream inflates to exactly the length it declares; the
  encoding is 3; the layer's rows and columns are the image's; the object records fill the stream exactly, each
  with a box inside the layer; and, for every object a read paints, each run lies inside the object's box and
  the rows fill the record exactly. Anything else raises and names the chunk, the layer and the object. Nothing
  is guessed or skipped.
- **Values.** Object ids as stored (uint32). The snippet does not relabel, binarise or merge. In the files
  tested every object of a layer has its own id; ids run 1..N in most layers and have gaps in a few (`Cy5`: 49
  objects with ids 9..240), which is how the file stores them. In the sample file every id of every layer is
  one 8-connected component (some ids of `RFP no bkgd` and `Cy5` are several 4-connected ones; the 150 of
  `GFPobj_w.GFP` are 4-connected too). Objects are painted in file order, so if two ever overlapped the later
  one would hold the pixel; none do in the 37 layers of the two files decoded whole (the lengths of a layer's
  runs add up to its nonzero pixels).
- **Voxel size.** `SLxCalibration.dCalibration` (µm per pixel) for y and x, in nm, the same for the frame and
  its layers. `None` when the chunk is missing, `bValid` is false, the value is not a positive finite number, or
  `dAspect` is not 1.

## Access

- Image frame: `chunk`. `read({"c": k, "y": slice, "x": slice})` fetches the rows of the region as one byte
  range (all components and the full width of those rows, since they are interleaved).
- Layer: `plane`. One zlib stream holds every object of the layer, so the first read fetches and inflates the
  layer's chunk whole (at most 87 KB stored and 299 KB inflated in the two files measured) and keeps it; a
  read then paints only the objects whose boxes meet the region, and only their runs inside it.
- On a server without Range or Content-Length the file is fetched whole and both are `file`.

## Params

- `layer` (str, optional): the name of the binary layer to read, exactly as stored. Left out, the image frame
  is read. **How to choose it:** layer names are not in the file's name and differ between the files of one
  dataset, and nothing but this snippet lists them. Bind the file with any name it does not have
  (`layer: '?'`) and `harness smoke` reports, for that file:

  ```
  params.layer '?' is not a binary layer of the file; frame 0 has the layers: 'GFP+ RFP+' (110 objects, each
  its own id, 1..110), 'GFP+ RFP-' (40 objects, each its own id, 1..40), 'GFPobj_w.GFP' (150 objects, each its
  own id, 1..150), 'GFP+ RFP+ Cy5+' (25 objects, each its own id, 1..25), 'GFP+ RFP- Cy5+' (no objects: all 0),
  'RFP no bkgd' (113 objects, each its own id, 1..113), ..., 'GFP_thres' (3 objects, each its own id, 1..3),
  'Cy5' (49 objects, each its own id, 9..240)
  ```

  The count and the ids say what a layer holds: `each its own id` is an image of object ids (`instance`);
  `all with id k: a mask of 0 and k` is a mask of one value (`binary`); `no objects: all 0` is an empty layer;
  `1 object, id 1` is one region. Which layer is the annotation the record means is for the record and its
  paper to say: a thresholding layer (`GFP_thres`: 3 objects covering 71 % of the image) has its own ids too.
  Listing reads every layer's chunk of the frame (1.1 to 2.7 MB in all on the files tested, the open included).
  A file with no binary layers raises `the file has no binary layers` and can only be bound as a raw. A name that
  two layers of a file share is refused, with the list; none of the files tested has one (NIS-Elements numbers
  them: `GFPobj_w.GFP_1`, `GFPobj_w.GFP_2`).
- `frame` (int, optional): for a file with more than one frame (`uiSequenceCount > 1`), the index from 0 of the
  frame: the image's `ImageDataSeq|<frame>!`, or the layer's `CustomDataSeq|<tag>|<frame>!`. The snippet does not
  interpret the experiment loops, so the binding's reason says which position the index is. Without it a
  multi-frame file is refused, with the frame count in the error. A layer that has no data for the frame is
  refused, not read as empty.

`harness describe` does not know ND2 and is not needed for either param.

## Tested on

`s-biad2080-fetal-ovary-oogonia-segmentation` (the example binding):
`MM362c_MM317-16-6_Ccna2_sect3_006-MaxIP_crop.nd2`, 6.7 MB, raw `(4, 876, 891)` uint16 with values 94..10985,
label `GFPobj_w.GFP` `(876, 891)` with ids 1..150, as the record states.

- **Against the nd2 library** (0.11.3, in a scratch environment, not a dependency): the frame and all 10 layers
  of that file, and the frame and all 27 layers of `MM362d_MM317-1-4_Ccna2_sec1-MaxIP.nd2` (4 x 2304 x 2304, up
  to 373 objects a layer, rows of several runs), are equal on every pixel; 40 windows per layer (strided, single
  rows) equal the same windows of the whole layer.
- **On the image's grid as read.** In the sample file the thresholding layers separate their own channel from
  the rest of the image (rank AUC 0.988 for `GFP_thres` on GFP, 0.987 for `RFP no bkgd` on RFP, 0.999 for `Cy5`
  on Cy5); flipped up-down, left-right or both they fall to 0.50..0.89, and no shift of 1 to 4 pixels does
  better than none by more than 0.001.
- **Other files of the deposit**, opened by range through `io` with `layer: '?'`:

  | file | frame | layers | the layer of all germ-cell objects |
  |---|---|---|---|
  | `MM362_MM317-1-3_Rec8_sec3_ovary1_010-MaxIP_crop.nd2` | 4 x 2304 x 1373 | 12 | `GFPobj_w.GFP` (289) |
  | `MM362a_MM317-1-3_Ccna2_sect1_003-MaxIP_crop.nd2` | 4 x 1713 x 2225 | 19 (9 empty) | `GFPobj_w.GFP` (308) |
  | `MM362b_MM317-1-3_noCcna2Rec8_sect4_009-MaxIP.nd2` | 4 x 2304 x 2304 | 25 (17 empty) | `GFPobj_w.GFP` (199) |
  | `MM362c_MM317-1-6_Ccna2_sec2-MaxIP_crop.nd2` | 4 x 2080 x 1144 | 11 | `GFPobj_w.GFP` (381) |
  | `MM362d_MM317-1-4_Ccna2_sec1-MaxIP.nd2` | 4 x 2304 x 2304 | 27 | `GFPobj_w.GFP_1`, `GFPobj_w.GFP_2` (141, the same pixels) |
  | `NP1-4-SECT3-Rec8-MaxIP.nd2` | 4 x 2304 x 2304 | 13 | `GFPobj_w.GFP` (73) |
  | `NP41-1-1-Sect2-Ccna2-MaxIP.nd2` | 4 x 2304 x 2304 | 14 | `GFPobj_w.GFP` (22) |
  | `NP41-1-1-SECT4-Rec8-MaxIP.nd2` | 4 x 2304 x 2304 | none: refused with `layer`, read as a raw | |

  So the layer name is chosen per file, and a file without layers has no label.
- `harness smoke` on the example: ok, 2.5 MB fetched, one warning (`label 0: dtype uint32 is not the record's
  ['uint16']`: the record's type is the nd2 library's cast of the stored uint32 ids). `harness crop --n 4`: 4
  crops, all with objects; `harness describe --binding`: 150 ids, each one component.
- Synthetic files (a scratch test over the harness's range server, not part of this directory): the lite
  variant layer list, `frame` on a three-frame file, objects sharing one id, an empty layer, duplicate names, a
  listed layer without data, a server without Range, and the refusals (declared length, zlib, encoding, layer
  size, a run outside its box, a cut record).

## Limits

- Image frames: only uncompressed (`eCompression` 2), unsigned 8- and 16-bit. Lossless (zlib), lossy and
  32-bit float ND2 frames are refused with what the file says. A layer of such a file is still read: it needs
  only the frame's size.
- Only the `Ver3.0` chunk container with a chunk map; the older JPEG2000-based ND2 and a file that was not
  closed properly are refused.
- Only binary layer encoding 3 (`RleZip`), the one the files tested have. Two header values are not
  interpreted (the sixth of the layer header, the eighth of an object record); they are not needed to place a
  run.
- One layer per array. Layers are not merged into a class image: which layers are classes of one annotation is
  not stated in the file.
- A multi-frame file is read one frame per array; frames are not stacked into z or t, because the snippet does
  not read the experiment loops. Real multi-frame files with layers were not available; `frame` was exercised on
  synthetic files only.
- 3D binary layers and the ROIs of `CustomData|RoiMetadata_v1!` are not read.
- A file a first open had to fetch whole is read from that copy by a later open in the same job, which then
  reports `chunk` or `plane`.
