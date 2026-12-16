# jpeg-png-sha256-manifest-krokicki-438

Reads a set of JPEG or PNG files whose paths are the lines of a **sha256 checksum list**, chosen from it by a
**path pattern**, one file per z plane. It is for a deposit whose folders cannot be listed (a Hugging Face
`resolve/<revision>/<folder>/` url is no directory index and answers 404, so no glob url can name the files) but
which ships a checksum list of its files. It does for JPEG and PNG what `tiff-csv-manifest-canvas-i291` does for
TIFF, with a checksum list in place of a CSV, and it checks every file it reads against the list's checksum.

- **URL.** One plain url: the checksum list, text with one `<64 hex digits>  <path>` per line as `sha256sum`
  writes it (the mark before the path a space or `*`; a leading `./` of a path is dropped; empty lines pass). No
  glob, no zip member, no query. Any other line raises with its number, and so does a path listed twice with two
  checksums.
- **`pattern`** (needed). Chooses the array's files: it is matched against the whole path as the list writes it.
  `*` is any run of characters inside one folder or file name and `?` one such character; neither crosses `/`.
  There is no `**` and no `[seq]`; every other character stands for itself. `data/*/images/*.jpg` takes the
  images of every split folder under `data/`. Left out, or matching nothing, the error lists what the list holds
  as the patterns that would choose each folder and extension, with their file counts (the first 24), e.g.
  `data/test/images/*.jpg (503), data/test/masks/*.png (503), data/train/images/*.jpg (3990), ...`: the pattern
  is chosen from that.
- **`partner`**. The pattern of the files the array reads *in place of* the selected ones:
  `data/*/masks/*.png` beside pattern `data/*/images/*.jpg`. It must have the pattern's wildcards, the same ones
  in the same order; each is filled with what the pattern's wildcard matched, so
  `data/train/images/pm_tc_000b.jpg` has the partner `data/train/masks/pm_tc_000b.png`. A selected file whose
  partner is not in the list raises, with the number of such files and three of them.
- **Order and pairing.** The selected paths, sorted as strings (by code point), are the z planes, whatever the
  list's line order. A raw and its label take the same `pattern`, `exclude`, `up` and `count`, and the label adds
  `partner`. Both then select the same files in the same order, and the label reads each one's partner: plane k
  of the label is the mask of plane k of the raw, by construction and not by two sorted listings happening to
  agree.
- **`exclude`**. A list of paths, or of patterns in `pattern`'s syntax: selected files matching one are left
  out. They are paths of the files `pattern` selects (the images), also on the array with `partner`, so the raw
  and its label take the same list. An entry that matches none of the selected files raises.
- **`up`**. Where the list's paths start: the listed paths are read below the folder of the list (`up` 0, the
  default: a list written by `sha256sum` in the folder it describes), or that many folders above it. A list at
  `<root>/metadata/checksums.sha256` that names `data/train/images/a.jpg`, meaning `<root>/data/train/...`, has
  `up: 1`. **How to choose it:** compare the list's own path with the paths it holds; the number of folders of
  the list's path that are not part of the root its lines start at is `up`. When the first selected file cannot
  be read (a 404), the error names the folder the paths were read below and says so. The files are always on the
  list's host, at or below a folder of the list's own url: a listed path with an empty, `.` or `..` segment or a
  leading `/` is not read, and other characters are percent-encoded.
- **`count`**. The number of planes after `pattern` and `exclude`. Open fails on another number, so a list that
  changed is noticed instead of shifting z.
- **Checksums.** Every file is compared with the list's sha256 before it is decoded; another checksum raises and
  names both. This is what ties the files to the list when the url names a branch (`resolve/main/`) that can
  move: a file that changed after the list was written is refused, never read as some other plane's content.
- **Files.** A file is what its first bytes say it is, whatever its name: an 8-bit JPEG (grey or 3 components,
  decoded to RGB by `imagecodecs`/libjpeg) or a PNG of 8 or 16 bits (grey or RGB). A palette PNG or a 1, 2 or 4
  bit PNG raises (the decoder would replace the stored indices by colours, or rescale the values). A PNG's alpha
  channel is left out when it is opaque everywhere and raises otherwise. A file with an Exif orientation of 2..8
  raises: its stored pixels are not the picture a viewer shows, and which of the two a mask was drawn on is not
  this snippet's to guess.
