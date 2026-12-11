# png-tar-json-class-points-krokicki-138

Reads **PNG images that are members of one plain, uncompressed tar**, one member per z plane, and, as its label
form, the **points of one class from the JSON file written beside each PNG**. Written for LUAD-MIT-25K
(`LUAD-MIT-25K.tar`: `LUAD-MIT-25K/patches/{train,test,external}_patches/<stem>.png` with `<stem>.json`, 2,291
pairs of 256x256 H&E patches and their mitosis and tumour nucleus points).

The label is a points table, not a mask: it says where each annotated object is, not which pixels it covers.

## The archive

- **URL.** One url, the tar's own (`https://.../LUAD-MIT-25K.tar/content`); the members are chosen by
  `params.members`, not by a `::` url, so `harness fetch` and `io.expand` take the tar as one file.
- **A tar has no index.** `open_array` walks the member headers from the first byte to the end, by range reads
  through `io.open` (GNU, pax and ustar headers, long names included; the standard library's `tarfile` parses
  them). io serves reads from 1 MiB blocks, so where the members are shorter than that, as here (PNGs of 52 to
  157 kB), the walk asks for **the whole archive once**: 288,231,424 bytes in 37 range requests, a window that
  doubles from 1 MiB to 32 MiB (four 8 MiB requests side by side) while the headers stay close together. A
  member longer than the window is skipped, not read (a jump starts again with one block), so a tar of large
  members costs about 1 MiB a member. Every array of a binding walks the tar again, from io's block cache: no
  further bytes within a job.
- **Not a tar.gz.** Nothing is inflated; a compressed tar raises `... is not read as a plain tar` after its
  first block. A server without Range or Content-Length gets the tar staged whole with `io.fetch`.
- A name written twice in the tar is its later entry, as tar extracts it. Links, directories and sparse files
  are not members. A leading `./` is dropped from names.

## Image form: `params.members` (and `count`)

- **Planes.** The regular members whose full name matches `members` (`fnmatch`, case-sensitive, `*` also crosses
  `/`), **sorted by name**; z is the file, also when there is only one.
- **Array.** `zcyx` for PNGs with more than one sample (RGB: c 0..2 = R, G, B; an alpha sample is kept as the
  last c), `zyx` for grey ones. 8-bit is `uint8`, 16-bit `uint16`, values as stored. A palette PNG or one of 1, 2
  or 4 bits raises: the decoder would replace or rescale its stored values.
- **One shape and dtype per array.** `open_array` reads the first 26 bytes (signature and IHDR) of every chosen
  member, decoding nothing. Members of more than one width, height, sample count or bit depth raise, listing each
  kind with its count and an example name, so the glob can be narrowed and the others bound as further arrays.
- **Access** is `plane`: any region of a plane costs its member, read from the tar by range and decoded whole.
- **Voxel size** is `None`: a PNG states none (see *Known limits*).

## Label form: the same `members` (and `count`), plus `params.class`

- **Files.** For each chosen PNG, the member of the same name with `.json` for the extension, in the same
  folder. A PNG without one raises at open (an image without a file is not an image without points). Give the
  label the `members` of the raw it pairs with: plane k of both is then the same file.
- **Layout.** A list of `{"coordinates": [x, y], "classification": "<class name>"}`, either bare or as the
  `annotations` of an object (whose other keys, `slide_metadata` here, are not used). LUAD-MIT-25K has both:
  166 files are objects and 2,125 are bare lists. Anything else raises, naming the keys the file or the
  annotation has instead.
- **Placement.** `coordinates` are pixels of the PNG, x to the right and y down from the top-left corner of the
  top-left pixel. A point marks pixel `(row, column) = (floor(y), floor(x))`; a point exactly on the right or
  bottom edge is in the last column or row. A coordinate below 0 or above the width or height raises: it is in
  another frame.
- **Values.** `zyx`, `uint16` (`uint32` from 65536 points of the class in one file). 0 is "no point here". The
  pixel of a point holds the point's 1-based number among the points of `class` in its file, in file order
  (bind as `instance`). Two points in one pixel are one marked pixel with the later one's number. A file with
  no point of the class gives an empty plane. Points of other classes are left out: bind one label per class.
- **`class`** is one class name as the files spell it. A class that none of the JSON files beside the chosen
  members has raises and lists what they have:
  `params.class '?' is not a classification of the 384 JSON files beside the members chosen; they have:
  'mitosis' (512 points in 384 files), 'tumor_nucleus' (3510 points in 372 files)`.
  So the classes are chosen from that error (any word, e.g. `?`, asks for it); nothing else has to look into
  the files.
- **`radius`** (default 0) also marks every pixel whose centre is within that many pixels of a point's pixel (a
  disc, cut at the image's edges), a pixel in reach of several points taking the nearest. The files give a
  position and no size, so a disc is the binding's choice of mark, not the object's extent.
- **Cost.** `open_array` reads and parses every JSON file beside the chosen members (they come with the walk);
  `read` then draws from memory and costs no bytes.

## Params

