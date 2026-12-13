"""Deterministic crop, resize, and format conversion for business images."""
from io import BytesIO

from PIL import Image, ImageOps

from flowcraft.artifacts.content import OutputFormatError
from flowcraft.artifacts.formats import MAX_IMAGE_PIXELS, image_format


def transform_image(raw, operation, parameters):
    source_format = image_format(raw)
    if source_format not in {'png', 'jpeg'}:
        raise OutputFormatError('Image operations accept PNG or JPEG input')
    with Image.open(BytesIO(raw)) as source:
        if getattr(source, 'n_frames', 1) != 1:
            raise OutputFormatError('Image operations require one still image')
        image = ImageOps.exif_transpose(source).convert('RGBA')
    if operation != 'convert':
        width, height = int(parameters['width']), int(parameters['height'])
        if width * height > MAX_IMAGE_PIXELS:
            raise OutputFormatError('The requested image exceeds the pixel limit')
        if operation == 'crop':
            x, y = int(parameters['left']), int(parameters['top'])
            if x + width > image.width or y + height > image.height:
                raise OutputFormatError('The crop region must be inside the image')
            image = image.crop((x, y, x + width, y + height))
        else:
            image = image.resize((width, height), Image.Resampling.LANCZOS)
    desired = parameters['format']
    pixels = image if desired == 'png' else Image.alpha_composite(
        Image.new('RGBA', image.size, 'white'), image).convert('RGB')
    output = BytesIO()
    if desired == 'jpeg':
        pixels.save(output, format='JPEG', quality=95, subsampling=0)
    else:
        pixels.save(output, format='PNG')
    encoded = output.getvalue()
    with Image.open(BytesIO(encoded)) as observed:
        observed.load()
        if (observed.format.lower() != desired or observed.size != pixels.size
                or desired == 'png' and observed.convert('RGBA').tobytes() != pixels.tobytes()):
            raise OutputFormatError('The produced image failed format, size, or pixel verification')
    return encoded
