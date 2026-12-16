# jpeg-binary-mask-glob-krokicki-394

Reads **binary masks saved as grey 8-bit JPEGs**, one file per plane, and returns them as `uint8` **0 and 1**:
`yx` for one file, `zyx` for several.

Why it exists: a binary mask saved as JPEG no longer holds two values. The compression leaves values near 0 and
near 255, and a reader that returns the decoder's greys (`image-tiles-glob-krokicki-9`) hands them on as if
each were an id of its own. The mask this was written for holds 0, 1, 254 and 255, and measured as 3 ids with a
median of 115 components. The one snippet that thresholds a JPEG mask
(`png-rgba-jpeg-mask-pairs-zip-krokicki-210`) reads members of one zip paired with PNG pictures, not plain URLs.

## What it takes

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax; `*`
  also crosses `/`). A glob is expanded with `io.expand` and sorted by name; several URLs are concatenated in
  binding order. A file named twice raises.
- **Params.** None. The files are chosen by the URLs, and the threshold is fixed.
- **Files.** Grey 8-bit JPEGs, that is one component of 8 bits in the frame header. Anything else raises and
  says what the file is: a colour JPEG (`... is a JPEG of 8 bits and 3 components (a colour picture),
  1944x2592`), a 12-bit JPEG, a file that is not a JPEG (its first bytes are given). A mask saved as a colour
  JPEG with three equal samples raises too: the snippet does not reduce a colour file.

## What it returns

- **Values.** 1 where the JPEG's grey value is **128 or more**, 0 elsewhere. 128 is half the range: it
  separates the two groups of values wherever the compression moves a pixel by less than half the range. The
  stored greys are not returned, and nothing else is done to the mask: no cleaning, no filling, no relabelling.
  Which grey is the object is not something the file says. Bright is 1 here; a mask drawn dark on white comes
  out inverted.
- **Axes.** One file: `yx`. Several: `zyx`, z in the order of the URLs (a glob's files sorted by name). This is
  the rule of `image-tiles-glob-krokicki-9`, so a mask array and a picture array bound with the same number of
  files have the same y and x and the same planes. That the files pair plane for plane is for the binding's
  `reasons` to say: the snippet cannot see the other array.
- **dtype** `uint8`. **Voxel size** `None`: a JPEG's JFIF density and EXIF resolution are print sizes.
- **Access.** `plane`: a JPEG is decoded whole whatever the region. A plain URL or a stored zip member is read
  through `io.open`; a deflated member or a server without Range raises `NeedsFetch` and is staged whole with
  `io.fetch`. The last plane decoded is kept, so several regions of one plane cost one decode.
- **Open** reads the first 64 KiB of the first file (the whole file when its frame header lies further in) and
  decodes nothing. The array's y and x are that file's. The other files are read when `read` asks for their
  plane.

## What raises at `read`

These cannot be known from the first file's header, so they show when the plane is read:

- **A file of another size** than the first, or a later file that is colour, 12-bit or not a JPEG. The error
  names the file and both sizes. Files of several sizes are several arrays.
- **A grey JPEG that is not a binary mask.** A plane with more than a tenth of its pixels from 64 to 191, the
  middle half of the range, raises with the count and the file's value range. A grey picture bound as a label by
  mistake would otherwise come back as a tidy 0/1 array. The limit is far from what a mask does: discs covering
  26% of a synthetic 300x420 mask put 0.1% of the pixels there at JPEG quality 50, 1.0% at 20 and 1.9% at 1; the
  nine real masks read put none there. It is a check that the file is the kind this snippet reads, not a measure
  of the mask's quality, and a dark picture with few pixels above 63 passes it.
- **A JPEG cut short.** The decoder gives no error for one: it fills the missing rows with grey, 128 among the
  values, which would be read as foreground. A file with no end-of-image marker after its frame header raises.
  Bytes after the end marker are ignored.

## Known limits

- The threshold is fixed at 128 and is not a param. A file whose two groups of values do not lie on either side
  of 128 is not read correctly, and a border pixel of a strongly compressed mask can fall on either side: in the
  synthetic mask above, 0.06% of the pixels at quality 20 and 0.5% at quality 1 were on the other side than in
  the mask before compression; none at 50 and above.
- A later file that differs is found at `read` of its plane only. `harness smoke` reads plane 0;
  `harness describe --binding ... --planes N` reads N planes.
- Each file is read and decoded whole in memory, so this is for pictures of a camera's size, not for slides.
- One file is one plane. A set whose files differ in size cannot be one array.
- Tested on real data: plain https URLs on `raw.githubusercontent.com` (below). On synthetic files over the
  harness's range server, through the loader: stored and deflated zip members, both kinds of glob, a server
  without Range, baseline and lossless grey JPEGs at qualities 95 to 1, metadata longer than 64 KiB before the
  frame header, an EXIF block holding a colour thumbnail, and every error above. Not tested: a progressive JPEG
  (the environment's encoder writes none).

## Example

`examples/github-mp-idb-malaria-thin-smear.yaml`: MP-IDB, blood smears of malaria patients, 210 brightfield
RGB JPEGs with one mask each (1944x2592 in the files read), in a GitHub repository read at a pinned commit
through `raw.githubusercontent.com`. The binding holds the one pair of files whose URLs the record names, an Ovale
image read by `image-tiles-glob-krokicki-9` as `cyx` (3, 1944, 2592) and its mask read by this snippet as `yx`
(1944, 2592). The host has no directory index, so a glob cannot stand for a folder there: a binding of the whole
dataset lists the URLs, the pictures of a species under the raw and the masks of the same names in the same
order under the label, and gets `zcyx` and `zyx`.

What the files hold and what was tested:

- The bound mask `Ovale/gt/1707180816-0001-G_R.jpg` (71,804 bytes, baseline, JFIF and an EXIF block with a
  thumbnail) decodes to four values: 0 at 5,017,986 pixels, 1 at 123, 254 at 129 and 255 at 20,610. The array
  has 20,739 pixels of 1 (0.41%).
- Eight more masks, every thirteenth name of `Falciparum/mp-idb-falciparum.csv`, were downloaded for the test
  and hold the same four values and nothing between 1 and 254; they are 1944x2592 as well. All nine were read
  through the snippet, whole planes, and are equal to a separate decoding with `imagecodecs` taken at 128.
- `harness smoke` on the example: ok, raw `[3, 1944, 2592]`, label `[1944, 2592]`, no warnings, 2,985,418 bytes
  (the two files, each fetched once).
- `harness describe --binding`: 1 id (`id_min` 1, `id_max` 1), 2 components on the measured plane, where the
  greys unchanged gave 3 ids and a median of 115 components. On a binding of the nine pairs (`zcyx`
  `[9, 3, 1944, 2592]` and `zyx` `[9, 1944, 2592]`, `--planes 9`): 1 id on every plane, 1 to 11 components.
- `harness crop --n 4`: 4 crops, 2 boxes rejected for overlap; the four label PNGs are equal to the separate
  decoding at their boxes, and `harness preview` draws the mask outline on the infected cell. `harness verify`
  reports one error per crop, `crop.json has no licence`: the record block of the issue, which the test used,
  carries no licence.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
