# png-rar5-object-folders-i950

Reads **instance labels kept as one PNG mask file per object, the files of one frame in one folder**, members of
one **RAR 5 archive** at a plain URL, as one array: one folder per z plane, each plane the folder's files merged
into object ids (`zyx`).

It exists because the catalog's readers of per-object mask files (`png-object-masks-glob` and the like) open zip
and tar containers, and its RAR 5 PNG readers (`png-rar5-glob-i525`, `png-rar5-paired-value-masks-i422`) make
every file a plane of its own. No dependency on the allowlist reads RAR and a snippet may not run `unrar`, so
the snippet carries its own RAR 5 reader, headers and decompression (the one of `png-rar5-glob-i525`).

- **URL.** One url: the archive's plain URL. A `<url>::<member>` url is refused (a zip member's address).
- **`members`** (needed): a glob over the full names of the object files (`fnmatch` syntax, case-sensitive, `*`
  also crosses `/`, names may hold spaces), e.g. `Data Set/Subset-B/S_0001/*/*.png`. macOS sidecars are left
  out. Every match must be a PNG.
- **Planes.** Every folder that holds matched files is one plane; the folders come in the order of their full
  names, runs of digits compared as numbers. With `frames` the planes are the frames instead (below). A folder
  that holds no file is not seen: the archive's file headers are what is read.
- **Ids.** A file's object id is the **last number in its name** without extension: `S_0001_0001_0007.png` is
  7. Where the file's name starts with its folder's name the number is read behind it, so a misnamed
  `S_0001_0026/S_0001_0026-0010.png` is 10 and `S_0003_0013/S_0003_001311png.png` is 11, not 1311. The id is
  taken as it is, never renumbered: files that number an object alike in every folder (a track) give it one
  id along z. Open raises, naming the files, for a file without a number, for the number 0 (the background),
  and for two files of one folder with the same number.
- **Two masks on one pixel.** The pixel gets the **higher id**: the files of a folder are laid down by rising
  id. Nothing records that the lower id was there too.
- **What counts as object.** A file is a mask of its whole frame, of two values with a few pixels off them.
  A pixel belongs to its file's object where every one of its samples (one of a grey file, three of an RGB
  file) is at least `object_min`, and is background where every sample is at most `background_max`. A pixel
  that is neither **raises at read** with its file, values and position, so a file that is no such mask is
  noticed and nothing is thresholded silently. Both params are needed.
- **`frames`**: the glob of the image files the labels pair with, i.e. the raw array's own `members` (same
  archive), e.g. `Data Set/Frames from original videos/S_0001/*.png`. The array then has one plane per frame,
  in the order of the frames' full names with digit runs as numbers (the order `png-rar5-glob-i525` gives its
  planes), and a folder is the plane of the frame whose file name without extension is the folder's name. Only
  the frames' names are read. Open raises when
  - a folder has no frame among them (its objects would have no plane);
  - a frame has no folder: the error names those frames. **`unlabelled: N`** then gives each of the N a plane
    of 0; any other number raises again. Such a plane says "no object marked", which a reader of the array
    cannot tell from a frame known to hold none, so the binding states the number and its reason.

  Without `frames` the array is the folders alone and pairs with a raw only where that has the same files.
- **`staged`**: `true` takes the archive whole with one `io.fetch`. Default: by range, see *Bytes*.
- **Files.** 8- or 16-bit grey or RGB PNGs, interlaced or not, decoded by libpng (`imagecodecs`), all of one
  kind and of one height and width (a file is a mask of its frame, not a cut-out; other sizes raise at open
  with each size and its files). Palette PNGs, alpha, samples of 1, 2 or 4 bits and a transparent colour
  (tRNS) raise and say what the file is.
