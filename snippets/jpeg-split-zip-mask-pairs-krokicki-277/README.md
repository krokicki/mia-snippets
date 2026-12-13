# jpeg-split-zip-mask-pairs-krokicki-277

Reads colour JPEG pictures that are members of a **split (multi-part) zip** and their binary masks, grey JPEGs in
a **second zip of one part**, where a picture and its mask are **paired by name**. The same urls are bound twice
with the same params but for `read`:

- `read: image`: the pictures, one per z plane, `zcyx`, `uint8`, c = red, green, blue;
- `read: mask`: their masks, one per z plane, `zyx`, `uint8`, 0 or 1.

Both arrays hold the same pairs in the same order, because each of them works out the pairs from both patterns.

## A split zip

A zip made with `zip -s` (or WinZip, 7-Zip, WinRAR "split to volumes") is several files: `name.z01`, `name.z02`,
... and last `name.zip`. The `.zip` is not a zip on its own. It holds the archive's directory and the end of the
data; the members' bytes are in all the parts. The directory gives, for each member, the number of the part its
local header is in and the offset within that part, and a member's bytes run on into the next part where a part
ends. Python's `zipfile`, and with it `io.list`, `<zip>::<member>` urls and every other zip snippet, refuses
such an archive (`BadZipFile: zipfiles that span multiple disks are not supported`).

This snippet parses the directory itself (the end record, the zip64 records, the directory entries with their
part numbers and zip64 fields), reads each member by range from the part or parts that hold it, inflates it and
checks its length and CRC against the directory. A zip of one part is read the same way, which is how the masks'
zip is read, and a pictures' zip of one part works too.

## Urls and params

