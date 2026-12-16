# png-zip-flat-ground-mask-glob-krokicki-507

Reads **binary masks that were published as pictures**: 8 bit grey or RGB PNG members of a zip in which the
ground is painted in one flat value and the objects are left in a darker rendering of the image. One file is one
z plane (`zyx`, `uint8`), **0 on the ground and 1 on the objects**.

Why it exists: the "binary" ground truth of `mendeley-hms3sjzt7f-anerbc-rbc-anemia` holds no 0 = background
value. The cells are dark, the ground is white (255), 992 of the 1000 files carry a colour cast (R, G and B
differ on the cells), and 12 files are painted on a mid grey (126) instead of white. A reader that
returns stored values gives a label that is nonzero everywhere, and one that asks for grey files raises.

## The rule

For each file on its own:

1. a pixel's **value** is its darkest colour sample: the grey sample, or the least of R, G and B;
2. the file's **ground level** is the most frequent value. The ground is flat paint, so one value holds a large
   share of the pixels (255 in a file with a white ground); the objects are rendered from the image and spread
   over many values;
3. a pixel is **0 where its value is the ground level or lighter, 1 where it is darker by any amount**.

There is no threshold between dark and light: the lighter rim that surrounds an object (values up to one below
the ground level) is object. In the example the published `RGB_segmented` twin of each mask, which shows the
same cells in their own colours on white, has exactly this extent (see Example), so the rim is part of what the
authors segmented. A pixel lighter than a grey ground (a patch erased to white) is ground.

A file must look like such a mask, or `read` of its plane raises with the level, its share, the share of
lighter pixels and the three most frequent values:

- the ground level must be the value of at least 20% of the pixels: an image has no flat value;
- at most 5% of the pixels may be lighter than it: in a mask of white objects on a black ground the most
  frequent value is the black, and the objects are lighter.

A file with no darker pixel is a plane of 0 (a picture without objects), not an error.

- **URLs.** Each url names masks inside a zip: `<zip url>::<member name or pattern>` (`fnmatch` syntax; `*`
  also crosses `/`). A pattern is expanded with `io.expand`, sorted by member name as strings; several urls are
  concatenated in binding order and a file named twice raises. A pattern that matches nothing raises with the
  zip's folders and their file counts. A url without `::`, or over a directory index, raises.
- **Files.** 8 bit PNG of colour type grey, grey with alpha, RGB or RGB with alpha. A palette file and a 1, 2,
  4 or 16 bit file raise. Every file must have the first file's height and width.
- **Axes.** Always `zyx`, also for one file. z is a stack of separate pictures in member name order, not depth.
- **Access.** `plane`: one file is one z plane and any region of it costs the file. A stored member is read by
  range through `io.open`; a deflated one raises `NeedsFetch` and is staged with `io.fetch`, one request for the
  member. The last decoded file is kept, so the patches of one plane decode it once.
- **Open** expands the urls, makes the `images` check from the zip's directory and reads the first file's PNG
  header. No pixel is decoded. What a later file does not satisfy shows at `read` of its plane.
- **Voxel size.** `None`: a PNG's `pHYs` chunk is a print resolution.

## Params and how each is chosen

Neither param needs `harness describe`'s format parsers: the snippet's errors give the numbers.

- **`images: [mask text, image text]`** (optional), e.g. `['/Binary_segmented/', '/Original_images/']`. The
  image a mask was drawn on is the member whose name is the mask's with the first text replaced by the second.
  The first text must occur once in every mask's name and once, as written, in the url's member pattern; the
  same replacement in the pattern gives the images' pattern, which is the `glob` the raw is bound with. Open
  checks, from the zip's directory alone, that the members matching the images' pattern, sorted by name, are
  the masks' images plane by plane. It raises with the masks that have no image, the images that have no mask,
  or the first plane where the two orders part. Without `images` nothing is checked: the harness compares
  shapes only, and one missing mask would shift every later plane. Give it whenever the label pairs with a raw
  read from the same zip. It checks names, not what the raw's other params leave out: a raw that drops images
  by size does not pair.
- **`alpha: ignore`** (optional): a file's alpha sample is left out whatever it holds and the mask is read from
  the colour samples. Without it a file with a pixel that is not opaque raises at `read`: `98293 of the 1175040
  pixels are not opaque (alpha 171..254; the colours under them are ground on 7618 and darker than it on
  90675)`. Choose it when those numbers show that the colours under the pixels still hold the picture, objects
  and painted ground alike. Do not choose it when the ground is transparent instead of painted (alpha 0 over
  arbitrary colours): that file belongs to another reader. A fully opaque alpha is always left out.

`smoke` reads plane 0 only. Before trusting a binding, read more planes: `harness describe --binding ...
--planes N` reads N planes of each label, and a file that is not such a mask raises there.

## Known limits

- The ground level is found per file, from the whole file. A mask whose objects cover so much that no value
  reaches 20%, or a ground that is not one exact value (a mask that went through JPEG), raises instead of being
  guessed.
- A mask of white objects on a black ground raises when the objects cover more than 5% of it; with fewer it
  reads as a plane of 0. That is another format: its label would show `fraction_nonzero` 0.
- Objects must be darker than the ground. A picture with objects lighter and darker than a grey ground would
  lose the lighter ones.
- What the published mask marks is returned as it is, specks and holes included; nothing is cleaned.
- Each file is fetched and decoded whole (`imagecodecs`), so this is for images of camera size, not for slides.
- Only the first file's header is read at open; a later file of another size raises at `read` of its plane.

## Example

`examples/mendeley-hms3sjzt7f-anerbc-rbc-anemia.yaml`: AneRBC-I, 1000 Wright-Giemsa blood smear images of
960x1224 (500 anaemic, 500 healthy) in one 7.95 GB Mendeley zip, read by `png-zip-canvas-glob-krokicki-73`, and
their `Binary_segmented` masks as the label: `zyx` `[1000, 960, 1224]` `uint8`.

Every one of the 1000 masks was read through the snippet and compared with a mask computed from the file apart
from it; none raises and all agree. What the files hold:

- 999 are RGB and `045_a.png` is RGB with alpha (98,293 partly transparent pixels, alpha 171 to 254, over cells
  and white alike; `alpha: ignore`). 8 files are grey in every pixel (`001_a`, `013_a` to `015_a`, `017_a` to
  `020_a`); in the other 992 R, G and B differ.
- 988 have the ground level 255. 12 healthy masks, `285_h` to `296_h`, are painted on 126: they hold no white
  pixel at all, except `296_h`, where a corner of 13,008 pixels (1.1%) was erased to white. Read as "not
  white", those 12 planes would be all object.
- The ground level holds 40.8% (`135_h`) to 91.2% of a file's pixels, and at most 1.2% are lighter.
- For 983 of the 988 white-ground masks the published `RGB_segmented` file of the same name is not white on
  exactly the pixels this snippet returns as 1 (not one pixel differs); 3 differ on 4 to 29 pixels, and for
  `096_a` and `271_a` the `RGB_segmented` file is not a segmentation (no white pixel; `271_a` is the original
  image). In those 988 files 8.0% of the object pixels have a value of 128 or more and 1.4% of 200 or more:
  the rim that a threshold would cut off.
- The masks are the authors' and uneven: several mark thousands of isolated pixels between the cells, and
  `096_a` and `101_a` mark smear and noise. The snippet returns them as published.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
