# nd2-zstack-qpdata-instances-i686

Reads the two files of a z stack that was outlined in QuPath:

- a **Nikon ND2 z stack** (NIS-Elements) as `zcyx`: the file's frames stacked along z, its components as c;
- the **QuPath `.qpdata`** written for that image as a `zyx` label of instance ids: every annotation and
  detection that has no class, filled on the z plane its ROI names, each with an id of its own.

One url per array, a zip member (`<zip>::<member>`) or a plain URL; no globs and **no params**. The file's first
four bytes say which of the two it is (`da ce be 0a`, an ND2 chunk; `ac ed 00 05`, a Java serialization stream),
not its name. Neither format has a reader on the harness allowlist, so `snippet.py` parses both with `struct`
and numpy. Nothing in the `.qpdata` is deserialized.

## The ND2 stack (raw)

- **Container.** The chunked `Ver3.0` container: a run of chunks, each a 16-byte little-endian header (magic
  `0x0ABECEDA`, name length, data length), a NUL-padded name ending in `!`, then the data. The last 40 bytes
  point at the chunk map, which names every chunk's offset; each chunk used is checked at its offset (magic,
  name, length within the file). A file may hold an older copy of a metadata chunk (the files tested do, at byte
  4112); only the chunks the map names are read.
- **Shape and dtype.** From `ImageAttributesLV!`: `(uiSequenceCount, uiComp, uiHeight, uiWidth)`,
  `uiBpcInMemory` 8 or 16 as uint8 or uint16. Components are in file order (for a multi-channel acquisition
  the channels as NIS-Elements lists them). Channel names are not read: an `Array` has nowhere to state them.
- **The frames are z only when the file says so.** `ImageMetadataLV!` holds the experiment as a chain of loops
  (`SLxExperiment.eType`: 1 time, 2 XY position, 4 z stack, 6 spectral, 8 ND time; `uLoopPars.uiCount`
  positions; `ppNextLevelEx` the loop inside). The frames are stacked along z only when the chain holds exactly
  one z stack loop, its count equals `uiSequenceCount`, and no loop other than the spectral one (which is the
  components of a frame, not frames) has more than one position. Anything else (a time series, a multipoint
  file, a file without an experiment, a chain that branches) is refused, and the error lists the loops the
  file has, outermost first, e.g. `time x 3, spectral, z stack x 21`. z is the frame index: plane k is
  `ImageDataSeq|k!`, in acquisition order. Whether that order runs up or down through the sample is not read.
- **Voxel size.** `y`, `x` from `SLxCalibration.dCalibration` (µm per pixel) of `ImageCalibrationLV|0!`, and `z`
  from the z loop's `dZStep` (µm, its absolute value), in nm. No `z` key when `dZStep` is 0 or not finite;
  `None` altogether when the calibration chunk is missing, `bValid` is false, the value is not a positive
  finite number or `dAspect` is not 1.
- **Pixels.** `ImageDataSeq|k!` holds an 8-byte timestamp and then `uiHeight` rows of `uiWidthBytes` bytes,
  components interleaved per pixel (y, x, c), little-endian; row padding is dropped. Values are the stored
  numbers, nothing is scaled (`uiBpcSignificant`, 14 bits in the files tested, is not applied).
- **Access and what a read costs.** `read` asks, for each z plane of the region, for the rows of the region as
  one byte range (all components and the full width of those rows, since they are interleaved) and cuts c and x
  locally. On a file that can be read by range (a stored zip member, a plain URL) the access is `chunk`, and
  `open_array` reads only the first and last blocks of the file (signature, chunk map, three metadata chunks).
  A file `io.open` refuses with `NeedsFetch` (a deflated zip member, as in the dataset tested; a server without
  Range) is staged whole with `io.fetch` at open and the access is `file`.

## The `.qpdata` (label)

- **The stream.** A `.qpdata` is written by Java's `ObjectOutputStream`. The snippet walks the stream's grammar
  (class descriptions, field values, block data, back references; protocol 2) into plain records. No class is
  loaded and no code from the file runs. It takes the image-server JSON string that precedes the hierarchy
  (QuPath data file version 3 and later) and, from the `PathObjectHierarchy`, every path object's kind, its
  `PathClass` if it has one, and its ROI. The file is read whole at open (tens to hundreds of kB); access is
  `file`, and a read only fills polygons.
- **Grid.** `(sizeZ, height, width)` of `server.metadata` in that JSON, which is the image QuPath showed: for
  an ND2 read through Bio-Formats, the stack this snippet reads from the ND2 itself. An image with `sizeT`
  other than 1 is refused. `voxel_size_nm` from `pixelCalibration` (`zSpacing`, `pixelHeight`, `pixelWidth`)
  where the unit is µm; no `z` key without a `zSpacing` in µm, `None` without a pixel size in µm.
- **Which objects.** Every `PathAnnotationObject` and `PathDetectionObject` (cells and tiles are detections)
  that has **no class**, at any depth of the hierarchy. An object with a class is left out, as is a TMA core.
  There is nothing to choose, so there is no param: when the file has no such object, or one of them cannot be
  drawn, the error lists what the file holds, by kind, class, ROI type and z range, e.g.
  `187 PathAnnotationObject (no class, PolygonROI, z 1..17)`.
- **Ids.** An object's id is its position, from 1, among the objects taken, in file order (parents before
  their children). `uint16`, or `uint32` for more than 65535 objects; 0 is "no object here". The ids carry no
  meaning beyond telling objects apart: the file has no numbers of its own (an `Object ID` uuid per object),
  and here no names or classes either.
