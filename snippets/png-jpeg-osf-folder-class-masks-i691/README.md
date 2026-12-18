# png-jpeg-osf-folder-class-masks-i691

Grey pictures stored as PNG or JPEG files in the folders of an OSF project (osf.io), and their colour-coded class
masks (PNG, one colour per class): one pair per z plane (`zyx`, `uint8`). `read: image` gives the pictures,
`read: mask` the masks as class ids on the grid of their pictures. The files are found through the OSF API's
listing of the project's storage, which is a JSON:API document and not an HTML index: `harness list` finds no
entry in it, so no glob url can stand for the files. The url bound is the page of the project's storage on
osf.io, the record's `download_url`; the snippet asks the API for the listing.

Written for `osf-mwg6n-solar-cell-contact-sem` (issue #691): 77 SEM pictures of solar cell contacts in `Images/`
(55 PNG, 22 JPEG) with a mask `Masks/<stem>.png` each, which no snippet read for four reasons that this one
handles: the pictures are PNG and JPEG side by side; 18 of the PNGs are palette files and one JPEG has three
components, though every picture is grey; 6 pictures are 1536x2048 where the other 71 are 768x1024; and the
masks of those 6 are 768x1024, half their picture. It takes its listing from `png-osf-folder-glob-i470` and its
colour table from `png-rgba-colour-class-ids-i541`.

## What it reads

- **url**: one, the page of a project's storage, `https://osf.io/<node>/files/<provider>` (`<provider>` is
  `osfstorage`): what a record of such a dataset gives as its `download_url`. The page lists nothing (the OSF web
  app, the same few kB for every project), so the snippet takes `<node>` and `<provider>` from the url and asks
  the API for `https://api.osf.io/v2/nodes/<node>/files/<provider>/`. It fetches the page as well, once an open:
  the harness records the validators of a bound url as the array's source. The API's address is taken as the url
  too, for a storage or for one folder (`.../<provider>/<folder id>/`). No `::`: the patterns go in `images` and
  `masks`.
- **the listing**: every page (`links.next`), 100 entries a page. A subfolder is listed when a file the array
  needs can lie in it: when its path begins as `images` or `masks` does before its first wildcard. A file's path
  is its names below the bound folder, `Images/SLTE.C17BB11.w1.1.jpg`.
- **pairs**: a picture and a mask are a pair when they have one stem, the path below the pattern's folder (the
  pattern's text up to the last `/` before its first wildcard) without the ending of the file's name:
  `Images/SLTE.C17BB11.w1.1.jpg` and `Masks/SLTE.C17BB11.w1.1.png` both have the stem `SLTE.C17BB11.w1.1`. The
  planes are the pairs ordered by stem (as strings), the same for `read: image` and `read: mask`. A picture
  without a mask and a mask without a picture are left out; two files of one pattern with one stem (`a.png`,
  `a.jpg`) raise.
- **a picture** (`read: image`) is one grey sample of 8 bits a pixel, whatever way its file stores that grey:

  | file | read as |
  |---|---|
  | PNG, grey, 8 bits | its values |
  | PNG, palette (1 to 8 bits) | the colour its palette gives each pixel, where red, green and blue are equal in every pixel: that value |
  | PNG, RGB, 8 bits | where the three samples are equal in every pixel: that value |
  | PNG with alpha, or with a transparent colour (tRNS) | as above, where the alpha is 255 on every pixel |
  | JPEG, 1 component, 8 bits | its values as libjpeg decodes them |
  | JPEG, 3 components, 8 bits | as decoded to RGB, where the three samples are equal in every pixel: that value |

  A picture with a pixel whose three samples differ is colour and raises, with the number of such pixels; a pixel
  that is not opaque raises; nothing is converted or averaged. Grey PNGs of 1, 2, 4 or 16 bits and JPEGs of
  another depth or number of components raise at open, as does a file that is neither PNG nor JPEG.