- **Array.** `zyx`, `uint16` (`uint32` where an id is over 65535), 0 = background. **Voxel size** `None` (a
  PNG's pHYs is a print density; not read). **Access** `plane`: a PNG is one deflate stream, so any region of a
  plane costs the folder's files whole; the plane merged last is kept.

## Choosing params

No other tool has to look into the archive (`harness list` and `harness describe` do not read RAR); each error
lists the choices.

- `members`: leave it out and the error lists the archive's folders of folders as ready globs:
  `'Data Set/Subset-B/S_0001/*/*.png' (45 folders, 1476 files), 'Data Set/Subset-B/S_0003/*/*.png' (38 folders,
  744 files), ...`. A duplicate id names the two files; narrow the glob to leave the extra one out.
- `frames`: the `members` of the raw this label pairs with. A glob that matches nothing lists the archive's
  folders with their file counts.
- `unlabelled`: give the two globs. If frames lack a folder the error names them and the number to give.
- `background_max`, `object_min`: leave both out once. Open decodes every matched file and raises with each
  stored value, how many pixels and files hold it, the pixels whose three samples differ, the widest gap
  between the values and the two numbers that gap gives:
  `... 0: 543601967 px in 1476 files; 1: 1630 px in 472 files; ... 11: 1 px in 1 file; 234: 5 px in 3 files; ...
  255: 367202 px in 1476 files. Their widest gap is between 11 and 234 ... set params.background_max to 11 and
  params.object_min to 234`. The counts decide: two values that nearly all pixels have and a few pixels close
  to each is such a mask. Many pixels far from both values (see S_0003 below) is something else; the gap is
  then no answer, and what those pixels are has to be looked at.

## Bytes

By range (`io.open`, 1 MiB blocks): open reads the archive's headers (the copies in the quick open record at
its end, and the headers the record lacks where they lie) and the packed bytes of every matched object file,
for its PNG header; `read` the files of the planes asked for, from the same blocks. For the example
`harness smoke` fetched 128,412,101 of the archive's 1,420,257,733 bytes in one minute, raw and label
together; the listing of its 159,192 members is most of that and is shared by the arrays of a job. A host
without Range raises `NeedsFetch` and the archive is staged whole.

## The RAR 5 reader

