# jpeg-png-7z-glob-krokicki-11

Reads the members of a **7z archive** chosen by a glob, one image per member, JPEG or **palette PNG**, and
presents them as one array: one member per z plane, or no z axis for a single member. It exists for datasets
published as a `.7z`, which the zip and tar.gz snippets cannot open (`BadZipFile`), and reads images the way
`jpeg-palette-png-glob` does: the format is taken from each member's first bytes, not its name.

- **URL and `members`.** `urls` is the one plain URL of the archive. `members` (required) is a glob over the
  full member names (`fnmatch` syntax, case-sensitive; `*` also crosses `/`), or one member's full name. The
  matches are sorted by name. A `<url>::<member>` URL is refused: that form is a zip member's address, and the
  harness would try to read the archive as a zip (`harness fetch` expands it through the zip directory).
- **The 7z container** is parsed here, over the standard library's `lzma` (no `py7zr`): the signature header,
  the header (plain or packed, as 7-Zip writes it), folders, the streams packed in each folder with their sizes
  and CRC32s, and the file names. Directories and empty files have no bytes and are not members. A folder is
  unpacked when it has one coder, **Copy, LZMA or LZMA2**; a wanted member in any other folder (a BCJ or Delta
  filter chain, PPMd, BZip2, Deflate, AES encryption) raises at open with the codec ids. Folders the glob does
  not touch may be anything.
- **Cost: the whole archive, then each folder once per array.** A 7z folder is one compressed stream that can
  only be unpacked from its first byte, and a *solid* archive is one folder for every member, so nothing can
  be read by range. `open_array` stages the archive with `io.fetch` (once per job, shared by the arrays of a
  binding) and unpacks to the array's first plane, for shape and dtype. `read` unpacks the member's folder
  forward from where the array's last read left it; the array's own members it passes are kept as stored
  (encoded bytes, 1 GiB at most per array, the oldest dropped first), so a plane behind that place comes from
  memory and a folder is unpacked once per array whatever order the planes are asked in. Only a member that
  was dropped starts its folder again. Every member read is checked against the archive's CRC32.
- **JPEG.** Read with `imagecodecs`, values unchanged. A grey JPEG is `zyx`; a colour JPEG is `zcyx`, `c` in the
  decoder's sample order (R, G, B). `palette` is refused. JPEG is lossy: fit for raw images, not for class ids.
- **Palette PNG.** Colour type 3, bit depth 1, 2, 4 or 8, interlaced or not; one `uint8` plane (`zyx`).
  `palette` is required and says which value a pixel gets:
  - `palette: index`: the stored palette index, whatever colour the palette gives it.
  - `palette: grey`: the palette colour of the pixel's index, as one grey value. Every index **the file uses**
    must have a colour with R = G = B and must be opaque (no `tRNS` alpha below 255), else decoding it raises
    with the index and its colour. Unused palette entries are not looked at.

  Choose `index` when the indices are the class ids and the palette only colours them (a VOC-style class map),
  `grey` when the label values are the colours a viewer shows (a black/white mask saved with a palette). The
  indices are not recovered from decoded colours: the file's `IDAT` chunks are decoded by libpng under a
  greyscale `IHDR` of the same size and bit depth, which undoes row filters and interlacing and returns the
  samples; for a palette file the samples are the indices. libpng spreads 1/2/4-bit grey over 0..255, which is
  divided out again (exact), and a remainder raises.
- **`pair_members`, `pair_suffix`: pairing by stem.** Without them, planes are in name order. With
  `pair_members` (the `members` glob of the array this one pairs with, in the same archive), plane k is the
  member whose stem, less `pair_suffix`, equals the stem of the k-th member, by name, that `pair_members`
  matches. A stem is the member name without directories and without its last extension. Open fails unless the
  stems pair one to one: a member without a partner on either side, a stem that does not end with
  `pair_suffix`, or two members with one stem on either side all raise, with counts and the first names. Put
  them on the label and leave the raw in name order. The check costs nothing beyond the header.
- **Members of one array** must all decode to the first member's shape and dtype; one that differs raises at
  `read`.
- **Access.** `plane`: one member is one z plane, and any region of it costs the whole member. The last decoded
  member is kept, so the three `c` planes of one JPEG decode once.
- **dtype.** `uint8` for palette PNG; the decoder's for JPEG (`uint8`). **Voxel size:** `None`; JFIF density and
  `pHYs` describe print size.

## Known limits

- Only JPEG and palette PNG members. A grey, RGB or alpha PNG raises with its colour type and bit depth; TIFF
  is not read.
- One archive per array, in one file: no multi-volume archives (`.7z.001`), no archive whose header keeps its
  folders or names in an external stream, no encrypted header. `pair_members` pairs within the same archive.
- The whole archive is fetched before anything is read, so a job's byte cap must cover it.
- The first read of a plane late in a solid folder unpacks everything before it (here: 234 MB of JPEGs before
  the first mask, a few seconds). An array whose stored members pass 1 GiB keeps the latest 1 GiB; reading it
  backwards then unpacks the folder again.
- liblzma takes LZMA streams with `lc + lp <= 4` only (7-Zip's own settings are within that).
- Stems are compared without directories, so two paired members with the same name in different folders raise
  rather than pair; such a set needs one binding entry per folder.
- A crop holds one `c` plane (the harness samples a plane per crop), so a colour JPEG yields single-sample
  crops.
- Chunk CRCs of the PNG are checked by libpng for `IDAT` only; `PLTE` and `tRNS` are read as stored.

## Example

`examples/zenodo-21501303-rice-stem-cross-sections.yaml`: brightfield images of hand-cut rice stem
cross-sections stained with phloroglucinol-HCl, with class masks made from LabelMe polygons. `dataset.7z`
(210 MB) is a solid archive: one LZMA2 folder (16 MiB dictionary) of 264,779,427 bytes holding 686
`dataset/JPEGImages/<stem>.jpg` and then 686 `dataset/SegmentationClass/<stem>.png`, its header packed with
LZMA; all 1,372 member CRC32s pass. Raw is `zcyx` (686, 3, 2748, 3584) `uint8`; the label is `zyx`
(686, 2748, 3584) `uint8` with `palette: index`, paired to the raw by stem (the 686 stems are the same on both
sides). Every mask is an 8-bit palette PNG with the PASCAL VOC palette and uses exactly the indices 0..4:
0 background (black), 1 small vascular bundle (128, 0, 0), 2 cavity (0, 128, 0), 3 large vascular bundle
(128, 128, 0), 4 stem (0, 0, 128). Which index is which class was read off the masks (index 2 fills the hollow
centre, 4 is the ring of tissue around it, 3 the larger bundles inside the ring and 1 the small ones on its
outer edge), since neither the archive nor the record states the ids. The z axis is a stack of independent
images, not a volume. The images carry a burnt-in red `500µm` scale bar (259 px long in the three images
looked at); the snippet reports no voxel size, since no file metadata gives one. The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