- **One shape.** The first file's header gives the array's height, width, sample count and dtype. Every other
  file must have the same; one that differs raises when it is read, with what it is, before it is decoded. There
  is no canvas: nothing is padded, cropped or resampled.
- **Axes.** Colour files are `zcyx`, `c` = R, G, B; grey files `zyx`. The z axis is kept for a single file. The
  planes are independent images; z is the order of the paths, not depth.
- **Values** are the decoder's, unchanged: a `uint16` mask PNG returns its stored ids. JPEG is lossy, so a JPEG
  is fit for raw images, not for ids.
- **dtype.** `uint8`, or `uint16` for a 16-bit PNG. **Voxel size:** `None`: a checksum list has none, and the
  density fields of a JPEG or PNG describe print size.
- **Access.** `plane`: one file is one z plane, and any region of it costs the whole file. Every file is staged
  whole with `io.fetch` into the dataset cache (the checksum is of the whole file). `open_array` stages the list
  and the first file and reads that file's header; no pixel is decoded there. `read` stages the file of each
  plane it is asked for, checks it, decodes it and returns the region. The last decoded file is kept, so the
  three `c` planes of one image decode it once.

## Choosing params

None needs a look into an image header or `harness describe`:

- `pattern`, `partner`: from the list's paths. Open without `pattern` and the error shows the list's folders and
  extensions with their counts; whether every selected file has its partner is checked at open.
- `up`: from where the list lies among the paths it names (above).
- `count`: the count the error shows for the pattern (summed over the folders it takes), or the number of planes
  open reports in the array's shape.
- `exclude`: only for a file a read refuses (another shape, a turned image); the error names its url, whose
  path below the root is the entry.

## Known limits

- The file urls are not binding urls: they are made from the list. `crop.json` and a stage's provenance name
  the list (with its validators), the binding's params and the plane index, not the file; the file of plane k is
  the k-th selected path in string order (its partner, with `partner`). `harness fetch` and the prefetch of
  `harness stage` stage the list alone; the files are staged when they are read. An offline job finds the list,
  the first file and every file an earlier job with that cache read, and raises `HostNotAllowed` at the first
  plane it has not.
- A file of another shape, sample count or dtype than the first shows only when its plane is read. `smoke`
  reads one plane; `harness describe --binding ... --planes N` reads N.
- Checksum lists only: the GNU `sha256sum` line format. A BSD-style line (`SHA256 (path) = ...`), an escaped
  line (`\` first, for a path with a backslash or newline) and other digests (md5, sha1) raise as lines that are
  not understood. No CSV, no parquet.
- One list per array, one image per file: no multi-page files, no pyramid levels, no TIFF. Samples are R, G, B
  or one grey sample; a 4-component JPEG and a PNG with real transparency raise.
- A crop holds one `c` plane (the harness samples a plane per crop), so a colour image yields single-sample
  crops.
- Each file is read whole into memory and costs a HEAD and a GET (and a redirect to the storage host where the
  hub keeps the file there). The list is parsed at every open.

## Example

`examples/hf-siuseven-cmfi-17-poterioochromonas-pseudomasks.yaml`: CMFI-17 v1.0 on Hugging Face
(`SiuSeven/cmfi-17-v1-0`), 4,996 brightfield fields of *Poterioochromonas malhamensis* cultures as RGB JPEGs of
1024 x 1360 with a `uint16` PNG of Cellpose pseudo-instance ids for each, in `data/{train,validation,test}/
{images,masks}/`. `metadata/checksums.sha256` lists 10,006 files, the 4,996 images and 4,996 masks among them.
The raw is `zcyx` (4996, 3, 1024, 1360) `uint8`, the label `zyx` (4996, 1024, 1360) `uint16`. Every plane of both
arrays was read once while the snippet was written (9,992 files, each matching its checksum, all of one shape);
what was measured is in the binding's `reasons`. The example binding's `snippets_commit` is the commit before this
snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a commit
that contains the snippet.
