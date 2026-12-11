# tiff-7z-member-krokicki-123

Reads **one TIFF member of a 7z archive**: a grey stack with one page per plane, as ImageJ saves a volume. It
exists for datasets whose volumes are published inside `.7z` archives; `jpeg-png-7z-glob-krokicki-11`, the
catalog's other 7z reader, takes one JPEG or PNG per plane and unpacks each member whole, which a 2 GB TIFF
does not allow.

- **URL and `members`.** `urls` is the one plain URL of the archive (a `<url>::<member>` URL is refused: that is
  a zip member's address). `members` is the member's full name, or a glob over the member names (`fnmatch`
  syntax, case-sensitive; `*` also crosses `/`) that matches exactly one. It may be left out when the archive
  has one member. **How to choose it:** bind any value. When it matches nothing, matches several members, or
  is missing in an archive of several, the error lists the archive's members with their sizes (the first 20).
  No other tool is needed (`harness list` and `harness describe` do not open a 7z).
- **The 7z container** is parsed here, over the standard library's `lzma` (no `py7zr`), as in
  `jpeg-png-7z-glob-krokicki-11`: signature header, header (plain or packed), folders, the streams of each
  folder, file names. Directories and empty files are not members. The member's folder must have one coder,
  **Copy, LZMA or LZMA2**; any other (BCJ or Delta filter chains, PPMd, BZip2, Deflate, AES) raises at open
  with the codec ids. Folders of other members may be anything.
- **Reaching the member's bytes.** A 7z folder is one compressed stream (a solid archive is one folder for
  every member), so nothing can be had by range and the archive is staged whole with `io.fetch`, once per job.
  The member is not unpacked whole. An LZMA2 stream is a row of chunks, each with a short header giving its
  packed and unpacked size and whether it starts with an empty dictionary; 7-Zip starts such a block every
  few hundred MiB (every 384 MiB in the example). `open_array` walks the chunk headers up to the member's end
  (6 bytes read per chunk, nothing unpacked: 0.1 s for the example's 100,894 chunks) and keeps those restart
  points. A read unpacks from the restart point before the bytes it needs. Each array keeps its decoder and
  the last 512 MiB it unpacked, so a read ahead continues where the last one stopped, a read within the kept
  bytes costs nothing, and only a read behind them or beyond the next restart point starts a decoder again.
  An LZMA folder (or an LZMA2 stream written as one block) has one restart point, its first byte: it still
  reads correctly, each jump backwards unpacking from there. A Copy folder is read in place.
- **The TIFF** is parsed by tifffile through a seekable view of the member's bytes: classic or BigTIFF, either
  byte order. It must be one image series whose axes are z and c before y and x: `zyx`, `zcyx`, `czyx`, or
  `yx`/`cyx` for a single plane. The pages of a multi-page file that names no axis are taken as z. A file with
  a time axis or with colour samples (RGB), and a file of several series, raise with the axes and shapes found.
  When the planes are uncompressed and lie one after another (every ImageJ stack, including those over 4 GB
  that have one IFD), a region is read as the bytes of its rows in each plane. Otherwise (compressed pages,
  IFDs between the planes) each page asked for is decoded whole by tifffile and the last one is kept.
- **Values** are the stored samples in the file's dtype, in native byte order; nothing is scaled or inverted.
- **Voxel size.** From ImageJ calibration only: the description's `unit` (nm, um, micron, mm, cm, m, inch)
  with the X and Y resolution tags (pixels per unit) for x and y, and `spacing` for z. A file without a known
  unit gives `None`; an uncalibrated axis is left out. Other TIFFs' resolution tags are print sizes and are
  not read.
- **Access.** `plane`: the cost of a read is reaching its plane, so several crops of one plane are cheap.

## Known limits

- Bytes: the whole archive is fetched whatever member is read, so the job's byte cap must cover it (the example
  needs 4,978,479,596 bytes for its two archives).
- Time: unpacking runs at 35 to 105 MB of output per second on the example's raw data, and a read that
  restarts unpacks up to one block before its bytes: 3.8 s for a first read 397 MB into a block, 7.4 s for
  one 261 MB in; the highly compressed label archive takes 0.1 to 0.3 s. `open_array` reads the TIFF's second
  IFD, which ImageJ writes after the pixel data, so opening costs one such read at the member's end: 0.1 to
  12 s per raw of the example, 0.1 to 1.2 s per label. An archive written as one block (no restart points)
  costs unpacking from the folder's first byte for every jump backwards.