As in `png-rar5-glob-i525`, unchanged: the signature and the headers with their CRC-32 (main, file, service,
end; from the quick open record's copies where it has them); stored members read where they lie; compressed
members (methods 1 to 5, compression version 0) unpacked by an implementation of RAR 5's LZ77 with Huffman
codes and its delta, x86 and ARM filters; every member read to its end is compared with the CRC-32 of its
header. Refused with the reason: RAR 4, multi-volume, encrypted headers, and for a chosen member solid packing,
encryption, compression version 1, links, a missing CRC-32.

## Known limits

- One id per pixel: where objects overlap, the lower id loses those pixels.
- Ids are the files' numbers. Whether a number is the same object in the next folder is the dataset's
  matter; the snippet does not track. A misnumbered file is a wrong id.
- A pixel is judged by two bounds; there is no other rule (no colours as classes, no connected components).
  The bounds are checked per plane at read, not at open (only leaving them out decodes every file at open).
- An `unlabelled` plane is 0, as a frame without objects would be.
- Open unpacks every matched file (for its PNG header): 1.2 s for the example's 1,476 files from a local
  copy. Reading a plane unpacks and decodes each of its files whole (about 20 ms a file, pure Python
  unpacker), and holds one decoded file and the plane in memory.
- Tested on real data: one archive, not solid, 8-bit RGB PNGs that are not interlaced, every member compressed
  with method 3. Grey and 16-bit files, `unlabelled`, ids over 65535, the refusals, a host without Range,
  `staged` and a damaged member were exercised on synthetic RAR 5 archives of stored members.

## Example

`examples/figshare-15074253-svia-sperm-videos-images.yaml`: SVIA / MIaMIA-SVDS (figshare 15074253), sperm
microscopy videos. One archive `Data Set.rar`, RAR 5, not solid, 1,420,257,733 bytes, 159,192 files. Subset-B
(tracking ground truth) covers 10 of the 101 videos: `Data Set/Subset-B/S_VVVV/S_VVVV_FFFF/S_VVVV_FFFF_NNNN.png`,
25,966 files in 451 frame folders, one folder for **every** frame of those 10 videos and no folder without a
frame (from the archive's headers). Each file is an 8-bit RGB PNG of its frame's size, 528 x 698.

The binding reads video **S_0001**: raw `png-rar5-glob-i525` on its 45 frames, `[45, 3, 528, 698]`; label this
snippet on its 45 folders (1,476 files, 30 to 39 per folder, 470,572 packed bytes), `[45, 528, 698]` `uint16`,
ids 1 to 46.

- **Values** (survey of the 1,476 files): 0 on 543,601,967 px and 255 on 367,202 px; besides them 1 (1,630 px
  in 472 files), 2 (117), 4 (16), 6 (4), 9 and 11 (1 each), and 234 (5), 236, 237, 241 (1 each); nothing from
  12 to 233. Two pixels have unequal samples, `[1, 2, 1]` and `[2, 2, 1]`. Every pixel off 0 and 255 touches
  its file's object: they are edge pixels. `background_max: 11`, `object_min: 234`: the dark ones are
  background, the 8 near-white ones object.
- **Ids are tracks** in S_0001: NNNN is the same sperm from frame to frame. The centroid of an id moves 2.3 px between
  consecutive frames in the median, 13.1 px at the 99th percentile and 17.4 px at most (1,421 steps).
- **Overlap**: 261 pixels of the 45 planes are marked by two files (crossing sperm) and have the higher id.
- `S_0001_0026/S_0001_0026-0010.png` is object 10 of its frame, misnamed with a hyphen.
- Not every dark object of a frame has a mask: Subset-B marks the tracked sperm.

The 9 other videos of Subset-B are not bound; each binds the same way, with its own two globs. Read with
this snippet from the same copy of the archive (bounds as the survey's gap gives them), every plane of each
equals the reference described below:

| video | planes | files | ids | stored values | pixels under two masks | centroid step of an id, px: median / 99% / max |
|---|---|---|---|---|---|---|
| S_0001 | 45 | 1,476 | 1-46 | 0, 255 and the edge values above | 261 | 2.3 / 13.1 / 17.4 |
| S_0003 | 38 | 743 | 1-23 | 92 values, see below | 278 | 1.8 / 421.6 / 740.6 |
| S_0005 | 36 | 2,507 | 1-80 | 0, 255 | 1,062 | 1.4 / 14.4 / 232.7 |
| S_0006 | 26 | 1,834 | 1-79 | 0, 255 | 2,487 | 1.6 / 15.0 / 31.3 |
| S_0007 | 10 | 562 | 1-60 | 0, 255 | 3 | 1.4 / 14.2 / 17.8 |
| S_0008 | 90 | 4,468 | 1-69 | 0, 255 | 3,575 | 1.3 / 14.4 / 29.9 |
| S_0009 | 48 | 3,128 | 1-70 | 0, 255 | 862 | 0.6 / 11.4 / 74.3 |
| S_0010 | 32 | 2,343 | 1-81 | 0, 255 | 1,916 | 0.8 / 13.4 / 51.4 |
| S_0011 | 39 | 2,937 | 1-80 | 0, 255 | 660 | 0.8 / 12.0 / 18.8 |
| S_0012 | 87 | 5,967 | 1-83 | 0, 255 | 2,353 | 0.8 / 13.0 / 352.6 |

- S_0005 to S_0012 hold exactly 0 and 255 (`background_max: 0`, `object_min: 255`). 13 of their files mark no
  pixel (1 in S_0010, 3 in S_0011, 9 in S_0012); such an object is absent from its plane.
- The largest steps (S_0003, S_0005, S_0012) are a number that goes to another sperm in the next frame: the
  ids are tracks nearly always, not always.
- **S_0003 needs a decision the snippet does not make.** `S_0003_0013/S_0003_001311png.png` is a second copy
  of `S_0003_0013_0011.png` (the same pixels), so `*/*.png` raises for two files of id 11;
  `Data Set/Subset-B/S_0003/*/S_0003_????_????.png` leaves it out (743 files). Three files hold grey regions
  larger than their white object: `S_0003_0001_0004` (98 px of 148 to 230 beside 80 px of 255),
  `S_0003_0005_0001` (804 px of 141 to 230, 57 of 255) and `S_0003_0027_0007` (1,551 px of 87 to 170, 64 of
  255); the other files hold 0 to 27 and 255. The survey's gap (27 and 87) reads the grey as object; whether
  it is has to be looked at, and bounds that leave it between them raise at those three planes.

Tested from a downloaded copy of the archive: all 45 planes equal a reference built apart from the snippet's
array code (each folder's files decoded one by one, plane = the largest id among the files that mark a pixel).
`S_0001_0001` (38 files, 7,439 object pixels, the strays 1, 2, 4, 6) was read after `S_0001_0002`; for these
two planes the 76 files were decoded with zlib and numpy alone, without libpng, every PNG chunk CRC checked.
Every member unpacks to the CRC-32 of its RAR header. 256 x 256 regions and z ranges equal the whole planes.

`harness smoke` on the binding, by range from ndownloader.figshare.com (which redirects to Cloudflare R2): ok,
shapes `[45, 3, 528, 698]` and `[45, 528, 698]`, 128,412,101 bytes, 1 min; its one warning is that the record
gives the label's dtype as unknown. `harness describe --binding`: on the 5 planes measured 32 to 34 ids each,
every id one connected component, 1.9% to 2.4% of the pixels nonzero. `harness crop --n 4` made 4 crops; in
the previews the outlines lie on sperm heads.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