- **a mask** (`read: mask`) is a PNG of 8-bit RGB, 8-bit RGB with alpha (255 on every pixel) or palette. Each
  pixel's colour becomes its place in `colours`, as `uint8`. A colour the table does not list raises at read
  with the colours and their pixel counts; a JPEG or grey mask raises.
- **sizes**: an array has one shape, so `size` chooses the pictures of one height and width and there is one
  array per size; nothing is padded. `open_array` fetches every paired picture and reads its header (PNG IHDR,
  JPEG frame header) for it.
- **a mask smaller than its picture**: where the picture is a whole number k of times the mask in height and in
  width alike, the mask is put on the picture's grid by repeating each of its pixels k x k times: picture pixel
  (y, x) takes mask pixel (y // k, x // k). Ids are never mixed or interpolated. This is done only for a whole
  factor that is the same along both axes (the mask then shows the whole picture); any other pair of sizes
  raises when the plane is read, naming both files and sizes. A mask of its picture's size is read as it is.
- **the array**: `zyx`, `(pairs of the size, height, width)`, `uint8`. `access` is `plane`; `voxel_size_nm` is
  None (nothing in such a file states a pixel size; a pHYs chunk or a JFIF density is a print density).

`open_array` reads the page, the listing and every paired picture (whole, for its header). `read` fetches the
file of each plane it is asked for, whole, and decodes it whole: a PNG's rows are one deflate stream and a JPEG
has no index. The last plane is kept, so the patches of one picture cost one decoding.

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error says what there is to choose from.

- `read` (needed): `image` on the raw array, `mask` on the label array. Any other value names the two.
- `images`, `masks` (needed; `masks` may be left out of a raw array whose pictures have no masks): fnmatch
  patterns over the file paths below the folder; `*` also crosses `/`. Bound without them, open fails and lists
  the folders with the number of files, their name endings and the first names of each, e.g. `Images/ (77 files:
  22 .jpg, 55 .png; FGCU.3767.C10BB21.c1.1.png, ...), Masks/ (77 files: 77 .png; ...), Models/ (1 files: 1 .pth;
  unet.pth), Scripts/ (2 files: 2 .py; ...)`. Choose a pattern for the pictures that takes every ending
  (`Images/*`) and one for the masks (`Masks/*.png`). Give both arrays the same two patterns: they then hold the
  same pairs in the same order.
- `size` (needed where the pictures differ in size): `[height, width]` of the pictures of this array. Bound
  without it, open fails with each size, the number of pictures of it and their first names: `params.size is
  required: the 77 pictures that have a mask are of 2 heights and widths, [768, 1024] (71 pictures:
  Images/FGCU.C18BB24.c1.5.png, ...), [1536, 2048] (6 pictures: Images/FGCU.3767.C10BB21.c1.1.png, ...)`. Bind
  one raw array and one label array for each size. A label array takes the size of its pictures, not that of its
  mask files.
- `colours` (needed with `read: mask`): the colour table, `[r, g, b]` for id 0, id 1, ... Bound without it, open
  decodes the first mask and fails with its colours and their pixel counts; a read names any colour the table
  lacks. Which colour is which class, and so the order, comes from the dataset's own description (here the
  authors' evaluation script); say so in the binding's reasons.
- `count` (optional): the number of planes the array must have; open fails on another number and says how many
  pictures have the size. smoke's `shapes` gives it.

## Known limits

- **Every paired picture is fetched at open**, for its header: the size of a picture is nowhere else. A file
  costs files.osf.io two requests (the HEAD and the GET of `io.fetch`; the GET is redirected to the object
  storage), one after another, and the host allows a number of requests in a time (other OSF snippets met its
  429 after about 190). The first smoke of the example's 77 pictures (39.7 MB) took 2 min 9 s. Later arrays and
  jobs find the files in the dataset cache, but a job with the hosts still asks one HEAD a picture: a second
  smoke on the same cache fetched 4 kB and took 1 min 37 s. This suits folders of tens or hundreds of pictures,
  not of tens of thousands.
- **Masks are checked plane by plane.** No mask is fetched at open (but the first, for a binding without
  `colours`). A mask whose size does not fit its picture, or with a colour the table lacks, a pixel that is not
  opaque, or a picture that turns out to be colour, raises when its plane is read.
- **A smaller mask is repeated, not redrawn**: on a picture k times its mask, class borders are steps of k
  pixels. That the mask shows the whole picture is taken from the sizes alone (one whole factor along both
  axes); a mask that was drawn on a crop of its picture and happens to have such a size would be misplaced.
- **Grey only, 8 bits.** A colour picture raises; there is no channel axis and no conversion to grey. Equality
  of the three samples is exact: a grey picture saved as a colour JPEG whose chroma is not neutral in every block
  raises as colour.
- **JPEG values are a decoder's.** A JPEG's samples are what libjpeg (imagecodecs `jpeg8_decode`) reconstructs,
  which may differ by a grey level from another decoder's.
- **Pairs are by stem within one listing**: in the bound folder's tree, not across projects or storage
  providers. A picture or mask without a partner is left out without a word; `count` is what notices it.
- **A changing listing.** The listing's JSON carries each file's download count and has no ETag, so its cache
  entry is told apart by its length alone; a count that gains a digit between the HEAD and the GET of a page
  fails that open with a length error, and a rerun reads it. The validators recorded for the bound url are those
  of the web app's page, not of the project's files.
- One url, one folder tree; at most 200 listing pages; at most 256 colours.

## Tested on

`examples/osf-mwg6n-solar-cell-contact-sem.yaml`: two raws, `zyx (71, 768, 1024)` and `zyx (6, 1536, 2048)`
`uint8`, and a label array of the same shape for each. `harness smoke` passes on it (39.7 MB), and `harness crop`
makes crops from both raws whose overlays show the mask outlines on the voids of their pictures, also where the
mask is repeated 2 x 2.

- **All 154 files** were downloaded apart from the snippet, and every plane of the four arrays was read through
  the snippet (the listing as the API gave it, served by a stand-in for `io`) and compared with an independent
  decoding: the PNGs by pypng (a palette picture as its palette's value at each stored index), the masks by pypng
  and a plain colour comparison, repeated 2 x 2 for the six large pictures. All equal. The JPEGs were compared
  with imagecodecs' own decoding, which is the same decoder: that checks which file a plane is, not libjpeg.
- **The pictures**: 37 grey PNGs, 12 palette PNGs and 22 JPEGs (21 of one component, `SLTE.C36BB21.w5.2.jpg` of
  three) at 768x1024; 6 palette PNGs at 1536x2048 (`FGCU.3767.C10BB21.*`). Every palette holds greys only (214 to
  256 entries, not in order of value, so the stored indices are not the greys), and the three-component JPEG
  decodes to equal samples in every pixel. No file has alpha or a transparent colour; the pHYs chunk of the 37 grey PNGs
  is 1:1 without a unit, an aspect ratio and no pixel size.
- **The masks**: 77 RGB PNGs of 768x1024 holding the six colours of the binding and no other (60,555,264 pixels).
  Plane 20 of the first label array, the record's sample `SLTE.C17BB11.w1.1`, reads as ids 0..5 with 353,743,
  109,239, 53,397, 244,254, 9,290 and 16,509 pixels, the counts the match agent found for the six colours.
- **The large pairs**: `FGCU.3767.C10BB21.c1.1` (plane 0 of the second pair of arrays) and `...w1.1` were drawn
  as overlays of the picture and its mask repeated 2 x 2: the classes follow the layers of the whole picture, and
  the microscope's data bar at the bottom is unlabelled.
- **Variants and refusals** were exercised on a made-up folder tree: 4-bit palette, RGB and grey-with-alpha
  pictures, palette and RGB-with-alpha masks, masks 2 and 3 times smaller, subfolders, listings of several pages,
  the API url; and every error above (missing and unmatched params, two sizes, a wrong count, colour pictures,
  pixels that are not opaque, 1- and 16-bit greys, files that are no picture, masks that do not fit, unlisted
  colours, a looping listing, the page limit).
