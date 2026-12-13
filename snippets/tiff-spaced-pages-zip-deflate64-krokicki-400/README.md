# tiff-spaced-pages-zip-deflate64-krokicki-400

One multi-page TIFF whose **pages are evenly spaced** in the file, opened without a walk of its IFDs. The TIFF is
a plain url or a zip member (stored, Deflate or **Deflate64**). Written for Zenodo record 15875786 (issue #400):
ten *Chlamydomonas* cryo-ET tomograms `Tomo_<n>.tiff` and 52 binary segmentations in `<n>_binaries.zip`.

## The layout it reads

The files of this record are classic little-endian TIFFs of 512 uncompressed 1024 x 1024 pages, written page by
page: a page's pixels, then its IFD with the arrays its tags point to (the resolutions, 128 or 512 strip byte
counts and strip offsets), then the next page's pixels.

```
Tomo_50.tiff   8 B header | pixels 0 (1,048,576 B) | IFD 0 + arrays (994 B) | pixels 1 | IFD 1 + arrays | ...
               first IFD at 1,048,584, the next 1,049,570 B on; 8 + 512 x 1,049,570 = 537,379,848 B
Tomo_167.tiff  float32: first IFD at 4,194,312, the next 4,197,602 B on; 8 + 512 x 4,197,602 = 2,149,172,232 B
```

A TIFF reader that walks the chain of IFDs to count the pages makes one range request a page here (the IFDs are
1 MiB apart), which zenodo.org answers mostly with 429. This snippet instead:

1. reads the header and the **first IFD**: width, height, dtype, where page 0's pixels are, and where the second
   IFD is. The distance from the first IFD to the second is the page spacing `step`;
2. takes the **page count** from the file's size: the pages that fit when page `k` has its IFD at
   `first IFD + k x step` and its pixels at `page 0's pixels + k x step`;
3. for a plain url, reads the **last IFD** where that puts it: it must describe a page of the same size and dtype
   with its pixels where the spacing says, and end the chain (no next IFD). A file with anything else at its end
   is refused at open;
4. on a read, **checks each page it touches against that page's own IFD**, once: the IFD must be at its place and
   state the same size and dtype, the pixel offset the spacing gives, strips that are one run, and the next IFD
   at its place. No pixel is returned from a page whose IFD does not say where it is. The rows asked for and the
   IFD are fetched in one read (they are at most a page apart), so a plane or a box costs one request.

Result: `zyx` (pages are z; `yx` for a one-page file) in the file's dtype in native byte order, `access: plane`.
A read returns the region asked for: for rows `a..b` of a page it reads those rows (and, the first time, the bytes
up to the page's IFD). Classic and BigTIFF headers, either byte order, unsigned, signed and float samples of 8 to
64 bits are read; an IFD may also lie before its pixels.

`voxel_size_nm` is `None`. These files state only `XResolution`/`YResolution` in pixels per cm, nothing for z,
and the values differ between files that share one grid (Tomo_50: 13,736,264 per cm = 0.728 nm; Tomo_167:
54,945,056 per cm = 0.182 nm), so the snippet does not pass them on as a voxel size.

## urls

One url per binding entry (the volumes differ in dtype; no glob):

- **a plain url**: read by range through `io.open`. Three requests at open (header, first IFD, last IFD), one per
  page read. A host that serves no ranges gets the file staged whole with `io.fetch`.
- **`<zip>::<member>`**: the snippet reads the zip's directory itself (Zip64 included) and gives the member's
  bytes to the same TIFF reader.
  - The **zip** is fetched whole with `io.fetch` when it is at most 64 MiB (the zips here are 3 to 16 MB: one or
    two requests, shared by all its members, and kept in the dataset cache), and read by range otherwise.
  - A **Deflate** (method 8) or **Deflate64** (method 9) member is inflated by the snippet: neither `zipfile` nor
    a library on the allowlist inflates Deflate64, and `io.fetch` of a Deflate member would stage it inflated
    (537 MB for each of these masks, which are 0.2 to 8 MB in the zip). Inflating is sequential, so the inflater
    keeps a restart point every 8 MiB of inflated data, at a block boundary (the stream position and the 64 KiB
    a block may copy from); a read continues where the last one stopped or restarts at the point before it.
    `open_array` inflates up to the first IFD only, and the last IFD is not read at open (it would cost the whole
    stream); it is checked like every other page when a read reaches the last page.
  - The first pass that reaches the member's end checks its size and CRC-32 against the zip's.
  - A **stored** member is read in place.

Measured on the record's files (pure Python inflater): `649_Membrane.tiff` (Deflate64, 826,089 B -> 537,379,848 B)
inflates end to end in 0.7 s, CRC-32 as the zip states; `Tomo50_Membrane.tiff` (Deflate, 4,587,986 B) in 2.8 s.
A plane of a label costs at most that the first time and the inflating from the restart point before it later.

## Params

None. Nothing has to be chosen: the file says its size, dtype and layout, and a file that does not fit raises.

## Errors

- A member that the zip does not hold: the error lists the zip's members with their method and size.
- A TIFF that is compressed, tiled, multi-sample (RGB), or whose strips are not one run: the error states what
  the first page has.
- Pages that are not evenly spaced (an ImageJ or tifffile stack with its pixels in one piece, pages of differing
  size, a file with something else at its end): refused at open where the first IFD, the file's size or the last
  IFD shows it, and otherwise by the read that touches the first page that is out of place; the error states
  what that IFD says and what the spacing expected. `tiff-zip-member-krokicki-17` reads such files, walking
  every IFD.

## Limits

- One series, one sample per pixel, pages of one size: no channels, no pyramid levels, no OME or ImageJ metadata.
- A member of a zip larger than 64 MiB is inflated from range reads of the zip; its last planes need the
  compressed bytes of everything before them.
- A Deflate64 block can inflate to much more than its restart distance (87 MB in `649_Membrane.tiff`, long runs
  of zeros); it is held in memory while it is inflated.
- `harness fetch` cannot stage Deflate64 members (`io.fetch` of one raises); this snippet does not need them
  staged, only the zip, which its own `io.fetch` puts into the dataset cache.

## Tested on

`zenodo-15875785-chlamydomonas-cryoet-fig-segmentations`: all ten tomograms (nine uint8, Tomo_167 float32) and
all 52 label members (Deflate in zips 50, 167, 298, 909, 2162; Deflate64 in 649, 929, 2803, 2836, 2917) open as
zyx 512 x 1024 x 1024 and smoke reads a patch of each raw with its labels: 108,831,124 B from zenodo.org in
about 5 minutes, most of them waits on its rate limit (`harness smoke`, cap 5 GB). `harness crop --n 4` then made
four crops of Tomo_2162 with its membrane and Rubisco masks (28 MB more). Also checked on synthetic files over
the harness's range server: both byte orders, BigTIFF, uint8/int16/float32, one and many strips, IFD before and
after the pixels, one page, members stored, Deflate and Deflate64 read back exactly in random plane order, and
the refusals above.
