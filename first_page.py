"""Local, bounded extraction of PDF page 1. No OCR-text or whole-file fallback."""
import io
import logging
import re
import unicodedata
from pathlib import Path
import subprocess
import sys

MAX_PDF = 32_000_000
MAX_TEXT = 50_000


class FirstPageError(Exception):
    pass


def extract_first_page(pdf):
    if not isinstance(pdf, bytes) or not pdf.startswith(b'%PDF-') or len(pdf) > MAX_PDF:
        raise FirstPageError('first_page_unavailable')
    try:
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), '--worker'],
                                input=pdf, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=15, check=False)
        if result.returncode or len(result.stdout) > MAX_TEXT * 4:
            raise FirstPageError('first_page_unavailable')
        text = result.stdout.decode('utf-8').strip()
        if not text or len(text) > MAX_TEXT:
            raise FirstPageError('first_page_unavailable')
        return text
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise FirstPageError('first_page_unavailable') from None


def redaction_only(text, baseline):
    """Allow removal and [PRIVATE] replacements, never adding later-page text."""
    if not isinstance(text,str) or not isinstance(baseline,str):return False
    def tokens(value):
        value=unicodedata.normalize('NFKC',value).replace('[PRIVATE]','')
        return re.findall(r'\w+|[^\w\s]',value.casefold())
    source=iter(tokens(baseline))
    return all(any(candidate==word for candidate in source) for word in tokens(text))


def worker():
    # Bounds apply only to this short-lived parser, never the web server.
    import resource
    resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
    if sys.platform == 'linux':
        resource.setrlimit(resource.RLIMIT_AS, (192 * 1024**2, 192 * 1024**2))
    logging.disable(logging.CRITICAL)
    from pypdf import PdfReader
    data = sys.stdin.buffer.read(MAX_PDF + 1)
    if len(data) > MAX_PDF or not data.startswith(b'%PDF-'):
        raise FirstPageError('first_page_unavailable')
    reader = PdfReader(io.BytesIO(data), strict=True)
    if reader.is_encrypted:
        raise FirstPageError('first_page_unavailable')
    # Never iterate pages or extract the document-wide OCR / metadata.
    page = reader.pages[0]
    contents = page.get_contents()
    if contents is None or len(contents.get_data()) > 2_000_000:
        raise FirstPageError('first_page_unavailable')
    text = page.extract_text() or ''
    if not text.strip() or len(text) > MAX_TEXT:
        raise FirstPageError('first_page_unavailable')
    sys.stdout.buffer.write(text.encode('utf-8'))


if __name__ == '__main__':
    try:
        if sys.argv[1:] != ['--worker']:
            raise FirstPageError('first_page_unavailable')
        worker()
    except Exception:
        raise SystemExit(1)
