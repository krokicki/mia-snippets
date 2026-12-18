# tiff-zip-member-channels-i838

Reads one TIFF stack (multi-page or single page; plain, ImageJ or OME) with `tifffile`, from a zip member
(`<zip url>::<member>`) or a plain URL, and presents **a chosen subset of its channel axis as the c axis**:
`channels: [0, 1, 2]` reads a `ZCYX` stack of four channels as `zcyx` with c = 3. Exactly one URL per array.

Why it exists: an image stack can carry its ground truth as one more channel. The annotated volumes of
`zenodo-21793752-mouse-glomerular-basement-membrane-confocal` are ImageJ hyperstacks `ZCYX` of four uint8
channels, three stains and a hand-drawn 0/255 mask. Every other reader of a TIFF zip member either keeps the
whole channel axis (the mask is then served as an image channel, and a crop that draws it shows the answer) or
collapses it to one channel (`channel`). A list of channels existed only for RGB samples
(`tiff-zip-staged-glob-krokicki-53`) and for one file per channel (`tiff-zip-channel-files-krokicki-104`).

The label side of such a file, one channel without a c axis and with its stored values mapped to class ids, is
`tiff-zip-member-channel-values-i762`'s. This snippet always keeps the c axis, also for one channel.

## Params, and how each is chosen

None needs `harness describe`: open's errors say what the file offers.

- **`channels: [<k>, ...]`**: 0-based indices on the file's channel axis (tifffile `C`, or `S` for the samples
  of an RGB page, or the axis `axes` calls `c`), in the order they are to have on the array's c axis. Each index
  at most once. It is always needed: the snippet never decides by itself which channels are pictures. Bind once
  without it, and the error gives the file's axes, shape and number of channels and one line per channel with
  what the file says of it (the test file of the example):

  ```
  params.channels is missing: <url> has tifffile axes 'ZCYX' (6, 4, 512, 512), uint8, read as 'zcyx': 4 channels; give the 0-based indices of the channels that become the c axis, in that order, each of 0 to 3 at most once, e.g. [0, 1, 2]. Which channel is which stain, and which is a mask and not a picture, is the record's to say; the file says of each:
    0: slice label 'c:1/3 z:4/14 - Series008' on its first plane (6 of its 6 planes have one); display range 0 to 114; lookup table up to colour #FF0000
    1: slice label 'c:2/3 z:4/14 - Series008' on its first plane (6 of its 6 planes have one); display range 0 to 255; lookup table up to colour #00FF00
    2: slice label 'c:3/3 z:4/14 - Series008' on its first plane (6 of its 6 planes have one); display range 0 to 180; lookup table up to colour #0000FF
    3: no slice label on any of its 6 planes; display range 0 to 255; lookup table up to colour #FFFFFF
  ```

  An empty list, an entry that is not an integer, an index the file does not have (`params.channels [0, 4] names
  [4], which the file does not have: ...`) and an index named twice raise with the same listing.

  What the lines hold, where the file has it: of an ImageJ stack the slice labels of the channel's planes (the
  first plane's, and how many planes have one), the channel's display range and the colour its lookup table
  ends in; of an OME-TIFF the channel's name. These are the file's statements and nothing more: a slice label
  such as `c:2/3` is the number the acquisition gave the plane, which a file whose channels were rearranged
  afterwards keeps (in the example, file channel 0 of the training volume is labelled `c:2/3`), and a channel
  without any label has none of the acquisition's. Which channel is which stain, and which is a mask, comes
  from the record. To see what a channel stores, bind it once with `tiff-zip-member-channel-values-i762` and
  `values: {}`: its error counts the channel's values (a mask stores two).
- **`axes`**: override when the file's own axes are wrong or do not map to `czyx`. One letter per axis of
  tifffile's `series[0]` after size-1 axes other than y/x are dropped, including the `c` that `channels`
  indexes. Without it tifffile's letters are mapped (`Z`/`Q`/`I` → `z`, `C`/`S` → `c`, `Y`, `X`); a file whose
  letters do not map (a time axis `T`) fails at open with its axes and shape, e.g. `<url> has tifffile axes
  'TZYX' (3, 6, 32, 40), uint16, which do not map to czyx; set params.axes ...`. An ImageJ hyperstack that
  writes its channels as frames is read with `axes: czyx`; that the frames are channels is the record's
  statement, so the binding gives the reason.

