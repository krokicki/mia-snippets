# image-tiles-glob-i403

Reads a set of one-image files, PNG, JPEG or one-image TIFF, and presents it as one array: one file per z
plane, or no z axis for a single file. Supersedes `image-tiles-glob-krokicki-344`. For every file that snippet
reads it presents the same array (axes, shape, dtype, voxel size, access, values), it keeps its two params
(`samples`, `dtype`) with the same meaning, and it refuses what that snippet refuses. Three things are new, all
for a set of many files of which one is bad:

1. **A file that cannot be decoded is named.** `image-tiles-glob-krokicki-344` evaluates `tif.series[0]`; when
   the bytes of a TIFF end at or before the first IFD its header points to, tifffile logs `invalid offset to
   first page`, the file has no page, and the read ends with `IndexError: list index out of range`, without a
   URL. Here that file, and any file the decoder raises on, ends in a `ValueError` that gives the URL, the
   number of bytes read and by which call, the size the file handle states (`fh.seek(0, 2)`), the local file
   the bytes came from when they came from one, and for a TIFF the byte order, kind and first-IFD offset of its
   header against the bytes read.
2. **One more read before it raises.** The file is read again by the other path, `io.fetch(url)` after
   `io.open(url).read()`, and that read is used when it decodes. When it does not, the error says which of
   three things was seen (below).
3. **`exclude`** leaves files out of the expansion of the urls by name, so the array can be bound without a
   file that an error has named.

Why it exists: `s-biad1851-antibiotic-moa-brightfield` is 86,400 one-image TIFFs in eight HTTP directories.
`harness smoke` passed on it with `image-tiles-glob-krokicki-344`, and two stage jobs then ended with the bare
`IndexError` on a file that no log names (tifffile: `invalid offset to first page 10806800`). The file has not
been found, so this snippet was tested on a good file of the set cut before its IFD.

