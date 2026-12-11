# xradia-txm-volume-krokicki-160

Reads the image stack of one Zeiss / Xradia **TXM** file (`.txm`: the reconstructed volume of an X-ray microscope
scan, Xradia Versa / Ultra) as `zyx`, from a plain URL or a zip member.

## The file

A `.txm` is an OLE2 compound file (signature `D0 CF 11 E0 A1 B1 1A E1`, the container of old Office documents): a
small file system of storages (folders) and streams (files) in one file. No library on the allowlist reads it, so
the snippet does:

| part | what the snippet reads from it |
|---|---|
| header (512 B) | version 3 (512-byte sectors) or 4 (4096-byte sectors), where the directory and the mini FAT start, the first 109 entries of the DIFAT and where its chain goes on |
| DIFAT | the sectors that hold the FAT; its sectors past the header's 109 entries are read as far as a chain needs them |
| FAT | one uint32 per sector, the sector that follows it in its stream. A FAT sector is read when a chain first enters it, never the whole FAT |
| directory | 128-byte entries (name, storage or stream, first sector, size), a binary tree per storage; read whole at open |
| mini stream | streams shorter than 4096 B sit in 64-byte mini sectors inside the root entry's stream, chained by the mini FAT |

and of a TXM's streams it uses:

| stream | type | meaning |
|---|---|---|
| `ImageInfo/ImageWidth`, `ImageInfo/ImageHeight` | int32 | x and y size of every image |
| `ImageInfo/ImagesTaken`, `ImageInfo/NoOfImages` | int32 | how many images there are (ImagesTaken, or NoOfImages when that is 0 or missing) |
| `ImageInfo/DataType` | int32 | 5 = uint16, 10 = float32, little-endian |
| `ImageInfo/PixelSize` | float32 | micrometres per pixel |
| `ImageInfo/Angles` | float32 per image | the rotation angle each image was taken at; all equal in a volume |
| `ImageData<g>/Image<k>` | height × width values | image k, from 1; g = (k − 1) // 100 + 1, a hundred images per storage |

The array is `zyx`, shape (images, ImageHeight, ImageWidth), in the file's dtype. Image k is plane z = k − 1, and a
stream's rows are the rows of y in file order with x running fastest: **nothing is flipped, transposed or
reordered**. `voxel_size_nm` is PixelSize × 1000 for z, y and x (a reconstructed volume has cubic voxels), or null
when the file has no positive PixelSize.

Names are matched without case, as the container format says.

## Params

None. The binding gives one URL: the `.txm`, or `<zip url>::<member>`. Everything else is in the file.

When the file is not what the snippet reads, the error says what it is instead, so the match needs no other tool:

- not a compound file: the first eight bytes, as hex;
- a compound file without `ImageInfo/ImageWidth` (or Height, DataType): the names and sizes of what the `ImageInfo`
  storage and the file's root hold;
- a `DataType` other than 5 or 10: the code, and the byte sizes of the image streams against width × height;
- image streams that do not match the stated count: how many `Image<k>` there are without a gap, with ImagesTaken
  and NoOfImages;
- an image stream shorter than width × height × itemsize: its name and size;
- a projection series (below): the range of its angles.

## How it reads

- **By range** (`io.open`): opening reads the header, the directory and the handful of small `ImageInfo` streams,
  with the FAT sectors their chains pass through. A `read` follows the chain of each image it needs (cached per
  image) and reads the bytes of the rows from the first to the last asked for; the columns are cut from those
  rows. `access` is `plane`.

  Measured on `EPP120_HRS_ROI_1.txm` (2,004,459,520 B, version 4, 995 images of 1011 × 988 uint16, each a single
  run of 488 sectors) with the harness's 1 MiB cache blocks: open touches 65 blocks, because the directory's 69
  sectors are spread through the file as it was written (33 of the 478 FAT sectors are read); a 256 × 256 crop
  touches 2 to 3 more.
- **Whole** (`io.fetch`), when `io.open` raises `NeedsFetch`: a server that states no file size or serves no
  ranges, or a deflated zip member. The file is staged once and read in place the same way. `access` is `file`.

## Tested on

`opara-194-epp-bead-foam-ct-segmentation`: `EPP120_HRS_ROI_1.txm` against `EPP120_HRS_ROI_1_segmented.tif` (read
by `tiff-series-glob`), both `[995, 1011, 988]`.

- The grid was checked through the two snippets, on planes 50, 300, 700 and 940. Inside the specimen (label ≠ 0)
  the raw correlates with the label's 128 mask at r = 0.30 to 0.35 as read, and at r ≤ 0.03 with y flipped, x
  flipped, both, or the planes taken in reverse order; over z offsets −3 … 3 the peak is at 0. A crop's overlay
  shows the label outlines on the cell walls.
- The label's values there: 0 where the raw is about 0 (outside the reconstructed cylinder), 128 on the brighter
  voxels (the walls), 255 on the darker ones (the cell volume).
- The `.txm` states a pixel size of 1.00435 µm; the TIFF's ImageJ calibration says 1.0024 µm.
- `opara.zih.tu-dresden.de` (DSpace 7) answers `HEAD` with no `Content-Length`, so the harness's `io.open` raises
  `NeedsFetch` and the file is fetched whole (2.0 GB), although the server answers a ranged GET with 206 and a
  `Content-Range` that states the size. The range path above was measured on the fetched file and is tested on
  synthetic files over the harness's range server; on this host it is not reached.
- While testing, the host at times answered a `/content` URL with a 302 to its home page, and cut long bodies
  short. A whole fetch has no size to check there, so the home page (463,627 B of HTML) was once staged as the
  file; the snippet then fails at open with `not an OLE compound file ... the file starts with 3c 21 44 4f 43 54
  59 50 (b'<!DOCTYPE html>...')`, which is the host's answer and not the dataset's file. A rerun reads the file.

## Limits

- `DataType` 5 (uint16) and 10 (float32) only; other codes are refused with what the file states.
- A projection series (`.txrm`: the same container, one image per rotation angle) is refused: its third axis is an
  angle, not z. It is told from a volume by `ImageInfo/Angles`, which differ from image to image there (by more
  than 0.001) and are all equal in a volume. A file without that stream is read as a volume.
- Only the `Image<k>` streams are read. Reference images (`ReferenceData/Image`), mosaic tiling and the
  reconstruction and acquisition settings are not used; a mosaic `.xrm` would come out as its tiles stacked along
  z.
- Images are numbered from 1 without a gap; a file whose count differs from ImagesTaken / NoOfImages is refused.
- A stream's size beyond width × height × itemsize is ignored (none seen).
- Opening by range reads the whole directory, which a writer spreads through the file; for a file of a few
  thousand entries that is some tens of MiB at open, and a few MiB per crop after it.
- Compound files with a byte order mark other than little-endian, or sector sizes other than 512 B (version 3) and
  4096 B (version 4), are refused. No transacted or encrypted storage is handled.
