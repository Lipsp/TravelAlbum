import json
import subprocess
from pathlib import Path
from uuid import UUID

EXIF = Path(__file__).resolve().parent / 'tools/node_modules/exiftool-vendored.exe/bin/exiftool.exe'
TAGS = ['ContentIdentifier', 'MediaGroupUUID', 'MicroVideo', 'MicroVideoOffset', 'MotionPhoto',
        'ContainerDirectory', 'MotionPhotoVideo', 'EmbeddedVideoType', 'EmbeddedVideoFile']
MAX_CLIP = 128 * 1024**2


def metadata(path):
    result = subprocess.run([str(EXIF), '-config', '', '-j', '-n', '-struct', *['-' + tag for tag in TAGS], str(path)],
                            capture_output=True, timeout=20, check=True)
    return json.loads(result.stdout)[0]


def identifier(tags):
    value = tags.get('ContentIdentifier') or tags.get('MediaGroupUUID')
    if not isinstance(value, str):
        return None
    try:
        key = UUID(value)
        return key.hex if key.int else None
    except ValueError:
        return None


def clip_range(tags, size):
    length, padding = 0, 0
    if tags.get('MicroVideo') == 1:
        length = tags.get('MicroVideoOffset')
    elif tags.get('MotionPhoto') == 1:
        for entry in tags.get('ContainerDirectory') or []:
            item = entry.get('Item', {})
            if item.get('Semantic') == 'MotionPhoto':
                length, padding = item.get('Length'), item.get('Padding', 0)
                break
    if not isinstance(length, int) or not isinstance(padding, int):
        return None
    if 0 < length <= MAX_CLIP and padding >= 0 and length + padding < size:
        return size - length - padding, length
    return None


def extract_clip(source, target, tags, ffmpeg):
    if source.stat().st_size > MAX_CLIP * 2:
        return False
    binary = None
    if tags.get('MotionPhotoVideo'):
        binary = 'MotionPhotoVideo'
    elif tags.get('EmbeddedVideoType') == 'MotionPhoto_Data' and tags.get('EmbeddedVideoFile'):
        binary = 'EmbeddedVideoFile'
    if binary:
        with target.open('wb') as out:
            subprocess.run([str(EXIF), '-config', '', '-b', '-' + binary, str(source)], stdout=out,
                           stderr=subprocess.DEVNULL, timeout=20, check=True)
    else:
        region = clip_range(tags, source.stat().st_size)
        if not region:
            return False
        offset, remaining = region
        with source.open('rb') as src, target.open('wb') as dst:
            src.seek(offset)
            while remaining:
                block = src.read(min(remaining, 1024**2))
                if not block:
                    return False
                dst.write(block)
                remaining -= len(block)
    if not 0 < target.stat().st_size <= MAX_CLIP:
        return False
    subprocess.run([ffmpeg, '-nostdin', '-loglevel', 'error', '-protocol_whitelist', 'file',
                    '-f', 'mov', '-i', str(target), '-map', '0:v:0', '-frames:v', '1', '-f', 'null', '-'],
                   stderr=subprocess.DEVNULL, timeout=20, check=True)
    return True


def pairs(db):
    rows = db.execute('''SELECT min(CASE WHEN kind='photo' THEN id END) AS still,
                                min(CASE WHEN kind='video' THEN id END) AS movie
                         FROM motion JOIN media USING(id) WHERE cid IS NOT NULL AND embedded=0
                         GROUP BY cid,album,trash HAVING count(*)=2 AND count(DISTINCT kind)=2''')
    return {row['still']: row['movie'] for row in rows}
