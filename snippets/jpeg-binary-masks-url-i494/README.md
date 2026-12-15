# jpeg-binary-masks-url-i494

Reads **binary masks that were saved as grey 8-bit JPEGs, one file per URL**, as labels: one mask per z plane,
`uint8`, **1 where the stored grey is 128 or more and 0 elsewhere**.

JPEG is lossy. A mask drawn as 0 and 255 comes back with a few greys next to each of them along its edges (1
next to 0 and 254 next to 255 in the files this was written for). A reader that returns the stored values
(`jpeg-bmp-tiles-glob`) hands those on as label ids: on the example's first mask `harness describe` then counts
3 ids, 1 to 255, with about 115 specks each. This snippet returns the two values the mask was drawn with.

`jpeg-zip-binary-masks-glob-krokicki-416` does the same for masks chosen by a pattern inside a zip, and takes
no plain file (`BadZipFile`). This one takes the files where each has a URL of its own.

It reads masks only. The pictures they belong to are read by a picture reader (`jpeg-bmp-tiles-glob` in the
example), which stacks its URLs in binding order as this snippet does.

- **URLs.** Each URL is one mask: a plain file URL, a zip member `<zip url>::<member>`, or a glob,
  `<zip url>::<pattern>` over a zip's members or `<dir url>/::<pattern>` over an HTTP directory index
  (`fnmatch` syntax; `*` also crosses `/`), which `io.expand` turns into its files sorted by name. The planes
  keep the order of the URLs; a file named twice raises.
- **Files.** JPEG with one component of 8 bits, as `imagecodecs.jpeg_decode` returns it. All masks of one
  array have the size of the first.
- **Axes.** `zyx` for several masks, `yx` for one (what `jpeg-bmp-tiles-glob` gives for the same number of
  pictures, `c` aside, so the two pair). z is a stack of independent images in URL order, not depth.
- **Values.** 0 and 1, `uint8`. A mask with no pixel at 128 or above is a plane of 0 and is not an error.
- **Access.** `plane`: a JPEG is decoded whole whatever the region; the last mask is kept, so the crops of one
  plane cost one decode. A file is read through `io.open`, or staged with `io.fetch` where that raises
  `NeedsFetch` (a deflated zip member, a server without Range).
- **Open** reads the first file's bytes and parses its frame header (size, components, bit depth). It decodes
  nothing and requests no other file.
- **Voxel size.** `None`: a JPEG's JFIF density is a print size.

## Params and how the URLs are chosen

There are **no params**, so nothing needs `harness describe`. The threshold is fixed at 128.

What the binding chooses is the list of URLs and its order: **URL k of the labels is the mask of URL k of the
raw array it pairs with.** Write the label URLs from the raw's, one for one (in the example `img/` becomes
`gt/` and the file name stays), not from a listing of the mask folder: then a mask that is missing or named
otherwise is a 404 that names the URL, where two listings sorted apart would pair every later plane
with the wrong picture. The example has such a file: the mask of `Falciparum/img/1701151546-0013-R_T.jpg` is
`Falciparum/gt/1701151546-0013-R-T.jpg`.

## What raises instead of being guessed

- **A colour JPEG** (three components), at open for the first file and at `read` for any other, before it is
  decoded: `... is a colour JPEG (3 components, 1944 x 2592)`. That is what binding the pictures' URLs as
  labels gives. A grey mask saved as RGB is not read; that is another snippet.
- **A picture bound as masks.** A file in which more than 5% of the pixels are greys from 64 to 191 raises at
  `read` with the share and the stored range. A binary mask saved as JPEG has next to none of them (none at
  all in the 105 masks of the example). Thresholding a grey picture would give a label that means nothing.
- A file that is not a JPEG (the error shows its first bytes), a JPEG that is not 8-bit or has no frame
  header, a mask whose size differs from the first mask's, the same file named twice, no URL at all.
- A URL the host does not serve fails in `io` with the host's answer (`404 Not Found` and the URL).

## Known limits

- The threshold is 128 and bright is 1. Masks drawn dark on white, or with a class per grey level, are not
  read; the mid-grey check refuses the second kind when the classes lie between 64 and 191 and cannot tell
  the first.
- Pixels within a pixel or two of an edge may differ from the mask as it was drawn before JPEG; the snippet
  cannot know.
- The snippet sees the masks' URLs only. That mask k belongs to picture k is the binding's statement (see
  above); the harness compares the shapes.
- Sizes are checked against the first mask at `read`, not at open (one header per file would be one request
  per file). Masks of several sizes are several arrays.
- The mid-grey check looks at the whole file, so a picture that is nearly all very dark or very bright
  (below 64 or from 192) passes it.
- At least one request per mask, made when `read` first asks for its plane.
- The example's files are baseline JPEGs at plain URLs, read by range. Zip members (stored and deflated),
  zip and directory globs and a server without Range were exercised on synthetic files only, progressive
  JPEG not at all (the harness environment has no encoder for it).

## Example

`examples/github-mp-idb-malaria-thin-smear.yaml`: MP-IDB, blood smears of malaria patients
photographed in bright field, in a GitHub repository read at `raw.githubusercontent.com`, pinned to commit
`b556bdd`: `<species>/img/<name>.jpg` (colour JPEG, 1944 x 2592) and its parasite mask `<species>/gt/<name>.jpg`
(grey JPEG of the same size). The host has no directory index, so a file is bound only where its name is
known: the record's sample pair (Ovale, raw 0 and label 0) and the 104 Falciparum pairs (raw 1 and label 1),
whose names are the `filename` column of `Falciparum/mp-idb-falciparum.csv` in the same repository. The raws
are `jpeg-bmp-tiles-glob`, `cyx` (3, 1944, 2592) and `zcyx` (104, 3, 1944, 2592); the labels are this snippet,
`yx` (1944, 2592) and `zyx` (104, 1944, 2592), 0/1, 1 being parasite. The 105 masks store the values 0, 1, 254
and 255 only; 0.07% to 2.5% of a mask is 1 and none is empty. The other 105 pairs (Malariae 37, Ovale 28,
Vivax 40) have no list of names on a host the job may reach. The example binding's `snippets_commit` is the
commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the
worker names a commit that contains the snippet.
