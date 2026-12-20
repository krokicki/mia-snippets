# tiff-rgb-frame-files-zip-class-folders-tcyx-i1601

Reads a time-lapse that is kept as one single-page 8-bit RGB TIFF per frame in a zip, where the frames of ONE
series are spread over folders that each stand for a class, and presents

- the pictures as one array with a `t` axis: `tcyx`, `uint8`, c = R, G, B;
- the class of each frame as a label on the same frames: `tyx`, `uint8`, frame i holding the id of the folder
  that holds frame i's file, over the whole plane.

```
trainingdataset/images/large/Pos0_1_102_frame_0001.tif      frame 1 of trap Pos0_1_102, class large
trainingdataset/images/small/Pos0_1_102_frame_0002.tif      frame 2, class small
trainingdataset/images/dead/Pos0_1_102_frame_0529.tif       frame 529, class dead
```

Written for `zenodo-6078462-detecdiv-yeast-lifespan-classes` (issue #1601): `lifespanAnnotation.zip`,
3,372,360,116 bytes, 222,418 members, of which 222,168 are the frames of 250 yeast lifespans (one microfluidic
trap each, 266 to 998 frames, 60 x 59 RGB, PackBits, each member deflated to about 9 kB), sorted by hand into
`<set>/images/{unbud,small,large,dead,empty,clog}/`. The frame-file readers of the catalog read one folder and
one name form (`tiff-frame-files-zip-glob-time-series-i1376`, `png-tiff-frame-files-zip-tyx-i1216`) or stage
the zip whole (`tiff-frame-files-zip-t-runs-i1211`); the folder-class readers
(`tiff-folder-class-zip-canvas-lazy-i1187`, `tiff-colour-pages-zip-folder-class-canvas-i1188`) give the folder
as a label but stack the files along z in name order. Those stay the readers of pictures that are no series, so
this snippet supersedes nothing: for a layout like this one, where the files of a class folder are the frames
of time-lapses, it is the one to bind.

## What it reads

- **urls**: `<zip url>::<glob>` over the zip's member names (`fnmatch` syntax, case-sensitive, `*` also crosses
  `/`), or members by their full names; several urls are taken together and a file named twice counts once. The
  usual url is one glob with `*` for the class folder and for the frame number:
  `<zip url>::trainingdataset/images/*/Pos0_1_102_frame_*.tif`. A glob leaves out macOS sidecars (`__MACOSX/`,
  `._name`). Every file named must end in `.tif` or `.tiff` (any case).
- **one series**: the files the urls name must be the frames of one series. A file's **class** is the folder
  directly above it, its **frame number** one run of digits of its file name, and its **series** what is left:
  the folders above the class folder and the file name without that run. Files of several series raise with
  the list of the series (below). `Pos0_1_102` of `trainingdataset/` and a `Pos0_1_102` of `testdataset/` are
  two series.
- **the order of the frames** is the order of the frame numbers, read as numbers (`frame_0002` before
  `frame_0010`): frame i of the array is the file with the i-th lowest number, whichever class folder holds it.
  The frame number is the last run of digits of the file name (the number after `frame_`; the name's other
  runs, here those of the position id, are part of the series' name), or the run `number` names. Nothing else
  is used: not the order of the zip, of the listing or of the urls, and no time is read from a TIFF. Two files
  with one frame number (a frame in two class folders) raise, naming both; frame numbers that are not evenly
  spaced (a frame that lies in no folder) raise with the runs of numbers there are.
- **the raw** (no `classes`): `tcyx`, `(frames, 3, height, width)`, `uint8`: the three samples of each pixel as
  the file stores them, R, G, B. A frame's file is one page of 8-bit RGB (chunky or planar, any compression
  `tifffile` decodes); a file that is something else (grey, 16 bit, several pages, RGBA, not a TIFF) raises
  when it is read, with its name and what `tifffile` reads in it.
- **the label** (`classes`): `tyx`, `(frames, height, width)`, `uint8`. Frame i is the id that `classes` gives
  the folder of frame i's file, on every pixel of the plane. It is made from the same files by the same rule as
  the raw, so with the raw's urls label frame i is raw frame i.
- **the size** of the frames is `size` [height, width] when the binding gives it, else that of the first
  frame's file, read at open. Every frame read is checked against it; one of another size raises with its name
  and its size.
- **the zip** is read through `io` alone and never staged: `io.list` / `io.expand` give the member names from
  the zip's directory, which `io` reads once a job (and keeps in the dataset cache), whatever the number of
  arrays; a frame is `io.fetch` of its member, one range request for the member's local header and data
  together, inflated and checked against the CRC-32 of the directory, and kept in the cache. Stored and
  deflated members alike.
- `access` is `plane`: a file is one frame, and any region of a frame costs its member whole (here about 9 kB
  for 10,620 pixels of three samples). A member cannot be read in part: it is deflated, and `io` reads ranges in
  1 MiB blocks, a hundred times the member. The frame decoded last is kept, so its three channels cost one
  fetch. A label read fetches nothing.
