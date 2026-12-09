"""
Small, valid files to upload, made on the spot by the type a file field accepts (its HTML accept attribute), so an upload is
tested without asking a person for a file. And one of a type the field does not accept, for the check that it is refused.
"""

from __future__ import annotations

import base64
import io
import zipfile
from pathlib import Path

WRONG_FILE = 'a file of a type it does not accept'  # the value a check gives a file field to upload the wrong kind of file

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==')
JPEG = base64.b64decode('/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/'
                        '2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAABAAEDASIAAhEBAxEB/8QAFQABAQAAAAAA'
                        'AAAAAAAAAAAAAAf/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFAEBAAAAAAAAAAAAAAAAAAAAAP/EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAMAwEAAhEDEQA/AL+AD//Z')
GIF = base64.b64decode('R0lGODlhAQABAIAAAP///wAAACH5BAEAAAAALAAAAAABAAEAAAICRAEAOw==')
PDF = (b'%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj 2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj '
       b'3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n')


def _zip() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        z.writestr('sample.txt', 'A sample file.\n')
    return out.getvalue()


# extension -> (MIME type, content)
SAMPLES: dict[str, tuple[str, bytes]] = {
    '.png': ('image/png', PNG), '.jpg': ('image/jpeg', JPEG), '.jpeg': ('image/jpeg', JPEG), '.gif': ('image/gif', GIF),
    '.pdf': ('application/pdf', PDF), '.csv': ('text/csv', b'name,amount\nSample,1\n'), '.txt': ('text/plain', b'A sample file.\n'),
    '.json': ('application/json', b'{"sample": true}\n'), '.xml': ('application/xml', b'<sample>true</sample>\n'), '.zip': ('application/zip', _zip()),
}
FORBIDDEN = ('.exe', 'application/x-msdownload', b'MZ' + b'\0' * 62)  # a program: what no photo, document or data field should take


def _accepts(accept: str, extension: str, mime: str) -> bool:
    """Whether HTML's accept list takes a file: by extension, by exact type, or by a family like image/*. An empty list takes all."""
    tokens = [t.strip().lower() for t in accept.split(',') if t.strip()]
    if not tokens:
        return True
    return any(t == extension or t == mime or (t.endswith('/*') and mime.startswith(t[:-1])) for t in tokens)


def sample_for(accept: str, folder: Path) -> Path:
    """A small valid file the field accepts, written in folder. With nothing in the list known here, a text file."""
    extension = next((e for e, (mime, _) in SAMPLES.items() if _accepts(accept, e, mime)), '.txt')
    return _write(folder, f'sample{extension}', SAMPLES[extension][1])


def forbidden_for(accept: str, folder: Path) -> Path | None:
    """A file the field must refuse, or None when it accepts any file, so nothing is wrong to send."""
    extension, mime, content = FORBIDDEN
    if not accept.strip() or _accepts(accept, extension, mime):
        return None
    return _write(folder, f'not-allowed{extension}', content)


def _write(folder: Path, name: str, content: bytes) -> Path:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(content)
    return path