- **z.** A ROI states its plane (`z`, from 0; `t` must be 0; `c` is ignored: -1, all channels, in the files
  tested). The object is filled on that plane only. A `z` outside the image's planes is an error.
- **ROIs.** `PolygonROI` (float x and y arrays), `RectangleROI` and `GeometryROI` (WKB Polygon, MultiPolygon or
  a collection of them, holes included). Any other ROI on an unclassified object (ellipse, line, polyline,
  points), or an object with two ROIs (a cell with its nucleus), is an error that names it.
- **Filling.** Coordinates are QuPath pixel coordinates: x right, y down, an integer being a pixel corner. A
  pixel belongs to an object when its centre `(x + 0.5, y + 0.5)` is inside, by the even-odd rule over the
  object's rings. Where two objects of one plane overlap, the pixel holds the later one's id. Parts outside the
  image are cut off; a polygon of fewer than 3 vertices keeps its id and fills nothing.

### One neuron is one object per plane, so the ids are not 3D instances

In the files tested, a neuron is outlined as a separate polygon on every z plane it shows on, all directly
under the root, and nothing in the file ties the polygons of one neuron together. An id therefore identifies
one outline on one plane: **an instance within a plane**. The same neuron has a different id on the next
plane, so the label is right for plane crops and is not a 3D instance segmentation. (Joining polygons that
overlap on adjacent planes gives 75 groups from the 187 polygons of the head file tested and 21 from the 59 of
the tail file; that is a reading of the outlines, not something the file states, and the snippet does not do
it.)

## Params

None. Both kinds of file are bound with `params: {}`; nothing has to be looked up in `harness describe` or
anywhere else. When a file does not fit, the error says what it holds (the ND2's loops; the `.qpdata`'s
objects).

## Known limits

- ND2: only uncompressed frames (`eCompression` 2) of unsigned 8- or 16-bit pixels, in the `Ver3.0` container
  with its chunk map. Lossless and lossy ND2, float pixels, the older JPEG2000-based ND2 and a file that was
  not closed properly are refused.
- ND2: one z stack per file. A file with more than one timepoint or stage position is refused (read it one
  frame per array with `nd2-http`); a single-frame file without a z loop is refused too.
- `.qpdata`: classified objects are never drawn, and annotations and detections are not told apart: a file
  whose unclassified objects are a region outline with detections inside gets an id for the outline as well
  (drawn first, so the detections inside overwrite it).
- `.qpdata`: 0 means "no outline here", not checked background. In the files tested the outlines cover 1.2 and
  0.3 percent of the stack, and several planes at either end hold none.
- `.qpdata`: data files older than version 3 (no image-server JSON) and streams written with protocol 1 are
  refused. A self-intersecting polygon is filled even-odd.
- The snippet does not check that an ND2 and a `.qpdata` belong together; the binding pairs them, and the
  harness compares their shapes. The `.qpdata` names its image (`server.metadata.name`, kept as `image_name`
  on the array, outside the Array protocol).

## Tested on

`zenodo-14873352-neuropal-celegans-qupath-neuron-masks`, two of its 31 volumes, every file a deflated zip
member (access `file`):

- `Heads/20190928_05/head.nd2` and `Tails/20191010_tail_01/tail.nd2`: `zcyx` 21 x 5 x 256 x 512, uint16,
  1500 x 266.67 x 266.67 nm; experiment `time x 1, spectral, z stack x 21`, `dZStep` 1.5. Values 95..3501 and
  94..2395, the range the record gives. Frames 0, 7 and 20 are equal to what `nd2-http` reads with
  `frame: 0, 7, 20`, and region reads (ints, steps, negative steps) are equal to the same cut of the whole
  array.
- `head.qpdata` (QuPath 0.4.3, data file version 3): 187 `PathAnnotationObject`, no class, `PolygonROI`, on z
  1..17; `tail.qpdata`: 59, on z 2..14. Both `zyx` 21 x 256 x 512, uint16, the same voxel size as the ND2.
  Overlap between two outlines of one plane: 4 pixels in the head file, none in the tail file.
- **Alignment, measured on the pixels.** With each ND2 channel as a z-score and the maximum taken over the
  channels, the mean inside the label is 30.4 (head) and 49.2 (tail), against 2.4 and 2.1 over the whole
  stack. Moving the label one plane down or up gives 24.9 / 25.3 (head) and 45.7 / 40.3 (tail); 5 pixels in y
  or x 22 to 25 (head) and 32 to 35 (tail); flipping z, y or x 12, 6 and 4 (head). So a ROI's `z` is the 0-based frame index and
  its x, y are the ND2's columns and rows. An overlay of a crop shows the outlines on the bright cell bodies.
- Refusals were run on copies of these files with bytes changed: a z loop of 20 for 21 frames, a time loop of
  3, `dZStep` 0 (no `z` key), a truncated file; `sizeZ` 10 (objects on z 10..17 outside), `sizeT` 2, a ROI
  class that is not read, no annotation at all.
- Not met in real data, so run on nothing or on the code two merged snippets share (`qupath-qpdata-classes`,
  `qupath-qpdata-montage-classes`): detections, `RectangleROI`, `GeometryROI`, nested hierarchies, classified
  objects beside unclassified ones, uint8 ND2, row padding, a file read by range (`chunk`).
