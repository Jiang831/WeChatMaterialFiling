"""Compare three explicitly selected local files. Never infer sender identity or source quality."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT / '.r4-product/python-deps'), str(PROJECT / 'src')]
from full_media import image_check, video_check
from r4d_archive import metadata


def fingerprint(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').digest()


def jpeg_evidence(path):
    """Compare displayed pixels separately from the JPEG bytes outside APP/COM."""
    from PIL import Image, ImageOps
    from media_equivalence import jpeg_layout
    data = path.read_bytes()
    segments, _, _ = jpeg_layout(data)
    coding = hashlib.sha256()
    offset = 0
    for marker, start, _, end in segments:
        if 0xe0 <= marker <= 0xef or marker == 0xfe:
            coding.update(memoryview(data)[offset:start])
            offset = end
    coding.update(memoryview(data)[offset:])
    with Image.open(path) as image:
        rgb = ImageOps.exif_transpose(image).convert('RGB')
        pixels = hashlib.sha256()
        for y in range(0, rgb.height, 128):
            pixels.update(rgb.crop((0, y, rgb.width, min(y + 128, rgb.height))).tobytes())
        return rgb.size, pixels.digest(), coding.digest()


def compare(kind, paths):
    if kind not in ('image', 'video', 'file') or len(paths) != 3:
        raise ValueError('INVALID_SELECTION')
    paths = [Path(os.path.abspath(p)) for p in paths]
    for i, path in enumerate(paths):
        if os.name == 'nt':
            import ctypes
            if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3:
                raise ValueError('LOCAL_FIXED_DISK_REQUIRED')
        if any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)) or not path.is_file():
            raise ValueError('REGULAR_FILE_REQUIRED')
        if any(path.samefile(other) for other in paths[:i]):
            raise ValueError('INDEPENDENT_SAMPLES_REQUIRED')
        if not 0 < path.stat().st_size <= 2 * 1024**3:
            raise ValueError('INVALID_SIZE')
    digests = [fingerprint(p) for p in paths]
    meta = []
    sizes = []
    jpeg = []
    for path in paths:
        if kind == 'image':
            ext, error = image_check(path)
            if not error and ext == '.jpg':
                jpeg.append(jpeg_evidence(path))
                sizes.append(jpeg[-1][0])
        elif kind == 'video':
            info, error = video_check(path, shutil.which('ffmpeg'), shutil.which('ffprobe'))
            if not error:
                sizes.append((info['display_width'], info['display_height']))
        else:
            error = None
        if error:
            raise ValueError(error)
        meta.append(metadata(path, kind) if kind != 'file' else {})
    if digests != [fingerprint(p) for p in paths]:
        raise ValueError('SAMPLE_CHANGED')
    report = {
        'schema': 'wmf.sample-comparison.v1', 'kind': kind,
        'original_matches_export': digests[0] == digests[1],
        'export_matches_archive': digests[1] == digests[2],
        'original_matches_archive': digests[0] == digests[2],
        'message_identity': 'REQUIRES_SEPARATE_CHECK',
        'production_gate': 'BLOCKED',
    }
    if len(sizes) == 3:
        report['display_sizes'] = sizes
    if len(jpeg) == 3:
        for label, i in (('original', 0), ('export', 1)):
            report[label + '_rgb_matches_archive'] = jpeg[i][:2] == jpeg[2][:2]
            report[label + '_outside_app_com_matches_archive'] = jpeg[i][2] == jpeg[2][2]
    if kind != 'file':
        report['capture_present'] = [bool(m.get('capture')) for m in meta]
        report['capture_matches_original'] = (
            meta[0]['capture'] == meta[2]['capture']
            if meta[0].get('capture') and meta[2].get('capture') else None)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind', choices=('image', 'video', 'file'))
    for name in ('original', 'export', 'archive'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    try:
        result = compare(args.kind, [args.original, args.export, args.archive])
    except (OSError, ValueError, RuntimeError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) and str(exc).replace('_', '').isupper() and str(exc).isascii() and str(exc).replace('_', '').isalpha() else 'SAMPLE_CHECK_FAILED'
        print(json.dumps({'status': 'BLOCKED', 'reason': reason}))
        sys.exit(2)
    print(json.dumps(result, indent=2))
    sys.exit(0 if result['export_matches_archive'] else 1)
