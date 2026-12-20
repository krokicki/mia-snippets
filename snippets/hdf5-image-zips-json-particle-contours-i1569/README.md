# hdf5-image-zips-json-particle-contours-i1569

Reads a set of images kept **one per HDF5 file** in zips, and the particle outlines that **one nested JSON file**
holds for all of them: either the images (`read: image`, a raw: `zyx` in the files' dtype) or the outlines filled
as instance ids (`read: instance`, a label: `zyx` `uint16`). One image per z plane.

It was written for the nPSize deposit (554 images of nanoparticles from four laboratories, in 16 zips of four
Zenodo records, with `annotations.json` in a fifth), which no catalog snippet read: every HDF5 file names its one
dataset after itself, so no one key fits a glob, and the JSON is not COCO, labelme or any other layout in the
catalog. One snippet reads both sides so that the planes of a raw and of its label are chosen and ordered by the
same code.

## The files

- **An image** is an HDF5 file with one 2-D dataset of numbers named like the file: `2103076.h5` holds the dataset
  `2103076.h5`. The first dimension is y, the second x. A file without such a dataset raises and lists what it
  holds. The deposit's files are stored plain (contiguous, uncompressed, no attributes), each a member of a zip,
  deflated.
- **The JSON** lists every image:

  ```
  laboratory_N: {name: "BAM", microscope_N: {type: "SEM", data: {image_N: {
      name: "2103076.h5", path, npsize, width: 1536, height: 2048, pixel_size: 1.836,
      particles: {total: 20, particle_N: {annotation: {unit: "pixel", x: [...], y: [...]},
                                         measurements: {centroid, maximum_feret_diameter, ... in nm}}}}}}}
  ```

  An image is found by `name` = the HDF5 member's file name. `path`, `npsize` and `measurements` are not read.

Three things about these files are not what their names suggest, and each was settled on the data (all 554
images, see the example binding's reasons):

- **`width` is the number of rows and `height` the number of columns.** Image `2103076.h5` is listed as width
  1536, height 2048 and its dataset is `[1536, 2048]`; so are the other 233 images that are not square.
- **`x` is the column and `y` the row**, as the names say, whatever `width` and `height` suggest: over the
  1536 x 2048 images `x` reaches 2045 and `y` 1405. Against the pixels, the particles as read differ from their
  surroundings in every image of every microscope; mirrored or transposed they do not.
- **The outlines are contours traced on pixel masks, not outlines between pixels.** Every vertex is a whole
  number and every edge runs along a row, a column or a diagonal, which is what a contour tracer writes
  (OpenCV's `findContours` with `CHAIN_APPROX_SIMPLE`): the vertices are the outermost pixels of the particle.
  So a particle is every pixel **inside its contour or on it**. Filling pixel centres at half-integers instead
  would shift each particle by half a pixel and lose its last row and column.

## What it does

- **URLs**, the same for both forms: the JSON (the url ending in `.json`; in the deposit a zip member,
  `<annotations.zip>::annotations.json`, 94 MB inflated) and the zips of the images, each named whole (`<zip>`:
  all its `.h5` members), by glob (`<zip>::*.h5`, fnmatch syntax) or by member (`<zip>::<name>.h5`).
- **Planes.** The HDF5 members the urls stand for, zip after zip in the order of the urls and by name within a
  zip, less those `skip` names, and of those the ones whose `pixel_size` is `params.pixel_size`. A raw and its
  label bound with the same urls, `pixel_size` and `skip` have the same planes in the same order. The planes are
  independent images; z is not depth. A file the JSON has no image for raises at open (the error lists what the
  JSON has images for), and so does a file name that occurs twice. Images of the JSON whose files the urls do
  not name are not read, so a binding may bind a part.
- **One array, one shape, one voxel size, one dtype.**
  - *Voxel size*: `y` and `x` are the JSON's `pixel_size`, in nm. The JSON gives it no unit, but it is the
    factor between its two units: outlines are in pixels (`unit: pixel`), measurements in nm (`unit: nm`), and
    a particle's centroid in nm is its contour's centroid in pixels times `pixel_size` (within 2 pixels for
    99.7% of the 11,227 particles), and its largest Feret diameter in nm is its contour's largest extent in
    pixels times `pixel_size` (median ratio 0.98). The deposit's images have 14 pixel sizes, 0.17 to 5.87 nm,
    up to four in one zip, so an array holds the images of one: urls whose images have several raise and list
    them, and `pixel_size` picks one. z has no size.
  - *Shape*: every image of an array has the same `width` and `height`; images of several sizes raise and list
    them.
  - *Dtype*: an image array has the dtype of its first file. A file of another dtype raises when its plane is
    read, and, so that this is not found late, at open: the deposit's files are a 2048-byte header and the
    image, so a file's length over its pixels is the bytes a pixel takes, and files of one array that differ in
    it are refused with their names. `skip` leaves them out, and they are bound as an array of their own. In
    the deposit two of the 225 CEA images are `float64` (0 to 1) among `uint8` ones.
- **Label.** `particle_N` is filled with id `N + 1`; 0 is everything else. Ids restart in every image. Where
  two particles share pixels the smaller is on top (the lower number of two of one size). The part of a contour
  outside the image is cut off. A contour that is not closed is closed from its last vertex to its first. The
  fill is by nonzero winding number, so a contour that runs back along itself (a part one pixel wide) loses
  nothing.
- **Values as stored.** Nothing is scaled or converted.
- **`access`** is `plane`: a deflated member is staged whole (2 to 34 MB), and a label plane is filled whole.
  The last file and the last label plane are kept, so the crops of one image read it once.
- **Open** reads the JSON, the zips' directories and, for an image array, the first HDF5 file. A label reads no
  HDF5 file at all: its grid is the JSON's `width` x `height`, which an image read checks against each file.

## Params

| param | chosen how |
|---|---|
| `read` | `image` for the raw, `instance` for the label. |
| `pixel_size` | Leave it out first. If the images the urls name have more than one, the error lists them with their numbers of images and sizes (`0.918 (10 images of 1536 x 2048), 1.836 (24 images ...)`); bind one array per value. Matched to one part in a million, so `0.9116` finds `0.9116000000000001`. |
| `skip` | Only when open refuses the image array because its files differ in bytes a pixel: the error names the files of each kind. Give the label the same `skip`. |

Nothing here needs `harness describe`.

## What the label means

- **0 is not always background.** Not every particle of an image is outlined: in the overlays looked at (one
  image per microscope) single particles with a clear edge are, and many in agglomerates or at the image's edge
  are not, so an unoutlined particle is 0 like the substrate. A human should decide whether that serves as an
  instance label.
- The ids are a particle's number in its image, not a class: `segmentation_type: instance`.
- 0.3% of the labelled pixels of the deposit lie in more than one particle (touching particles whose masks
  overlap); every particle keeps pixels of its own.

## Limits

- Images of one array must agree in size, `pixel_size` and dtype; nothing is padded or converted. The deposit
  needs 15 arrays (see the example).
- Vertices must be whole numbers with `unit: pixel`; an outline between pixels (fractional vertices) raises
  rather than being filled by a rule it was not made for.
- The check of dtypes at open takes the files to be stored plain, as the deposit's are. Compressed or chunked
  HDF5 files could be refused there although they agree; the read's own check is exact.
- The JSON is read whole at every open (0.3 s; the polygons kept are a few MB).
- `afm_height` and the other measurements are not presented.

## Tested on

`examples/zenodo-5577401-npsize-nanoparticle-sem-tem-afm.yaml`: all 554 images as 15 raws with their labels.
