# tiff-zip-member-bilevel-i335

Reads one TIFF (single page or multi-page) with `tifffile`, from a zip member (`<zip url>::<member>`) or a
plain URL. Exactly one URL per array, no glob. What it adds to the `tiff-zip-member` family:

- **A 1-bit (bilevel) page is returned by the colour of its pixels, not by its stored bits.** The array is
  `bool`, `True` where the pixel is white, as the page's PhotometricInterpretation defines white:

  | photometric | white is | `foreground: white` (default) returns | `foreground: black` returns |
  |---|---|---|---|
  | `MINISWHITE` (0) | stored 0 | `stored == 0` | `stored == 1` |
  | `MINISBLACK` (1) | stored 1 | `stored == 1` | `stored == 0` |

  A page of 8 bits and more is returned as stored (see Known limits), so the same snippet reads the images a
  mask belongs to.

Why it exists: a bilevel TIFF says which of its two stored bits is white. `MINISWHITE` is the fax and scanner
convention and what many tools write for a 1-bit mask; its white pixels are stored as 0. `tifffile` returns the
stored bits, and so does every snippet that returns what it decodes (`tiff-zip-member-4`, `tiff-zip-glob-rgb`).
A mask whose objects are drawn white then comes back nonzero on the background. That is
`bbbc003-mouse-embryos-dic`: all 15 foreground masks are 1-bit `MINISWHITE`, their stored bits are nonzero on
88.9-92.6% of the image (the background), and a binding with `tiff-zip-member-4` passes smoke while its label
marks everything but the embryo. With this snippet the same picture gives the same mask whichever photometric
it was saved with.

- **One file per array.** A set of files that differ in shape (here one pair of 15 is 480x640, the others
  640x480) is bound one file per entry, each label `pairs_with` its own raw.
- **Strips.** Of a page stored in strips, only the strips that hold the rows a read asks for are fetched and
  decoded (with tifffile's own segment decoder: CCITT, PackBits, LZW, deflate, uncompressed, 1-bit rows that
  end inside a byte); columns are cut after decoding. A tiled page, a page with separate sample planes, a JPEG
  page and a page with a missing strip are decoded whole by `tifffile` and then cut. The values are the same
  either way.
- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open`
  (`access: plane`): the header, the IFDs and the strips asked for. A deflated member (or a server without
  Range / Content-Length) raises `NeedsFetch`; the snippet then stages the whole file with `io.fetch`
  (`access: file`). `open_array` reads headers only.
- **Axes.** tifffile's `series[0].axes` mapped to `czyx`: `Z`/`Q`/`I` → `z`, `C`/`S` → `c`, `Y`, `X`; size-1
  axes other than y/x are dropped and the file's order is kept. A multi-page bilevel file is `zyx`, each page
  read by the rule above (pages of one series share their photometric). Any other axis fails at open with the
  file's axes and shape in the message; there is no `axes` override.
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` (with units), or ImageJ `unit` + `X/YResolution` + `spacing`.
  Otherwise `None` (plain TIFF resolution tags describe print size, not voxels).

## Params

- `foreground` (optional, `white` or `black`): the colour of a 1-bit page's pixels that is `True`. Leave it out
  (`white`) for a mask as image software shows it, objects white on black; that is what "honouring the
  photometric" means and it needs no knowledge of the file. Set `black` when the objects are the black pixels:
  line art, a scanned drawing, a mask saved as ink on paper. How to choose without any other tool: bind with no
  params and run `harness describe --binding`; `fraction_nonzero` is the share of white pixels. Objects that
  cover a small part of the field give a small fraction; a fraction near 1 for such objects means they are the
  black pixels (`foreground: black`), with the reason in the binding.

  The file says what it has in the error of a param that does not fit it:
  - any other value: `params.foreground 'stored' is not one of white, black; the file has a bool page (1 bit per
    sample) with photometric MINISWHITE: its stored 0 is white and its stored 1 is black`;
  - set on a page that is not 1-bit: `params.foreground is set, but the file has a uint8 page (8 bit per sample)
    with photometric MINISBLACK, which is returned as stored: ...`.

## Known limits

- Pages of 8 bits and more are returned as stored, whatever their photometric: an 8-bit `MINISWHITE` grey
  image is not inverted, a palette image is its indices. Only 1-bit pages are read by colour.
- A 1-bit page whose photometric is neither `MINISWHITE` nor `MINISBLACK` (a palette of two colours, a
  transparency mask) fails at open with the photometric it has: white and black are not defined for it.
- The stored bits of a bilevel page are not offered as such; `foreground: black` on a `MINISWHITE` page and
  `foreground: white` on a `MINISBLACK` page are the stored bits.
- No `axes`, `channel`, plane or row-run params: for those, on files that need no photometric,
  `tiff-zip-member-4`.
- Only `series[0]`; other series and pyramid levels are ignored. A generic multi-page TIFF makes tifffile read
  every IFD at open.
- A strip is the smallest unit decoded: a page saved as one strip is decoded whole.
- A deflated zip member is staged whole, however large.
- `voxel_size_nm` units other than nm/µm/mm are treated as unknown.

## Example

`examples/bbbc003-mouse-embryos-dic.yaml`: BBBC003, 15 DIC images of mouse embryos and their hand-drawn
foreground masks, two zips at `data.broadinstitute.org` whose members are all deflated (`access: file`; both
zips are 3.2 MB together). Every member is bound, one raw and one label per file name, no params.

| members | page | read as |
|---|---|---|
| 14 masks | 640x480, 1-bit, `MINISWHITE`, CCITTRLE, 38 strips of 17 rows | `bool`, `True` on the white pixels |
| mask `7_19_M2E15.tif` | 480x640, 1-bit, `MINISWHITE`, uncompressed, 1 strip | the same |
| 14 images | 640x480, uint8, `MINISBLACK`, PackBits, 38 strips | as stored |
| image `7_19_M2E15.tif` | 480x640, uint8, `MINISBLACK`, uncompressed, 40 strips | as stored |

Checked through this snippet on all 15 pairs, `7_19_M2E15` read directly after `7_19_M1E3`:

- every label equals the complement of tifffile's whole-page decode and every raw equals it, whole and on five
  regions each (corner patches, an inner box, two rows across a strip border, a reversed stepped slice);
  `foreground: black` gives the stored bits;
- the label is `True` on 7.4-11.1% of each image (`harness describe --binding`: `fraction_nonzero`
  0.0738-0.1105, one 4-connected component per mask), where the stored bits are nonzero on 88.9-92.6%;
- the `True` region lies on the embryo: the image's mean gradient magnitude is 3.7-7.7 times higher inside it
  than outside on every pair, and the overlays of `harness preview` outline the embryo;
- `harness smoke` is ok with no warnings (label dtype `bool`, as the record says), `harness crop --n 8` makes 8
  crops with labels on them, and `harness verify` passes them once the record carries a licence (the issue's
  record block has none, which is verify's only error).

The files state 72 dpi print resolution and no voxel size, so `voxel_size_nm` is `None`; the record's 420 nm
comes from the dataset's description. The image `7_19_M2E15.tif` has a dark line in its first row, columns 0-383
(its minimum is 16 where the others' are 61-82); it is in the file and returned as it is.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