- **Urls.** The parts of the pictures' zip **in order** (`.z01`, `.z02`, ..., then the `.zip` that ends them),
  and after them the masks' zip, which is the last url. Each url is a plain file url; a `::member` part raises,
  the members are chosen by the patterns. How many parts there are is in the `.zip`: given the `.zip` and the
  masks' zip alone, open raises with the number (`... is part 17 of the pictures' zip, which is split into 17
  parts, and 1 url was given for it. Give all 17 in order: the files beside it named .z01 to .z16, then this
  one`). The parts are listed as urls, not worked out from the `.zip`'s name, so that the harness fetches and
  caches them like any bound file and so that any address form works (Zenodo's
  `api/records/<id>/files/<name>/content`).
- **`images`**, **`masks`**: member name patterns with exactly one `*` and no other wildcard, e.g.
  `slides/Urtica/Urtica_*.jpg` and `masks/Urtica_masks/Urtica_mask_*.jpg`. The `*` stays inside one folder (it
  does not match `/`). The text the `*` stands for is the pair's name: `Urtica_10.jpg` and `Urtica_mask_10.jpg`
  are a pair. **Without a pattern, or when one matches nothing, open raises and lists the zip's folders** with
  the number of files of each extension and one file name (`slides/Urtica/ (10000 .jpg, e.g. Urtica_0.jpg);
  ...`), which is what a pattern is written from. A matched file without a partner raises and names the files.
- **`read`**: `image` or `mask`; anything else raises naming the two.

Choosing them: bind the urls with `read` only and run `harness smoke`. The error lists the folders of the
pictures' zip; add `images` and it lists those of the masks' zip. Nothing here needs `harness describe` or
`harness list`, which cannot read a split zip.

A folder is one array. A deposit with several folders is bound as several raws, each with its label.

## What the arrays are

- **Planes.** The pairs, in the **natural order** of the `*` part: runs of digits compare as numbers, so plane 2
  is `Urtica_2` and plane 10 is `Urtica_10`. (The archive's own order and the order of the names as strings are
  both `0, 1, 10, 100, ...`.) z is the order of independent pictures, not depth; it is there for one pair too.
- **Pictures.** 8-bit JPEGs of three components, as `imagecodecs.jpeg_decode` returns them (YCbCr converted to
  RGB by libjpeg), `(Z, 3, Y, X)`. A grey or four-component JPEG raises, naming the file.
- **Masks.** 8-bit JPEGs of one component; a colour JPEG raises. **A mask pixel is 1 where the grey value is 128
  or more, else 0.** A binary mask saved as JPEG holds values near 0 and near 255 and compression noise around
  every edge, so the midpoint separates them. The threshold is fixed, not a param. The stored greys are not
  returned.
- **Size.** Every plane has the size of the first pair's file, read from its JPEG frame header at open. A file
  of another size raises when `read` reaches it, naming it; nothing is padded, cropped or resampled. That a mask
  has its picture's size is the harness's check of a label against its raw.
- **dtype** `uint8`. **Voxel size:** `None`: a JPEG's JFIF density is a print size.
- **Access.** `plane`: a file is read and decoded whole whatever the region; the last plane decoded is kept, so
  the three c planes of a picture cost one decode. A read fetches the member's bytes by range (`io` reads in
  1 MiB blocks, so one picture of about 155 kB costs one or two blocks) from one part, or two where the member
  crosses a part's end. A part whose server answers no Range is staged whole with `io.fetch`.
- **Open** reads the two directories (the end of the pictures' `.zip` and of the masks' zip) and the first
  pair's file of the kind the array gives, for the shape. It decodes nothing.

## Known limits

- **Each array reads both directories**, since the planes are the pairs. For the example that is 10.7 MB at the
  end of `slides.zip` and 11.6 MB at the end of `masks.zip`, once per job (the blocks stay in the job's cache),
  and a quarter of a second of parsing per array for 80,009 entries each.
- The order of the parts is the binding's. A part left out, repeated or out of place is found when a member is
  read, not at open: there is no local header at the place the directory names, or it is another member's, or
  the bytes fail to inflate or fail the CRC. Each of these raises saying that the urls must be the archive's
  parts, complete and in order. Only the number of parts is checked at open.
- Sizes are checked against the first pair when a plane is read, not at open: reading every header of the
  example would fetch all 13 GB.
- One folder per array (one `*`, which does not cross `/`), one pictures' zip and one masks' zip; the masks' zip
  is not split; no nested zips; stored and deflated members only; no encrypted members; a zip with bytes before
  its first member (a self-extracting one) is not read.
- Names are paired exactly, case included.
- JPEG masks carry compression noise at object borders: a border pixel can fall on either side of 128.
- The per-entry zip64 fields (a member of 4 GiB or more, a part number above 65534) are parsed but met no file:
  the example needs the zip64 end records only (more than 65535 members).

## Example

`examples/zenodo-4073519-simulated-pollen-slides.yaml`: 80,000 synthetic brightfield slides of airborne pollen
(1280x1280 RGB JPEG) and one mask each, Zenodo record 4073519.

- `slides.zip` is the last of 17 parts (`slides.z01` to `slides.z16` of 734,003,200 bytes, `slides.zip` of
  725,838,752). Its directory has 80,009 entries (8 folders of 10,000 slides and 9 folder entries), so it ends
  with zip64 records; every slide is deflated, 149 to 180 kB. The entries name parts 0 to 16, 4,505 to 4,851
  slides in each.
- `masks.zip` (558,924,695 bytes, one part): `masks/<folder>_masks/<folder>_mask_<n>.jpg`, deflated, 0.6 to
  28 kB each.
- Comparing the two directories, every one of the 80,000 slides has a mask of its folder and number, and no mask
  is without a slide.
- Bound as 8 raws `(10000, 3, 1280, 1280)` and 8 labels `(10000, 1280, 1280)`, one of each per folder, all on
  the same 18 urls.

What was tested, from zenodo.org through the harness's `io`:

- `harness smoke`: ok, the shapes above, 40.1 MB.
- `harness crop --n 4`: 4 crops, none rejected, 43.2 MB, 9 minutes (Zenodo answered most requests with 429 and
  the harness waited). `harness preview` draws the mask's outline on the pollen grain. `harness verify` found
  the PNGs, boxes and checksums in order; its one error, `crop.json has no licence`, is the record block of the
  issue, which carries no licence.
- Members that cross a part's end: `slides/bigger_pollen_split/bigger_pollen_split_5154.jpg` starts at byte
  733,989,820 of part 1 and ends in part 2, `slides/equal_split/equal_split_7899.jpg` runs from part 8 into
  part 9. Both inflate to JPEGs of 1280x1280 with the directory's CRC, as does the first member that starts in
  part 2.
- Planes read whole (`Urtica_0`, `Urtica_10`, `equal_split_2`, each with its mask): plane 10 of the Urtica
  arrays is `Urtica_10.jpg` and `Urtica_mask_10.jpg`. The masks' greys take 215 to 227 different values, 99.6%
  to 99.9% of the pixels are 0 and 0.01% to 0.02% lie between 64 and 191, which is where the threshold cuts.
  The mask is 1 on 0.07% to 0.32% of a slide (one to a few grains). Inside the mask the slide differs from its
  background colour by 118 to 181 grey levels on average, outside by 3: the masks lie on the pollen. Dust and
  burst pollen are in the slides and not in the masks, as the deposit's README says.
- Synthetic archives made with Info-ZIP `zip -s 64k` (deflated and stored, 12 pictures over more than 3 parts,
  members crossing parts) and served by the harness's test range server: every plane of both arrays equals a
  separate decoding of the files; regions, c and z ranges; a pictures' zip of one part; a server that ignores
  Range (parts staged whole); parts already in the dataset cache (read in place, no request); and each error
  named above (no `read`, no pattern, no match, a file without a partner, too few urls, the `.zip` not last,
  parts out of order, the patterns the wrong way round, a plane of another size, a member that is no JPEG, a
  damaged member).

The deposit's bounding boxes and class names (`validation_data.zip`, one CSV per folder) are not read: the
binding format has no box representation.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
