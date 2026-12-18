# png-rar5-paired-masks-on-image-grid-i1092

Reads PNG images that are members of one **RAR 5 archive** at a plain URL, and the **mask files that pair with
them by file name**, each as one array: one file per z plane, **every plane on the pixel grid of its pair's
image**. A mask is a grey file drawn with a few grey values and stored with noise about them; it is read as the
level each sample is nearest to.

It exists because `png-rar5-paired-value-masks-i422` and `png-rar5-paired-threshold-masks-i981`, which read such
an archive and pair two folders by file name, refuse the whole glob when one mask has another height and width
than its image, before `size` applies. In the archive this snippet was written for, 13,348 of 54,292 cell masks
are stored on another grid than their image (512 x 512 for a 575 x 575 image), a second mask folder holds two
classes and lacks 1,246 files, and the masks hold noise at both ends (0 to 9, 245 to 255). No dependency on the
allowlist reads RAR and a snippet may not run `unrar`, so it carries its own RAR 5 reader, headers and
decompression (the one of `png-rar5-paired-value-masks-i422`, with one addition: a PNG header is read from the
start of a compressed member's first block, without unpacking the rest of it).

- **URL.** One url: the archive's plain URL, read as it is given, or a figshare file's address on figshare's
  web host, `https://figshare.com/ndownloader/files/<file id>`. A `<url>::<member>` url is refused (a zip
  member's address). **Which to bind:** a binding's urls must be on the record's hosts, and the worker refuses
  one that is not (`host 'ndownloader.figshare.com' is not one of the record's hosts ['figshare.com']`). A
  figshare record whose `download_url` is the article's page has `figshare.com` alone, so its archives are
  bound by that address, with the file id that ends the file's download address
  (`https://ndownloader.figshare.com/files/<file id>`, which is read as it is given where the record's hosts
  include it). What the snippet does with it:
  - it asks the bound address first, in every job (`io` records the validators of the urls it is asked, and a
    crop's provenance is those of its binding's urls), and reads the archive there when the answer starts as a
    RAR archive does;
  - `figshare.com` does not give the file to `io`: its firewall answers a client that runs no JavaScript with
    a challenge (`202`, `x-amzn-waf-action: challenge`, no body; seen 2026-12-16 with curl and through the
    harness), which `io` takes for a file of 0 bytes. The snippet then reads the same file id from figshare's
    download host, `https://ndownloader.figshare.com/files/<file id>`, which redirects to the object storage.
    The rule is figshare's and is written into `snippet.py`: a file id names one file on both hosts. An error
    of the web host (a 403) and an answer that is not a RAR archive are treated like the empty one;
    `HostNotAllowed` and `BudgetExceeded` are raised as they are. Errors then name both addresses.

  The job needs the hosts of all three: `figshare.com`, `ndownloader.figshare.com` and the storage the download
  redirects to (`44c1cec316ec56bca76dfd65d2882b20.r2.cloudflarestorage.com` for the example). Any other
  address on `figshare.com` (an article's page) is refused before it is asked, with the form that is taken:
  the page lists its files to a browser only. The validators recorded for such a url are what `figshare.com`
  answered (no `ETag`, size 0): they say the url was asked, nothing of the archive, whose own validators `io`
  holds under the download host's address.
- **`members`** (needed by every array): a glob over the full member names (`fnmatch` syntax, case-sensitive,
  `*` also crosses `/`, names may hold spaces), e.g. `WBC/Original/*.png` for the images of every class folder,
  or one member's full name. macOS sidecars (`__MACOSX/...`, `._name`) are left out. Every match must be a PNG.
- **`pair_members`**: the `members` glob of the array this one pairs with, or a list of the globs of all of
  them. A raw names its labels' folders; **a label names its raw's glob first**, then the raw's other labels'
  folders. The array holds the members that have a **partner** in each glob: a file of the same name without
  folders and extension (`WBC/Cell Mask/Basophil/a_1.png` and `WBC/Original/Basophil/a_1.png`), in the order of
  those names with digit runs as numbers. Every array of one raw names the same set of folders (its own as
  `members`, the others here), so all of them hold the same planes in the same order. Open raises when a member
  has no partner in some glob (the error names them; `unpaired: N` then leaves this array's N out, and any
  other number raises again) and when two matched files share a name. Without `pair_members` the array is
  every matched member in the order of the full names, each on its own grid.
- **`without_members`**: a glob; the array holds only the members that have **no** file of their name among
  its matches. For the images that lack a second kind of mask: beside the raw that names both mask folders in
  `pair_members`, a raw with the first folder in `pair_members` and the second in `without_members` holds the
  rest, and no image is in two raws. Its label takes the same `without_members`.
- **The grid.** A pair's image is the raw-form array's own file and, for a label (`levels`), the file of its
  first `pair_members` glob. Each plane has the image's height and width. `size` chooses by them, the same for
  the raw and every label, whatever the mask files' own sizes are.
- **`size`**: the images may differ in height and width. `[height, width]` takes the members whose image has
  that size. `canvas` takes all members: every plane has the largest image height and width among them, an
  image (and a label on its grid) sits at the **top left** and the rest of the plane is 0, **pixels the files
  do not hold**. Left out where the images have one size, the array is all of them.
- **A mask file of another height and width than its image** raises at open, for the chosen size's pairs only,
  with the sizes, the number of pairs and the two params that deal with it. Both go on **every array of the
  pair**, the raw included, so that all keep or leave out the same planes:
  - **`rescale: true`** keeps the pairs. The mask is read on the image's grid: plane pixel (y, x) is the mask
    pixel under its centre, mask row `floor((y + 0.5) * mask height / image height)` and the column likewise
    (nearest neighbour, applied to the levels, so no value is mixed). This is right only where the mask shows
    the image's **whole field of view sampled on another grid**; the dataset must show that (see the example),
    and the binding's `reasons` says how.
  - **`mismatched: N`** leaves the N pairs out. N is not chosen freely: any other number raises and names them.
- **Raw form** (no `levels`): the samples as stored. A grey PNG is `zyx`, an RGB PNG `zcyx` with c = R, G, B;
  `uint8` or `uint16`.
- **Label form** (`levels`): the grey values the mask files were drawn with, ascending, the background first.
  The array is `zyx` `uint8`: each pixel is the number (0, 1, 2, ...) of the **level its stored sample is
  nearest to**. A sample half way between two levels goes to the higher: `[0, 255]` is 1 from 128, the
  threshold at half scale, and `[0, 128, 255]` is 1 from 64 and 2 from 192. With **`keep`**, one of the levels
  after the first, the array is 1 where a pixel is nearest to that level and 0 elsewhere: one binary label per
  class of a mask file that holds two. A mask file is a grey PNG, or an RGB PNG whose three samples are equal
  at every pixel (grey stored as RGB; a pixel whose samples differ raises at read with its place and colour).
- **`staged`**: `true` takes the archive whole with one `io.fetch`. Default: by range, see *Bytes*.
- **Files.** 8- or 16-bit grey or RGB PNGs, interlaced or not, decoded by libpng (`imagecodecs`); all members
  of an array of one kind. Palette PNGs, alpha, samples of 1, 2 or 4 bits and a transparent colour (tRNS) raise
  and say what the file is.
- **Voxel size** `None` (a PNG's pHYs is a print density; not read).
- **Access** `plane`: a PNG is one deflate stream, decoded whole. The plane decoded last is kept.

## Choosing params

No other tool has to look into the archive (`harness list` and `harness describe` do not read RAR); each error
lists the choices.

- `members`, `pair_members`: leave `members` out and the error lists the archive's folders as ready globs with
  file counts: `'WBC/Cell Mask/Basophil/*.png' (1954), ..., 'WBC/Original/Basophil/*.png' (1954), ...`. A glob
  may cross the class folders (`WBC/Original/*.png`).
- `unpaired`, `without_members`: give the globs. If members lack a partner the error names them and the number:
  `... 53046 have a partner ... in each glob of params.pair_members and 1246 have none: 'WBC/Original/Blast/
  1604360003_033_aug0002.png', ...`. `unpaired: 1246` leaves them out of this raw; a second raw with
  `without_members` takes them with the labels they do have.
- `size`: where the images' sizes differ and `size` is left out, the error lists every size with its file count
  and first files, the canvas and the share of it that would be fill, and how many pairs hold a mask of another
  size than the image.
- `rescale`, `mismatched`: with a `size` whose pairs hold such masks, the error groups them: `13299 of the 13299
  chosen pairs hold a mask file of another height and width than the image: image [575, 575] and 'WBC/Cell
  Mask/Neutrophil' [512, 512] (8110 files: ...); ...`. Which of the two is right is a finding about the
  dataset, not a default: `rescale` where the masks are shown to be the images' whole frames on another grid,
  `mismatched` otherwise. Where a third folder holds masks on the image's grid, as here, the overlap of the two
  masks decides it; otherwise the image itself must.
- `levels`: give `levels: []` on a label array. The error lists the values of its first 16 files as runs of
  adjacent values with their pixels: `0 to 7: 1921174 px; 121 to 136: 97729 px; 247 to 255: 147881 px`. Each
  run is noise about one level: `[0, 128, 255]`. `keep`: which level is which structure is not in the files;
  it comes from the dataset's description or from the images, and `reasons` says which.
- `staged`: `true` where reading by range comes to most of the archive (see *Bytes*).

## Bytes

By range (`io.open`, 1 MiB blocks), open reads the archive's headers and the PNG header of every matched member
and partner, before `size` chooses; `read` the members of the planes asked for. A PNG header is 33 bytes of a
stored member and up to 2,048 packed bytes of a compressed one, but each costs its 1 MiB block. Where the
matched members and their partners fill the archive, that is the whole archive in thousands of requests, and
`staged: true` takes it in one, shared by the arrays of a job. The members and PNG headers of an archive are
read once per process and kept for the arrays opened after the first (161,630 headers of the example's WBC
archive: 25 s). By range, the example's WBC archive cost 1,345,162,562 bytes for the arrays of three of its
ten class folders (the headers of all 161,630 members, and the PNG headers of those folders' 7,524 images and of
their masks). A host without Range raises `NeedsFetch` and
the archive is staged whole as well.

## Known limits

- `rescale` is a nearest-neighbour resampling of a label onto its image's grid, the one thing a reader may
  do to pair them; it is exact only as far as the mask is the image's whole frame. It is not applied to a raw.
- A sample is given to its nearest level whatever it is: a grey photograph bound with `levels` gives a label
  without an error, and a file of class values 0, 1, 2 bound with `[0, 255]` reads as all background.
  `levels: []` shows what the files hold, for 16 files, not for all.
- No colour-coded masks, palette indices or instance ids from connected components.
- The key that pairs two files is the file name without folders and extension, nothing else (no suffix such as
  `_mask`), and one archive holds all the folders.
- With `size: canvas` the 0 beyond an image cannot be told from data by its value; placement is top left only.
- Each image is decoded whole; a plane and its member's bytes are in memory. The unpacker is pure Python, about
  5 MB a second.
- Refused with the reason: RAR 4, multi-volume, encrypted headers, and for a chosen member solid packing,
  encryption, compression version 1 (RAR 7), links, a missing CRC-32.

## Example

`examples/figshare-33406579-fg-hemaseg-blood-cells.yaml`: FG-HemaSeg (figshare 33406579), single-cell crops of
stained blood smears in three RAR 5 archives, not solid: Platelet (588,358,706 bytes), RBC (2,962,884,925) and
WBC (7,628,229,954; 161,630 files). The Platelet and RBC arrays are the match agent's draft
(`png-rar5-paired-value-masks-i422`) with `levels: [0, 255]` in place of its value lists. The WBC archive is
what this snippet was written for; what follows was measured on a downloaded copy of it.

- **Folders**: `WBC/Original/<class>/` 54,292 8-bit RGB images (54,290 stored, 2 compressed), `WBC/Cell
  Mask/<class>/` 54,292 8-bit grey masks, `WBC/Nucleus and Cytoplasm Mask/<class>/` 53,046 8-bit grey masks
  (compressed with method 3 but 29 and 27), ten class folders each. 1,246 images have no nucleus and cytoplasm
  mask (Blast 3, Metamyelocyte 540, Myelocyte 703), all 368 x 368.
- **Image sizes** [height, width]: [368, 368] 28,701, [575, 575] 13,299, [363, 360] 11,975, [360, 360] 141,
  [369, 366] 122; 48 small images `Basophil/Baso_*` and `Neutrophil/neut_*` of 46 sizes from [134, 155] to
  [206, 194]; 6 one-off sizes ([277, 254], [368, 376], [360, 359], [361, 360] twice, [360, 361]).
- **Nucleus and cytoplasm masks** have their image's size in all 53,046 pairs. **Cell masks** have it in
  40,944 pairs. The other 13,348: [512, 512] for all 13,299 images of [575, 575]; [512, 512], [512, 480],
  [480, 512], [512, 448] or [448, 512] for the 48 small images; and [363, 360] for
  `Eosinophil/EO_863461.png`, an image of [368, 368].
- **Cell mask values** (all 54,292 decoded): 0 to 9 (7,756,778,415 px) and 245 to 255 (1,228,752,931 px),
  nothing between. Every mask has foreground and background. `levels: [0, 255]`.
- **Nucleus and cytoplasm values** (all 53,046 decoded): 0 to 11 (8,403,820,981 px), 118 to 137 (594,218,472
  px), 245 to 255 (718,694,509 px). 3 files hold no middle level. On the 39,698 pairs whose three files have
  one size, the cell mask's foreground is the two upper levels: 644,759,190 px in both, 994,519 px in the
  nucleus and cytoplasm mask alone, 261,225 px in the cell mask alone (IoU 0.998).
- **128 is the nucleus, 255 the cytoplasm** (the deposit does not say): in 300 of 300 sampled pairs the image
  is darker under level 128 than under level 255, and level 128 has 1,907 pixels next to background against
  144,578 for level 255: the dark body inside, the paler ring around it. A human should confirm the two keys.
- **The 512 x 512 cell masks are their 575 x 575 images' whole frames on another grid.** Read with `rescale`,
  the cell mask overlaps the nucleus and cytoplasm mask of the same image (which is on the image's grid) with
  a mean IoU of 0.960 over all 13,299 pairs; placed unscaled at the centre 0.809, at the top left 0.583, at
  the bottom right 0.599; the rescale is the best of the four in 13,276 pairs. On 150 sampled pairs, scaling
  the rescaled mask about the centre gives a mean IoU of 0.958 at 1.00, 0.965 at 0.99, 0.962 at 0.98, 0.945 at
  1.01, and shifting it gives 0.958 at no shift, 0.959 at one pixel down, less everywhere further out: the fit
  is within 1% and 1 px of the plain rescale. The rest is the masks themselves: there the cell mask's area is
  1.02 times that of nucleus plus cytoplasm (median; 1.0001 in the 368 x 368 pairs). 396 pairs are under 0.9.
  For the 48 small images the mean IoU is 0.938 (0.851 to 0.983), best at a scale of 1.01 (0.942) and no shift.
- **`EO_863461`** is not such a pair: its [363, 360] cell mask overlaps the image's nucleus and cytoplasm mask
  at IoU 0.43 rescaled and 0.41 to 0.45 placed at a corner or the centre. `mismatched: 1` leaves it out.
- **Arrays**: per image size one raw with its cell, nucleus and cytoplasm labels ([368, 368] 27,454 planes,
  [575, 575] 13,299, [363, 360] 11,975, [360, 360] 141, [369, 366] 122), the two small sets on canvases
  ([192, 191] and [206, 194], 24 planes each), and the 1,246 images without a nucleus and cytoplasm mask with
  their cell labels. Not bound: the 6 one-off sizes and `EO_863461`.

Tested through a stand-in `io` on the downloaded WBC archive: for the sizes [368, 368], [575, 575] and
[363, 360], the first, middle and last plane (and the two files the issue names, `Basophil/1604145841_020.png`
and `Neutrophil/95-5-4-1_1_1.png`) of the raw, the cell label, both kept levels and the level numbers equal the
files decoded apart from the array code, thresholded at 128, 64 and 192 and, for the 512 x 512 masks, resampled
by a loop over pixel centres written for the test; `c`, `y`, `x` slices and z ranges equal the whole planes;
the canvas arrays hold image and label at the top left and 0 beyond. Every one of the 107,338 mask files
unpacked to the CRC-32 of its RAR header. The errors quoted above are the snippet's own on this archive. Not
exercised: 16-bit files.

`harness smoke` with the example binding's urls, `https://figshare.com/ndownloader/files/<id>` (2026-12-16; the
job's hosts `figshare.com`, `ndownloader.figshare.com` and `44c1cec316ec56bca76dfd65d2882b20.r2.cloudflarestorage.com`),
at the byte cap of this repository's test command (`MIA_HARNESS_JOB_BYTES=5000000000`). `figshare.com` answered
each url with its empty 202 and the archives came from the download host, as *URL* above says:

- **The example binding as a whole does not fit that cap and has not passed a smoke here.** It stages the three
  archives, 11,179,473,585 bytes, and stops at the third: `BudgetExceeded:
  https://ndownloader.figshare.com/files/68248537: 7628229954 more bytes would pass the cap`. No binding reads
  all WBC images for less: their sizes are in their PNG headers, and the images fill every 1 MiB block of the
  archive. A job that reads this binding needs a byte cap above 11.2 GB, or the archives in its cache.
- Its Platelet and RBC arrays alone (7 raws, 7 labels, the same params and urls): ok, raw shapes
  `[3531, 3, 368, 368]`, `[2103, 3, 363, 360]`, `[240790, 3, 80, 80]`, `[1422, 3, 363, 360]`,
  `[231, 3, 368, 368]`, `[39, 3, 360, 360]`, `[1, 3, 360, 362]` and the labels' `[3531, 368, 368]` and so on;
  3,551,243,631 bytes, and 0 bytes when run again on the same cache. Its only warnings: `dtype uint8 is not the
  record's ['unknown']`.
- WBC arrays by range (`staged` left out) with the same url, the globs narrowed to the class folder
  `Basophil` so that they fit the cap: `size: [368, 368]` (479 planes) and `size: [575, 575]` with `rescale`
  (295 planes), each with its cell, nucleus and cytoplasm labels: ok, raw shapes `[479, 3, 368, 368]` and
  `[295, 3, 575, 575]`, 6 labels of their raws' shapes, 702,385,474 bytes.
- Before the urls were on `figshare.com` (from `https://ndownloader.figshare.com/files/68248537`, by range):
  the same two Basophil sets, `Basophil/Baso_*.png` on a canvas with `rescale` (24 planes of [192, 191]),
  `Eosinophil/*.png` at `[368, 368]` with `mismatched: 1` (1,442), each with its cell, nucleus and cytoplasm
  labels, and `Blast/*.png` with `without_members` (3 planes) and its cell label: ok, 5 raws and 13 labels of
  their raws' shapes, 1,345,162,562 bytes.
- The choice of the address, through a stand-in `io`: a `figshare.com` file address that gives 0 bytes, a page,
  a 403 or no length is read from the download host; one that gives a RAR archive is read where it is;
  `HostNotAllowed` and `BudgetExceeded` are raised as they are; an article's page raises before it is asked.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