## What is read

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`; `*` also crosses `/`). A glob is expanded with `io.expand` and sorted by name; several URLs are
  concatenated in binding order, and a file named twice raises. Two arrays bound with globs over sibling
  directories (`Images/*.tif` and `Masks/*.png`) pair plane for plane when the two directories hold the same
  base names. The snippet cannot check that across arrays, so the binding's `reasons` must say why the names
  pair.
- **Files.** PNG (8 or 16 bit, grey or colour), JPEG, a TIFF that tifffile reads as a single `YX` or `YXS`
  series, or an Olympus SIS (analySIS) RGB TIFF of one `YXS` page whose `OlympusINI` tag counts the page's
  samples as bands (tifffile reports it as a series `CYXS` (S, Y, X, S); the page is read). The format is told
  from the first bytes, not from the name. Every file of one array must give the same shape as the first, and
  the same dtype unless `dtype` is set; one that differs raises at `read`. A TIFF that is whole and is not one
  image raises with its page count, its series (kind, axes, shape) and its first page (axes, shape);
  multi-page TIFF stacks belong to `tiff-zip-member`.
- **Axes.** A file without samples is `zyx`. A file with samples is `zcyx`, `c` in the file's sample order
  (R, G, B). With one file the `z` axis is dropped (`yx`, `cyx`). `z` counts files; it is not a depth.
- **Values** are the decoder's (`imagecodecs` for PNG and JPEG, `tifffile` for TIFF), unchanged: a mask PNG
  returns its stored ids. JPEG is lossy, so a JPEG is fit for raw images, not for class ids.
- **Access.** `plane`: one file is one z plane, and any region of it costs the whole file. A stored member or a
  Range-capable plain URL is read through `io.open`; a deflated member (or a server ignoring Range) raises
  `NeedsFetch` and is staged whole with `io.fetch`. `open_array` reads only the first file (shape, dtype, and
  the params are tried on it); the other files are fetched when `read` asks for them. The last decoded file is
  kept, so reading the three `c` planes of one tile decodes it once.
- **dtype.** `params.dtype` when set, else the first file's. **Voxel size:** `None`: PNG, JPEG and TIFF
  resolution fields describe print size, and one array is many files.

## Params

None is needed for a set of whole files of one shape and dtype without samples. None needs `harness describe`.

- **`samples: grey`.** For files whose samples are identical copies: a class map or grey image saved as RGB.
  Sample 0 is returned and the array has no `c` axis. Samples that differ raise, so a colour image is never
  silently reduced to its red channel. A file without a sample axis passes through. Chosen from what the record
  says of the image; when the record is silent, set it and read: the error says when the samples differ.
- **`dtype`**, for a set whose files do not all store the same integer dtype (`int8` ... `uint64`). Every file
  is converted to it with no value changed: a file holding a value the dtype cannot hold raises with the file
  and its value range, and so does a float file. Chosen from the error of a read without it, which names the
  two dtypes and this param.
- **`exclude`**: a list of file names, or of globs over file names (`fnmatch`, case-sensitive), left out of the
  files the urls stand for. A pattern is matched against a file's name, its last path component as the URL
  spells it (percent-encoded where the directory index spells it so), and for a zip member also against its
  whole member path, so `b/x.tif` leaves out one member where `x.tif` leaves out every member of that name.
  It applies to the whole expansion, plain URLs included. A pattern that matches no file raises and lists the
  nearest names, the number of files and their names (the first eight and last two of a long list), and a list
  that drops every file raises. Chosen from the error that names an undecodable file: it ends with the list
  to set, `params.exclude: ['<name>']`. The planes after a dropped file move up by one, so an array that pairs
  with this one plane for plane needs the same `exclude`, and the binding's `reasons` must say which error
  named the file.

## A file that cannot be decoded

A read is **damaged** when fewer (or more) bytes came than the handle states, when a TIFF's bytes hold no page
or no series, when a PNG ends inside its header, or when tifffile or imagecodecs raises on the bytes (anything
but `MemoryError`). It is not damaged when the file is whole and is something this snippet does not read (a
stack, a palette PNG, no image at all): those raise at once as in `image-tiles-glob-krokicki-344` and are not
read twice.

A damaged read through `io.open` is followed by one `io.fetch(url)`:

| second read | outcome |
|---|---|
| other bytes, and they decode | the image of the second read is returned; one warning is logged (logger `image-tiles-glob-i403`) with the URL, the first read's size and what failed |
| other bytes, damaged too | `ValueError` with both reads: sizes, what failed, both headers |
| the same bytes, from a second download | `ValueError`: "both reads agree, so the copy the server sends is short or damaged, not one transfer" |
| the same local file as the first read | `ValueError`: "says nothing new: the copy the harness holds for this URL is short or damaged" |
| it fails (not the byte cap, not a host) | `ValueError` with the first read and the second's error |

The fourth row is the case of a job that reads from the harness's dataset cache (a stage after `harness
fetch`): `io.open` hands out the cached file and `io.fetch` returns the same path, so nothing is asked of the
server and the snippet cannot say whether the server's copy is whole. The error gives the path of that copy.
`BudgetExceeded` and `HostNotAllowed` from the second read pass through unchanged: the limits are the
harness's to report. A file that `io.open` cannot read (`NeedsFetch`: a deflated zip member, a server without
Range) has been staged by `io.fetch` already; there is no other path, and the error says so.

For a file whose IFD lies behind its pixel data (both TIFF kinds of this dataset: data from byte 8, the IFD in
the last 2.2 kB), every cut before the IFD leaves no page, and the error reads:

```
<url>: cannot be decoded as one image: the TIFF holds no page in these bytes. 10268154 bytes were read by
io.open(url).read(); the file handle states a size of 10268154 bytes. Its little-endian classic TIFF header puts
the first IFD at byte 10268254, at or past the end of the 10268154 bytes read. A second read, by io.fetch(url),
gave the same 10268154 bytes: both reads agree, so the copy the server sends is short or damaged, not one
transfer. To bind the array without this file, name it in params.exclude: ['r01c01f02p01-ch1sk1fk1fl1.tiff']
```

## Known limits

- With this harness the size a handle states and the bytes it reads cannot differ: a range handle's size is
  the HEAD's, each ranged answer is checked against the length asked for, and a local file states its own
  size. The comparison is made all the same; what it would catch is a handle that reads short.
- Only what fails to decode is caught. A TIFF cut inside the last tag values after its IFD decodes to the same
  pixels (measured: the E. coli file cut 300 bytes and 1 byte before its end), a TIFF cut one byte inside an
  LZW tile decodes too, and a JPEG cut in half decodes without an error to another image. No check here sees
  those when the handle states the cut size.
- The second read costs the file's bytes once more against the job's cap, once per damaged read; a file that
  stays damaged raises, so that is one extra file per failing job.
- The repaired read is reported by a log line only; `Array` has no place for it.
- `exclude` matches names as the URL spells them. A name holding `[`, `*` or `?` is itself a pattern.
- `open_array` cannot tell that a later file differs or is damaged: it shows at `read` of that plane.
  `harness smoke` reads plane 0 of each array, so only a read of every plane shows them all.
- The Olympus SIS rule is that of `image-tiles-glob-krokicki-344` (one page `YXS`, series `CYXS` with shape
  `(S,) + page shape`, kind `sis`), written against tifffile 2026.9.20.
- A palette PNG or a 1/2/4-bit grey PNG raises: the decoder would replace the stored indices. Samples are
  exposed as stored (an RGBA file has 4 `c` planes); there is no param to pick one.
- Each file is read whole into memory, so this is for tiles, not for large images. No pyramid levels.

## Example

`examples/s-biad1851-antibiotic-moa-brightfield.yaml`: the eight plate directories of BioStudies S-BIAD1851 on
`ftp.ebi.ac.uk`, bound as 20 raw arrays, `zyx` `uint16`: one per K. pneumoniae plate (2400 files each,
uncompressed) and one per E. coli plate and channel (LZW, 512x512 tiles; ch4 brightfield, ch1, ch2, ch3). No
params, no labels (the annotation is a treatment per image). `harness smoke`, 2026-12-15: ok, no warnings, no
errors, 261,288,417 bytes; shapes (2400, 2160, 2160) four times, then (4800, 2160, 2160) for every E. coli array
except Plate 1 ch4 and Plate 3 ch4 (4798) and Plate 2 ch3 (4799).

Those five planes are not this snippet's doing. The directory index of this host is not the same page each time
it is fetched: Plate 1's page listed 19200 names in one run and 19198 ten minutes later (two ch4 names absent),
and the pages of Plates 2 and 3 listed three files with a trailing `/`, as directories, which `io.expand` skips.
Four of the five files were then read by their URLs and are whole 2160x2160 images; the fifth request ended in a
502 from the proxy. A job reads the names of the page it received, so a z index does not name the same file in
every job; the error of this snippet names the file by URL for that reason.

How it was tested (tifffile 2026.9.20; the tests are not part of the pull request, which may add one snippet
directory only):

- **The issue's case, on the dataset's own bytes.** `240711 E coli Plate 1 Non-confocal/Images/
  r01c01f01p01-ch1sk1fk1fl1.tiff` (10,270,378 B, IFD at 10,268,254) cut 100 bytes before its IFD and served by
  the harness's range server as the second of three files, after `r01c01f02...` (10,618,513 B) and before a
  K. pneumoniae file, through the real loader and `IO`: `open_array` gives `zyx` (3, 2160, 2160) `uint16`, plane
  0 equals tifffile's decoding, plane 1 raises the error quoted above (URL, 10268154 bytes, the stated size,
  IFD offset 10268254, "both reads agree"; the file was requested by range twice over), and plane 2 reads
  after it. `image-tiles-glob-krokicki-344` on the same files raises `IndexError: list index out of range`.
- **The same file in the dataset cache** (`io.fetch` before the read, as a stage after `harness fetch`): the
  error names the cached path, says both reads are of that file, and no request goes to the server.
- **A second read that decodes**, with an `io` whose `open` hands out the cut bytes for that URL while
  `fetch` gets the whole file: the plane equals tifffile's decoding of the whole file and one warning is
  logged. Three first reads: cut before the IFD with the cut size stated; the same with the whole size
  stated; one byte short of the stated size (bytes that decode, and are still not used).
- **Other damage**: cut one byte and 60 bytes into the IFD (`TiffFileError`), 6 bytes, a big-endian file and a
  BigTIFF cut inside their pixels (the error adds where the page's data end by its IFD), a BigTIFF header
  pointing at no IFD, a PNG cut in half and one cut inside its header, a deflated zip member cut before its
  IFD ("no second way"), a second read that differs and fails, a second read that raises `OSError`, and a
  byte cap that the second read passes (`BudgetExceeded` is raised, not a `ValueError`).
- **`exclude`**: a name, a glob, plain URLs, a zip member by name (both members of that name) and by path
  (one); a pattern that matches nothing (alone and beside one that matches), a list that drops everything, a
  string, an empty list and a non-string entry raise. On the host: K. pneumoniae Plate 1 with
  `exclude: [r01c01f01p01-ch1sk1fk1fl1.tiff, 'r08c12f2[0-5]*']` is (2393, 2160, 2160), and its first and last
  planes equal tifffile's decoding of `r01c01f02...` and `r08c12f19...`.
- **Unchanged otherwise**: the same axes, shape, dtype, access and values as `image-tiles-glob-krokicki-344`
  on the two real E. coli files, the K. pneumoniae file, RGB TIFF, PNG and JPEG, grey TIFF (plain, LZW tiles,
  ImageJ) and PNG, mixed dtypes with `dtype`, grey-as-RGB with `samples: grey`; a three-page stack is refused
  with the same message and one request, and shape, dtype and param errors are the same.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
