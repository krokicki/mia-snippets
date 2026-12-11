# mrc-objl-tarzst-member-krokicki-203

Reads the members of a zstd-compressed tar archive (`.tar.zst`) that hold cryo-ET tomograms and their object
lists, as the RobPicker archives on Zenodo do (`RobPicker_D2.tar.zst`: `RobPicker_D2/<split>/<tomo>.mrc` with
`<tomo>_objl.xml` beside it).

- **Raw** (`member` only): one 3D MRC member as `zyx`, in the file's dtype (modes 0, 1, 2, 6, 12: int8, int16,
  float32, uint16, float16; either byte order), `access: plane`. Voxel size from the header's cell and grid
  (`cella / mx`, angstrom to nm), `None` when the cell is 0. The extended header is skipped. Only the axis order
  `mapc, mapr, maps = 1, 2, 3` is read; another raises.
- **Label** (`member` and the label params): the objects of one `class_label` of the object list, marked on the
  grid of that MRC member: `zyx`, the tomogram's shape, uint16 (uint32 for a list of more than 65535 objects),
  0 background, and each object's 1-based number among all `<object>` elements of the list at
  `floor(coordinate + 0.5) - first_voxel` on x, y and z (`y_origin` and `z_origin` mirror y and z). Numbers do not
  restart per class, so the labels of two classes of one list never share an id. An object outside the volume
  raises: the list is of another volume, or the conventions are not the params'.

The binding gives the archive's plain url; the member is the param `member`, because `io` reads `::` as a zip
member.

## How the archive is read

A tar.zst has no index. The compressed bytes come through `io.open` in 8 MiB range reads, in order, and stop at
the last member wanted: the first tomogram of an archive costs its first few hundred MB, the last one the whole
archive. The arrays of one job share the walk. Each `read` decompresses from the state kept at the start of its
member (and every 256 MiB of output) to the sections it wants, so it costs time but no new network bytes.

The harness environment has no streaming zstd decoder. This snippet uses `imagecodecs.zstd_decode`, which decodes
complete frames, on pieces of the stream that it makes into frames of their own: it parses the frame and block
headers, sets up for each piece the window, the repeat offsets and the Huffman table that the blocks before it
left, and reads the repeat offsets back after it (the module's text says how). Checked against the `zstd` program
on the whole of `RobPicker_D2.tar.zst` (3,677,440,000 bytes, same SHA-256) and on text, noise, float and mixed
data at levels 1, 3, 9, 19, `--fast`, `--long=27`, small blocks, several frames and skippable frames, cut at every
block.

## Choosing the params

Nothing here needs `harness describe`.

- `member`: bind without it (or with a wrong name) and read the error: it lists the archive's files with their
  sizes. An archive too large for the job's byte cap lists the files seen before the cap, and the lines of its
  `MANIFEST.tsv` when it has one early on (the RobPicker archives do). Use full names: a glob walks the archive
  to its end.
- `class_label`: bind a label with `objl` (or any label param) and no `class_label`: the error gives the values
  the list holds and how many objects each has, e.g. `'1': 20 objects, '2': 843 objects`. What a value means is
  in the dataset's README, not in the list (RobPicker D2: 2 is the 80S ribosome, 1 "retained source objects").
- `first_voxel`: 0 for lists written by DeepFinder and tools that index the array as Python does. Measuring it
  needs the particle's centre to better than a voxel; say in the binding's reason what it rests on.
- `y_origin`, `z_origin`: read the raw whole, average it in a ball of some 6 voxels around the objects and
  subtract the average of a shell further out, once as stored and once with y, z or both mirrored. The right
  way shows the particle (RobPicker D2 tomo5, 843 ribosomes: -0.51 standard deviations of the volume as stored;
  -0.01, -0.08 and 0.00 mirrored; random voxels -0.01 to 0.00).
- `radius`: leave it out for a points label. A ball is a choice of mark, in voxels.
- `tomo_idx`: only when the error asks for it.

## Limits

- A zstd stream is cut only before a block that sets its three FSE tables itself. Streams written at levels
  below 6 (the default 3 included) always allow it. A stream of a higher level that repeats FSE tables without
  such a block for 2048 blocks is refused with an error that says so; none is decoded wrongly, because a piece
  that does not decode to the layout it was built with raises.
- The frame checksum is not verified, and frames that need a dictionary are refused.
- A piece costs about three windows of extra work, so a stream written with a very large window (`--long=31`)
  is slow and takes memory.
- Opening an array walks the archive to its member: the last tomogram of a 35 GB archive is out of reach of a
  5 GB job, and the error says how far the walk came.
- One MRC member per array; MRC mode 0 is read as int8; complex modes are refused.
- The label holds positions only: `phi`, `the`, `psi` are not used, and coordinates are rounded to voxels.
