# tiff-particlepositions-lines-krokicki-248

Reads one single-page grey TIFF at a plain URL, or the particles of the text file that annotates it, painted on
the image's grid. Written for the RAW images of the TEM virus dataset (Mendeley `x4dwwfwtw3`,
`context_virus_RAW/<split>/<class>/<n>.tif` with `particle_positions/<n>_particlepositions.txt`), whose download
URLs are S3 objects without a file name.

- **URLs.** Plain URLs only (no zip members, no globs).
  - **Raw:** one url, the image.
  - **Label:** two urls, the image and its particle positions file, in either order. The snippet tells them
    apart by their first bytes (TIFF magic is the image; the text begins `image size`), since the urls carry no
    name. Of the image only the header is read. The text file's `image size` line must equal the TIFF's width
    and height, which is the one check that the two files belong together: images of the same size pass it, so
    the binding's `reasons` say why the two are a pair.
- **Image.** A TIFF of one page and one series with axes `YX` (grey, MINISBLACK or MINISWHITE), any dtype, either
  byte order, classic or BigTIFF. It is `yx`, values and dtype as stored (MINISWHITE is not inverted). A file of
  several pages, an RGB or a palette image is refused, and the error says what the file holds (pages, series,
  axes, shape, dtype).
- **Reading.** A page stored uncompressed in one run of rows (the dataset's files: one strip) is read by range:
  a `read` fetches the rows it is asked for, as one range, and cuts the columns from them (`access: chunk`);
  such a file that is shorter than its header says fails at open. A compressed or tiled page is decoded whole
  at the first `read` and kept (`access: plane`).
- **Voxel size.** From the file's OlympusSIS tag (33560, written by analySIS / iTEM): `pixelsizey` and
  `pixelsizex`, metres, as nm. `None` in a file without the tag. The TIFF's XResolution / YResolution are not
  used (the tested file has 200 with no unit). In the tested file the tag gives 0.7232 nm, which is `Xscale` /
  `Yscale` of the image's `tags/<n>.tif_tags.csv`; that csv is not read and need not be bound. A label reports
  its image's voxel size.
- **Particle positions file.** Text, lines ending LF or CRLF, blank lines and a UTF-8 byte order mark ignored:

  ```
  image size
  1376;1032            width;height of the image in pixels
  particleposition     starts a particle
  801;602              x;y, whole numbers: one line is a centre, several are the vertices of a centreline
  ```

  `x` is the column and `y` the row, counted from the image's first column and first row (checked on the tested
  image: x 801, y 602 is the middle of its one virus particle, x 602, y 801 is background). They are taken as
  0-based pixel indices; the file does not say, and a particle a hundred pixels wide cannot tell. Anything else
  raises with the line number: a line that is neither `particleposition` nor two whole numbers (a decimal, a
  third field), a point before the first `particleposition`, a `particleposition` without a point (a file cut
  short). A file with no `particleposition` line is an image without particles: the label is all 0.
- **Label array.** `yx` on the image's grid, `uint16` (`uint32` from 65536 particles). 0 is background. A
  particle's id is the 1-based number of its `particleposition` block in the file; ids restart in every file.
  A particle of one point marks that pixel. A particle of several points marks its centreline, the straight
  lines that join its points in file order (not closed): the pixels whose centres are within half a pixel of a
  line, which is a connected line one pixel thick. With `radius` r the mark is every pixel whose centre is
  within r pixels of the point or the centreline. A pixel in reach of several particles holds the nearest one,
  the lower id of two equally near. A point outside the image is not an error: the part of a mark that lies
  inside the image is painted (a particle wholly outside leaves no pixel).
  A region is painted from the points in memory, the segments in reach of the region only; `access: plane`
  lets the harness search a whole label plane when it aims crops.

## Params

- **`radius`** (label only; default 0; 0 to 255 pixels). The size of the mark, as above: 0 is the bare point or
  the one-pixel line; r is a disc 2r + 1 pixels across or a stroke that wide with round ends, cut at the image's
  edge. The file gives centres and centrelines and no particle size, so it is chosen by whoever binds, to make
  the marks visible (a single pixel is lost in a preview and at the first level of a label pyramid), and smaller
  than the particles: measure a particle's width in the image, in pixels. The dataset's pixel size differs per
  image (0.26 to 5.57 nm per its page), so a radius that suits one image may be large for another. With a
  `radius` on an image alone, or a value that is not a whole number in 0..255, the open fails and says so.

No param needs `harness describe`: the snippet finds the image and the text file among the urls itself, and its
errors say what a file holds when it is not what the snippet reads.

## Known limits

- **Tested on one real pair**: `train/CCHF/1070.tif` (1376 x 1032, uint8, one uncompressed strip, MegaView III)
  and its positions file (46 bytes, one particle of one point). The record names no other object urls, and the
  dataset's own file links (`data.mendeley.com/public-files/...`) answer scripted clients with a challenge page,
  so no other file could be looked at. Centrelines (several points in a block), 16-bit, big-endian, compressed,
  tiled and BigTIFF images, CRLF text and points outside the image were tested on synthetic files only.
- The dataset's file list has RAW images of 1,424,039 bytes (as the tested one), 4,199,094 bytes (2048 x 2048,
  uint8 per the record) and a few of 2,844,071 bytes, which is the tested size with twice the pixel bytes: a
  16-bit page, or something else. A 16-bit `YX` page is read as it is stored; two pages or two samples per pixel
  are refused with what the file holds.
- Whether a 2048 x 2048 (Morada / iTEM) file has the OlympusSIS tag is not known; without it `voxel_size_nm` is
  `None` and the pixel size has to come from the image's tags csv, which this snippet does not read.
- 0- against 1-based coordinates is not decided (above); the difference is one pixel.
- A centreline is drawn as straight lines between its points, as the file gives them, not as a smoothed curve,
  and a mark is a centre or a centre line with the binding's `radius`, never the particle's outline. Where the
  dataset marks a cluster of particles with one centreline, the label holds one id for the cluster.
- The virus class of an image is the name of its folder, which is neither in the files nor in the urls; the
  label holds particle ids, not classes.
- One image per array. A binding of many images lists one raw and one label per image.
