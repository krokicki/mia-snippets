# tiff-zip-member-channel-values-i762

Reads one TIFF stack (multi-page or single page; plain, ImageJ or OME) with `tifffile`, from a plain URL or a
zip member (`<zip url>::<member>`), and returns **one channel** of it, optionally with **the values it stores
returned as class ids**. Exactly one URL per array.

Why it exists: a mask can store its classes as grey values with the background not at 0. The segmentation
stacks of the RPE organelle dataset hold three channels; two of them store 128 outside every object, 0 inside
one and 255 on its outline. Returned as stored, the background is the nonzero id 128 and the interiors are 0,
which the harness takes for unlabelled. `tiff-zip-member-channel` takes one channel and leaves its values,
`tiff-zip-member-class` refuses a channel axis, and `tiff-zip-member-background-i679` turns one value into 0 and
keeps all channels in one array. This snippet takes the channel and maps every stored value.

## Params, and how each is chosen

None needs `harness describe`: open's errors say what the file offers.

- **`channel: <k>`**: 0-based index on the channel axis (tifffile `C`, or `S` for the samples of an RGB page, or
  the axis `axes` calls `c`). The array has no `c`. A file with a channel axis needs it and a file without one
  refuses it. Bind once without it and the error gives the file's axes, shape and number of channels:
  `params.channel is missing: <url> has tifffile axes 'TZYX' (3, 27, 1076, 1276), uint8, read as 'czyx': 3
  channels; give the 0-based index of the one to return, 0 to 2`. Which channel is which class is the record's
  to say, not the file's.
- **`values: {<stored value>: <class id>, ...}`**: every value the channel stores with the id it is returned
  as, `0` for what is unlabelled. `{128: 0, 0: 1, 255: 2}` reads the masks above as 0 = outside, 1 = interior,
  2 = outline. Several stored values may share an id (`{128: 0, 0: 1, 255: 1}` fills the objects). The array is
  `uint8` when every id is at most 255, else `uint16` or `uint32`. Keys may be integers or, in a binding that
  went through JSON, their text (`"128"`).
  - A read that meets a stored value the map does not list **raises**, naming the values and their pixel counts
    in the region read, so nothing a file stores reaches a crop as a class nobody looked at.
  - Not known beforehand: give `values: {}` once. Open then decodes the channel (every plane up to 64, else 64
    spread evenly) and fails with its values:

    ```
    params.values is empty. channel 0 of <url> (uint8, zyx (27, 1076, 1276)) stores these values on its 27 planes (all of them read):
      0: 3369177 pixels (9.09%), on 13 planes
      128: 32041543 pixels (86.43%), on 27 planes, the only value on 13 of them
      255: 1659632 pixels (4.48%), on 14 planes
    ```

    A value that fills whole planes where nothing is segmented, and most of every other plane, is the
    background; a thin share beside it is an outline. What the classes are called comes from the record.
  - Without `values` the channel is returned as stored, dtype included (a 0/255 mask stays 0/255). A float file
    refuses `values`.
- **`axes`**: override when the file's own axes are wrong or do not map to `czyx`. One letter per axis of
  tifffile's `series[0]` after size-1 axes other than y/x are dropped, including the `c` that `channel`
  indexes. Without it tifffile's letters are mapped (`Z`/`Q`/`I` → `z`, `C`/`S` → `c`, `Y`, `X`); a file whose
  letters do not map (a time axis `T`) fails at open with its axes and shape, e.g. `... has tifffile axes 'TZYX'
  (3, 27, 1076, 1276), uint8, which do not map to czyx; set params.axes ...`. An ImageJ hyperstack that writes
  its channels as frames is read with `axes: czyx`; that the frames are channels is the record's statement, so
  the binding gives the reason.

## What it returns

- **Axes and shape**: the mapped (or overridden) axes without `c`: `zyx` for a `czyx` or `zcyx` file, `yx` for
  `cyx` or an RGB page. A file without a channel axis is read as it is (`zyx`, `yx`), with `values` if given.
- **Access**: a plain URL or a stored zip member is opened with `io.open` and read by range (`access: plane`);
  a deflated member, or a server without Range, is staged whole with `io.fetch` of that member only (`access:
  file`). `open_array` reads headers (and, for `values: {}` alone, the planes it counts).
- **Reads the region asked for**: a grey page stored in strips that each decode alone (no compression, LZW,
  deflate, PackBits, LZMA, zstd) is read from the first row asked for to the last: the rows' own bytes where
  they are stored raw, else only the strips that hold them, decoded by tifffile's decoder for the page. A tiled
  page, a page of several samples and any other compression (JPEG) are decoded whole by tifffile.
- **Voxel size**: OME `PhysicalSize{X,Y,Z}`, or the `unit` and `spacing` lines of the first ImageDescription
  with X/YResolution in pixels per that unit, as ImageJ writes them. A file that names no length unit gives
  `None`: resolution tags alone describe print size.

## Known limits

- Only `series[0]`; other series and pyramid levels are ignored.
- One channel per array: a file bound once per channel is opened once per label (a staged member is fetched
  once and reused from `io`'s cache).
- A multi-page TIFF makes tifffile read every IFD at open; over HTTP that is up to one 1 MiB block per IFD
  where the IFDs are spread through the file (the whole of a file of a few MiB).
- A truncated ImageJ stack (one IFD for a stack over 4 GiB) and a page whose Orientation tag is not top-left
  are refused at open, with the reason.
- `values` checks only what is read: a value that no crop meets is never reported. `values: {}` counts at most
  64 planes of a longer stack.
- `voxel_size_nm` units other than nm/µm/mm are treated as unknown.

## Example

`examples/figshare-plus-7787951-rpe-organelle-segmentation.yaml`: one field of view of the RPE organelle
dataset (P1-W1-ACTB_D02_F001). The raw is the intensity OME-TIFF (zcyx 27x3x1076x1276 uint16), read with
`ome-tiff-staged-i576`. The segmentation TIFF (uint8, LZW, one row per strip, ImageJ hyperstack frames=3
slices=27, tifffile `TZYX` 3x27x1076x1276) is bound three times with `axes: czyx`: channel 0 (cells) and
channel 1 (nuclei) with `values: {128: 0, 0: 1, 255: 2}`, channel 2 (organelle, 0/255) without `values`. Each
label is zyx 27x1076x1276 uint8. Mapped, the cell label is nonzero on 0.42 of plane z = 0 (interior 0.37 and
outline 0.05) and empty on z = 14..26; the nucleus label on 0.37 of z = 0 and empty on z = 12..26. The example
binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
