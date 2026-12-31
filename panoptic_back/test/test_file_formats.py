import pytest
from PIL import Image as PilImage

from panoptic.core.file_source.local_reader import LocalFileSourceReader, _process
from panoptic.core.file_source.processing import IMAGE_EXTENSIONS
from panoptic.panoptic_databases.media.reader import LargeType

# extension → PIL format used to write the sample file
FORMATS = {
    '.jpg': 'JPEG', '.png': 'PNG', '.gif': 'GIF', '.webp': 'WEBP', '.tif': 'TIFF',
    '.avif': 'AVIF', '.bmp': 'BMP', '.jp2': 'JPEG2000',
}


def test_every_sample_format_is_imported():
    assert set(FORMATS) <= set(IMAGE_EXTENSIONS)


@pytest.mark.parametrize('ext,pil_format', FORMATS.items())
def test_local_import_scans_and_thumbnails_format(project, tmp_path, ext, pil_format):
    path = tmp_path / 'photos' / f'photo{ext.upper()}'  # extension match is case-insensitive
    path.parent.mkdir()
    PilImage.new('RGB', (64, 48), 'red').save(path, pil_format)
    (path.parent / 'notes.txt').write_text('not an image')

    _, items = LocalFileSourceReader(project, str(path.parent)).scan()
    assert [i.name for i in items] == [path.name]

    result = _process(str(path), [LargeType(1, 'tiny', 'webp', 32, 32, True, 0)])
    assert (result.width, result.height) == (64, 48)
    assert result.error is None and result.images.small and [i for i, _data in result.images.large] == [1]