- Memory: an array that is being read holds its decoder, which allocates the folder's dictionary (384 MiB in
  the example), and up to 512 MiB of unpacked bytes. At most four arrays hold these at a time (the four last
  read, across all arrays of the job); another array's read makes the least recently used let go, and its
  next read restarts. One open file handle per array is held for its lifetime.
- The archive's CRC32 of the member is not checked: that needs the member unpacked whole. (For the example it
  was checked once by hand, see below.) Damaged packed bytes that LZMA notices raise at the read.
- One member per array. A volume stored as one TIFF per plane in a 7z is not read; nor are multi-volume
  archives (`.7z.001`), archives whose header keeps folders or names in an external stream, or encrypted ones.
- liblzma takes LZMA streams with `lc + lp <= 4` only (7-Zip's own settings are within that).
- A compressed or tiled TIFF is decoded a page at a time, whole.

## Example

`examples/zenodo-5034192-zebrafish-xray-histotomography.yaml`: X-ray histotomography of PTA-stained 5 dpf
zebrafish (Zenodo 5034192). Both archives are solid: one LZMA2 folder with a 384 MiB dictionary and a block
start every 402,653,184 unpacked bytes.

| archive | packed | unpacked | members |
|---|---|---|---|
| `5dpf_1-5_axial_8bit_reconstructions_fig6,8_tiffs_chenglab.7z` | 4,968,961,345 | 7,785,722,359 | `5dpf_<n>_axial_8bit_chenglab.tif`, n = 1..5 |
| `5dpf_1-5_axial_8bit_brain_region_segmentations_fig7,8,9_tiffs_chenglab.7z` | 9,518,251 | 8,273,462,379 | `brain_region_segmentations/5dpf_1_Manual_Seg.tif`, `.../5dpf_<n>_Registered_Seg.tif`, n = 2..5 |

Every member is a big-endian ImageJ stack (1.52), uncompressed, one strip per page, with no calibration:

| fish | raw | label |
|---|---|---|
| 1 | `zyx` (2048, 1000, 800) `uint8` | `5dpf_1_Manual_Seg`: `zyx` (**1330**, 1000, 800) **`uint16`** |
| 2 | (2048, 1000, 900) `uint8` | (2048, 1000, 900) `uint8` |
| 3 | (2048, 700, 800) `uint8` | (2048, 700, 800) `uint8` |
| 4 | (2048, 900, 1000) `uint8` | (2048, 900, 1000) `uint8` |
| 5 | (2048, 800, 800) `uint8` | (2048, 800, 800) `uint8` |

The binding pairs fish 2 to 5. **Fish 1 is read but cannot be paired:** its manual segmentation has 1330
planes and its reconstruction 2048, and no file says where the 1330 lie, although the README calls the
segmentations "in the same space as reconstructions". The label values are region ids (0 background; ids
between 1 and 103 on the nine planes looked at per volume); neither the files nor the README say which id is
which brain region. On the middle plane of each bound pair the raw is brighter inside the labelled regions
than outside (means 83/47, 95/27, 102/51, 110/55), as PTA-stained brain tissue against its surroundings is.

Checked on the real archives: `5dpf_2_axial_8bit_chenglab.tif` and `5dpf_2_Registered_Seg.tif`, read whole
through the reader's stream across their restart points, have the CRC32 the archive records; 12 random byte
ranges of each from a fresh stream, and 4 random planes and crops of each array, equal the extracted member
and `tifffile.imread` of it. On synthetic archives (LZMA2 with many blocks and with one, LZMA, Copy, several
folders; ImageJ stacks of both byte orders, a `zcyx` hyperstack, plain multi-page, LZW pages, one page), 780
random regions (ints, slices, steps, negative indices) equal numpy indexing of `tifffile.imread`.

`harness smoke` on the binding: `ok`, no warnings, 4,978,479,596 bytes fetched in 26 min (Zenodo answered many
of the range requests of the large archive with 429, which `io` waits out). `harness crop --n 4` from the
cache then took 71 s, and in the overlay of a crop placed on an annotation the region outlines follow the
tissue boundaries of the fish's head.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