- `voxel_size_nm` is None: the files carry a print resolution (72 dpi) and no calibration.

## Choosing the params

No param needs `harness describe`; each error lists what the zip offers.

- **urls**: `harness list <zip url>` prints the member names. A glob that matches nothing raises with the zip's
  folders, their file counts and one file name of each. A glob that matches more than one series
  (`<zip url>::trainingdataset/images/*/*.tif`) raises with every series it matches, written with `#` for the
  frame number and with its number of frames (`under trainingdataset/images/<class>/: Pos0_1_102_frame_#.tif
  (762), ...`, up to 400 of them), and with a ready glob for one. One array is one series; a binding of many
  series has one raw and one label per series.
- `classes` (the label): give any mapping that misses a folder (`{x: 1}`) and the error lists the class folders
  of the series with their frame counts. Ids are 1 to 255; 0 is "no class" to the harness. The mapping may name
  folders the series has no frame in, so one mapping serves every series of a zip. The names of the classes
  are the folder names; which id each gets is the binding's choice (the record's order of classes).
- `size`: leave it out for a binding of a few series: the smoke reports the shape, which ends in height, width.
  Give it (`[60, 59]`) where a binding has many series or the host limits requests: open then reads the zip's
  directory alone, no file of the series. A raw and its label take the same `size`.
- `number`: only where the frame number is not the last run of digits of the file name (`t003_v2.tif`: `0`).
  An index the name does not have raises with the runs of the name, and names that then fall into several
  series say so.

## Limits

- One request per frame that is not in the cache. That is the fewest the layout allows through `io` (a frame
  is one deflated member), but a host that limits requests limits the frames read: Zenodo answered most
  requests of this address with 429 while the snippet was written, and `io` waited them out at a few frames a
  minute at best (the first frames of 11 traps took a quarter of an hour). A job that needs very many frames is
  cheaper with the zip whole in the dataset cache.
- Open reads no pixel, and with `size` no file: a file that is no 8-bit RGB page, or of another size, is found
  when its frame is read (without `size`, the first frame at open).
- Open matches each array's glob against all member names of the zip: 0.16 s an array for the 222,436 names
  here (16 arrays in 2.6 s), so 250 traps with their labels open in about 80 s, with no request per array. The
  first job on a zip reads its directory (here about 30 MB); later jobs take it from the dataset cache.
- The label is the class of the frame over the whole plane, not the outline of anything in it.
- Frame numbers must be evenly spaced; a series with a missing frame is refused, not presented with a hole.
- One series per array, 8-bit RGB frames only. Grey frame files are
  `tiff-frame-files-zip-glob-time-series-i1376`'s.

## Tested on

`examples/zenodo-6078462-detecdiv-yeast-lifespan-classes.yaml`: 8 of the 250 traps, one of each position group
of the training set and two of the test set (762 to 998 frames, `tcyx` `(frames, 3, 60, 59)` `uint8`), each
with its class label (`tyx`, ids 1 to 6).

- In the zip's directory (`harness list`): 250 traps, each with the frame numbers 1..N without a gap and no
  frame in two folders; no trap name is in both sets.
- `harness smoke` of the binding without `size`: ok, the eight first frames read at open, every array
  `[frames, 3, 60, 59]`. With `size: [60, 59]` (the example): ok in 16 s, no member read at open.
- Against an independent decode (`tifffile.imread` of the member that the listing names for a frame number):
  13 frames of the 8 traps (frames 1, 124, 529, 530, 531 and 535 of `Pos0_1_102`, frame 1 of the others) are
  equal in all three channels, whole and as a box, and their label holds the id of the member's folder. The
  762 label frames of `Pos0_1_102` equal the folders of the listing frame for frame (unbud 148, small 92,
  large 288, dead 234).
- `harness crop --n 4` of the example binding: 4 crops in 1 min 49 s, 36,315 bytes fetched (four members), from
  four of the traps (frames 294, 665, 555 and 899; channels G, R, B, R), 9 draws rejected for overlap and none
  for content. Each crop's label holds one id, that of the folder the listing names for the crop's frame (unbud,
  dead, large, large), and the pictures show a cell in its trap. `harness verify` faults the crops only for
  `crop.json has no licence` (the record block of the issue states none).
- The three channels of a frame are not one grey image three times: they differ in each of the frames looked
  at (their means by less than one grey level).
- The glob `trainingdataset/images/*/*.tif` on the real zip raises with the 200 series of the training set,
  each with its number of frames, and a ready glob for the first (an error of 6.5 kB).
- On a synthetic zip over the harness's range server (not part of this directory): frames across class folders
  in number order, the label per frame, `size` opening with no member request and one request per frame, a
  name shared by two sets and a name that is the prefix of another, the list of series, and each error above.