## What it returns

- **Axes and shape**: the mapped (or overridden) axes in the file's order, with c as long as `channels`:
  `zcyx` for a `ZCYX` hyperstack, `czyx` for `CZYX`, `yxc` for an RGB page, `zyxc` for a stack of them. Index
  `i` on c is the file's channel `channels[i]`.
- **dtype**: the file's.
- **Voxel size**: OME `PhysicalSize*`, or the first ImageDescription's `unit` and `spacing` lines with
  `XResolution`/`YResolution` in pixels per that unit (ImageJ). A file that names no length unit has none
  (`voxel_size_nm` is `None`): the record names two training volumes of the example without calibration, and
  the one opened here (`ds_train/NCWM.BDP669.Series011.Pod-mutation.tif`, whose description has no `unit` line)
  reports none. The example's volumes differ in pixel size (51.6 nm, 47.3 nm and 44.4 nm in y and x for the
  three bound files, 299.9 nm in z); each array reports its own file's.
- **Access**: a plain URL or a stored zip member is opened with `io.open` and read by range (`access: plane`);
  a deflated member, or a server without Range, is staged whole with `io.fetch` of that member only (`access:
  file`). `open_array` reads headers only.
- **Reads the region asked for.** A plane whose strips are uncompressed, follow each other in the file and hold
  exactly the plane (what ImageJ writes) is read by byte offset: the rows from the first to the last asked for,
  of the planes and channels asked for and of no others, cut to the columns afterwards. Where a page stores its
  samples apart (planar configuration "separate") only the sample planes asked for are read; where it stores
  them interleaved (RGB) the rows hold every sample. A stack whose planes lie behind a single IFD (ImageJ over
  4 GiB) is read the same way, plane `k` at `page 0's data offset + k * plane bytes`; open refuses such a file
  unless the page is plain contiguous samples and the file is long enough for every plane.
- **Every other page** (compressed, tiled, strips that do not follow each other) is decoded whole by tifffile
  and then cut.
- **A member the zip does not have** raises with the TIFFs of that member's folder, or with the zip's folders.

## Known limits

- One file per array; no globs. A binding lists each file.
- The TIFF `Orientation` tag is not applied: a file whose tag is 2 to 8 is refused at open, naming the tag
  (`tiff-zip-member-box-i733` turns such a file, without a list of channels).
- A file without a channel axis (after size-1 axes are dropped, so also a file with one channel) is refused
  with its axes and shape; it is read as it is by `tiff-zip-member-box-i733`.
- Only `series[0]` is read.
- A compressed or tiled page is decoded whole for any region of it.
- Columns are cut after the rows are read: a narrow box of a very wide plane costs its rows' full width
  (524 KB for a 256-row box of the example's 2048-column planes).
- What the channel lines say is what ImageJ or OME metadata holds; a plain TIFF says nothing of its channels,
  and the line is then `(the file says nothing of it)`.

## Tested on

`examples/zenodo-21793752-mouse-glomerular-basement-membrane-confocal.yaml`: the three sample files of the
record, all deflated members and so staged whole (`access: file`). `harness smoke` passes with raw shapes
`[12, 3, 2048, 2048]`, `[6, 3, 512, 512]`, `[12, 3, 2048, 2048]` and label shapes `[12, 2048, 2048]`,
`[6, 512, 512]`. Each of the three raws read whole equals `tifffile.imread(<staged file>)[:, :3]`, as do 20
random 256 x 256 boxes of one plane and channel and a box three planes deep of each; in both annotated files
channel 3 stores only 0 and 255 and channels 0-2 store 224 to 251 distinct values.

The stored-member and plain-URL path (`access: plane`), the one-IFD stack, RGB pages (interleaved and
separate), compressed, tiled and multi-strip pages, big-endian files, `axes` and OME channel names were tested
on files written with tifffile over a local range server, every read compared with numpy indexing of the same
data.