| param | form | how it is chosen |
|---|---|---|
| `members` | both, required | from the record's layout. A glob that matches nothing raises and lists the tar's folders and extensions with their file counts (`1718 x LUAD-MIT-25K/patches/train_patches/*.png, ...`) |
| `count` | both, optional | the number of files the record gives for the folder; any other number of matches raises. A check only, nothing is cut to it |
| `class` | label | from the error described above |
| `radius` | label, optional | left out unless a consumer needs more than a pixel per point |

## Known limits

- Opening any array costs the walk: the whole archive where members are short. There is no way to stop early,
  since a later entry may replace an earlier one and the JSON files may lie anywhere.
- `voxel_size_nm` is `None`. Only the 166 object-layout JSON files name a pixel size
  (`slide_metadata.target_mpp` 0.25 um, the nominal size the patches were resampled to); the bare lists and the
  PNGs name none. `LUAD-MIT-25K/metadata.csv` has it per slide and is not read.
- One PNG is one plane; APNG frames beyond the first are not read. A plane is decoded whole for any region.
- Fields of an annotation other than `coordinates` and `classification` are ignored; polygons, boxes and
  fractional (0..1) coordinates are not read.
- The tar's whole index (name, offset, size of every file) and every chosen JSON file's points are held in
  memory: about 25,000 points here.

## Tested on

`zenodo-22140365-luad-mit-25k-mitosis` (examples/): `LUAD-MIT-25K.tar`, 288,231,424 bytes, GNU tar, 4,584 files
in archive order `metadata.csv`, `external_patches`, `test_patches`, `train_patches`, `README.md`; in each
folder the JSON of a patch comes before its PNG.

- **Images.** All 2,291 PNGs are 256x256 8-bit RGB by their IHDR, and all were decoded through the snippet:
  `zcyx` 1718, 384 and 189 x 3 x 256 x 256 `uint8`, values 0..255.
- **Annotations.** 25,066 points, `mitosis` 3,231 and `tumor_nucleus` 21,835, the counts the dataset's README
  gives; no other class. All coordinates are fractions of a pixel inside 0..256 (x 0.047 to 255.992, y 0.008 to
  255.928), so they are floored, and none is outside the image. Every patch has a mitosis point; 108 patches
  (71, 12, 25 per folder) have no tumour nucleus point and read as empty planes. 565 annotations repeat the
  coordinates of another of the same file and class exactly, and one more shares a pixel with another, so the
  label planes hold 24,500 marked pixels: mitosis 2,289 + 507 + 356, tumor_nucleus 16,072 + 3,474 + 1,802 for
  train, test and external. These equal the distinct pixels counted from the files by a separate script. 3
  pixels hold a point of each class, which is why the classes are bound as two labels. Beyond the exact
  repeats, the files often give an object twice a few pixels apart: 1,753 points have another of their class
  within 4 pixels (1,128 of them at the same coordinates). The snippet marks what the files hold.
- **Frame.** Mean of the three samples at the marked pixels against the same pixels moved: train mitosis 66.5 at
  the points, 109.9 moved 15 px up, down, left or right, 144.2 mirrored in x or y, 143.3 with x and y exchanged,
  149.7 over the images; train tumor_nucleus 90.9, 117.3, 143.7, 142.2. Test: mitosis 68.8, 112.8, 148.4, 147.7
  of 153.1; tumor_nucleus 98.0, 122.9, 146.2, 145.9. External: mitosis 118.8, 169.6, 190.3, 187.5 of 194.0;
  tumor_nucleus 130.4, 164.1, 184.5, 183.4. The points sit on the dark (haematoxylin) nuclei, with no flip,
  transpose or offset.
- **Harness.** `smoke` ok from an empty cache: 288,231,424 bytes, the whole tar once for all nine arrays, in 1
  HEAD and 37 range requests. Zenodo answered a further 183 requests with 429 (its rate limit is per address),
  which io waited out: 4 minutes in all. Warnings only: the record gives the label the dtype float64 (the JSON's
  coordinates) and the label arrays are uint16. `crop --n 8` made 8 crops over the three raws (the same bytes
  again, in a new job), 4 of them placed on an annotation, each with `labels/manual_gt-mitosis-points.png` and
  `labels/manual_gt-tumor_nucleus-points.png`, and `preview` drew them. `verify` reported one error per crop,
  `crop.json has no licence`: the Record block the issue gives has no `license`. With a licence written into a
  copy of the eight `crop.json` files, `verify` passes all 8.
- **Synthetic tars** over the harness's range server (a scratch pytest file, not part of this directory): GNU,
  pax and ustar headers, names longer than 100 characters, a leading `./`; 5 MiB members between the PNGs are
  skipped (less than half the archive fetched); 400 short members cost the archive once in at most 8 requests;
  grey 16-bit, RGBA, palette (refused) and mixed-size PNGs; both JSON layouts, coordinates on the far edge and
  outside the image, files of another layout, a PNG without a JSON file; `radius`; a server that ignores Range
  (staged whole); a tar.gz (refused).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
