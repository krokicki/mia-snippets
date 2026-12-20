# tiff-volume-tarzst-member-i1286

Reads one grey TIFF volume, a multi-page TIFF with one page per z plane, that is a member of a zstd-compressed
tar archive (`.tar.zst`), as a `zyx` array. Written for Figshare record 34481211 (MorphoDeep 3D test volumes),
whose archives hold a membrane volume `<stem>_M.tiff` and its instance masks `<stem>_S.tiff` per sample. The
other TIFF reader for `.tar.zst` members, `tiff-npy-tarzst-member-i668`, reads one page per file and refuses
these; the walk of the archive and the zstd decoder here are that snippet's, unchanged.

- **URL.** Exactly one per array: the archive's plain URL. The member is named by a param, not by
  `<url>::<member>`, because `io` reads `::` as a zip member.
- **`member`** (needed): the full name of one TIFF in the tar, e.g.
  `CONF-Caenorhabditis-Elegans/membrane/ValidationGroundTruth/WT_Sample1_090_M.tiff` (a leading `./` of a name
  is dropped). The walk of the archive stops at that file. One member is one array: a raw and its label are two
  arrays of the same archive, which share one walk.
- **Choosing `member`: the listing.** Bind the archive's URL with no `member`. `open_array` then fails, and
  `harness smoke` shows its error, which says what the archive holds as far as it was walked: each folder with
  its number of files, their extensions and sizes; the files by name with their sizes (the first 100); and the
  text of the first `.md` or `.txt` member of at most 8 KiB. A name that is not in the archive fails with the
  same listing. Nothing else is needed: the names say which mask belongs to which volume (here the stem before
  `_M` and `_S`).
- **`ids`** (optional, labels): `true` where the file stores label ids as floats. The array is then of the
  signed integer type of the same width (float32 as int32, float64 as int64), and a read that meets a value
  that is no whole number, not finite or too large raises; nothing is rounded. On a file of an integer or
  boolean type it changes nothing, so it can be set on every label. Whether it is needed is in the error: a
  label opened without it on a float file is refused by the harness with `dtype float64 is not an integer
  type`. A raw never takes it: it is presented in the type the file stores (the membrane volumes of the sample
  archive are float64 and stay float64).
- **`limit_mib`** (optional): stops the walk once that many MiB of compressed bytes were decoded. It bounds a
  listing: the first files of a 1.3 GB archive are seen for `limit_mib: 64` and not for the whole archive. With
  a `member` that the walk has not reached by then, open fails with the listing so far.
- **Files.** A TIFF or BigTIFF of either byte order whose pages are all grey (one sample per pixel; boolean,
  integer or float), of one shape and one sample type: page k is z plane k. Where a page's strips are
  uncompressed and lie one after the other, as tifffile writes them, a read takes the rows asked for out of the
  stream. A compressed, tiled, predicted or scattered page is decoded whole by tifffile, one page held at a
  time. A file with one directory whose data is a whole stack (ImageJ's `images=N` above 4 GB, tifffile's
  `truncate`) is read as N planes stored one after the other. Refused, with what the file says: colour pages,
  pages of several shapes or types, an ImageJ hyperstack or OME-TIFF with more than one channel or time point,
  a tifffile description whose shape has more axes than z, y, x or names its first axis T, C or S.
- **Voxel size.** What the file states, else `None`: an OME-TIFF's `PhysicalSizeX/Y/Z` with their units; an
  ImageJ file's X/YResolution in its `unit` and `spacing` for z; X/YResolution of a file without ImageJ
  metadata whose ResolutionUnit is centimetre (y and x only). Pixels per inch are a print resolution and are
  not taken. The volumes of record 34481211 carry resolution tags of 1/1 without a unit, so theirs is `None`.
- **Pairing.** A label array pairs with the raw array the binding names; the snippet does not compare names.
  The harness checks that both have one shape.
- **`access`** is `plane`: a read costs the decompressed stream up to the planes of its box.

## How the archive is read

A `.tar.zst` has no index, and a zstd frame can only be entered at its first byte: a member is reached by
decompressing everything before it. The compressed bytes come through `io.open`, 32 MiB at a time, are cached
by `io` and count against the job's byte cap. The decompressed stream is never held: it is produced a piece of
about 16 MiB at a time, and the decoder's state is kept every 64 MiB of output (the frame's window each, 2 MiB
in the archives of this record), so a plane is read again by decoding at most the 64 MiB before it, not the
archive. The arrays of one job share one walk, which goes as far as the furthest member wanted.

Opening an array reads every TIFF directory of its member and none of its pixels. tifffile writes each page's
directory in front of that page's data, so the directories lie throughout the member, and reading them
decompresses the member once (0.2 s for a 156 MB volume here). What a member's directories say is kept, so a
second open of the same member in a job costs nothing.

The harness environment has no streaming zstd decoder, only `imagecodecs.zstd_decode`, which decodes a complete
frame. The frame is therefore cut into pieces, each decoded as a frame of its own that first restores what the
earlier blocks left behind (window, repeat offsets, Huffman table); `snippet.py` says how at its top, and
`tiff-npy-tarzst-member-i668`'s README at more length.

## Tested on

`test_CONF-Caenorhabditis-Elegans_01.tar.zst` of Figshare record 34481211
(`https://ndownloader.figshare.com/files/70086387`, 71,681,770 bytes, 1.95 GB decompressed): 10 membrane volumes
(256 pages of 356 x 214, float64, uncompressed) and 10 mask volumes (uint16, 99 to 548 ids each). The example
binding reads all 10 pairs; `harness smoke` fetches the archive once (71,681,770 bytes). Five members, the first
and the last among them, were compared with tifffile's reading of the same files from the archive decompressed
by the `zstd` program: equal on every region tried and on a whole volume. Compressed pages (deflate, LZW with
predictor), big-endian and multi-strip files, tiled pages, ImageJ and OME metadata, a stack under one directory,
float ids and the refusals were tested on archives built for the purpose, not on files of the record. The
record's other 16 archives were not opened.

## Known limits

- **Large archives cost what lies before the member**, in every job (`io` caches the bytes within a job). The
  Phallusia archives of record 34481211 are about 1.2 GB each; their last pair costs the archive. There is no
  start offset: nothing in a zstd frame says where a block begins.
- **A frame that never sets all three FSE tables in one block** for 4096 blocks in a row is refused with an
  error that says so; a frame that needs a dictionary is refused. The frame's checksum is not verified.
- **Memory.** One kept state per 64 MiB of output, each the size of the frame's window (2 MiB here; 8 MiB or
  more for an archive written with a larger one).
- One member is one volume of one channel and one time point. Channels, time series and a stack of one file per
  plane are not read (for the latter, `tiff-npy-tarzst-member-i668`).
- A label is presented with the ids the file holds. `ids` converts the type and nothing else.
