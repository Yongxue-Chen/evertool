from flask import Blueprint, render_template, request, flash, url_for, current_app
from pathlib import Path
from subprocess import DEVNULL, TimeoutExpired, run
from tempfile import TemporaryDirectory

from pdf2image import pdfinfo_from_path
from pdf2image.exceptions import PDFPopplerTimeoutError
from PIL import Image
from werkzeug.utils import secure_filename
import zipfile
import os
import uuid
import shutil
import time

from tools.imaging import white_to_transparent

pdf_bp = Blueprint('pdf', __name__)

TEMP_FOLDER = 'static/temp'
MAX_PDF_PAGES = 20
MAX_PAGE_EDGE = 3000
CONVERSION_TIMEOUT = 90

def cleanup_old_files():
    """Simple cleanup of files older than 1 hour"""
    try:
        now = time.time()
        root = os.path.join(current_app.root_path, TEMP_FOLDER)
        if not os.path.exists(root):
            return
            
        for filename in os.listdir(root):
            file_path = os.path.join(root, filename)
            if os.path.getmtime(file_path) < now - 3600:
                if os.path.isdir(file_path):
                    shutil.rmtree(file_path)
                else:
                    os.remove(file_path)
    except Exception:
        pass

@pdf_bp.route('/')
def index():
    return render_template('tools/pdf.html', max_pdf_pages=MAX_PDF_PAGES)


@pdf_bp.route('/convert', methods=['POST'])
def convert():
    file = request.files.get('pdf')
    if file is None or not file.filename:
        flash('No PDF selected', 'error')
        return index()

    if not file.filename.lower().endswith('.pdf'):
        flash('File must be a PDF', 'error')
        return index()

    save_dir = None
    completed = False
    try:
        cleanup_old_files()
        batch_id = str(uuid.uuid4())
        saved_files = []
        deadline = time.monotonic() + CONVERSION_TIMEOUT

        with TemporaryDirectory() as input_dir:
            source = Path(input_dir) / 'input.pdf'
            rendered = Path(input_dir) / 'rendered'
            file.save(source)
            page_count = pdfinfo_from_path(source, timeout=10)['Pages']
            if not 1 <= page_count <= MAX_PDF_PAGES:
                flash(f'PDF must contain 1 to {MAX_PDF_PAGES} pages.', 'error')
                return index()

            save_dir = Path(current_app.root_path) / TEMP_FOLDER / batch_id
            save_dir.mkdir(parents=True)
            for number in range(1, page_count + 1):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                run(
                    ['pdftoppm', '-f', str(number), '-l', str(number), '-singlefile',
                     '-scale-to', str(MAX_PAGE_EDGE), source, rendered],
                    stdout=DEVNULL, stderr=DEVNULL, check=True,
                    timeout=min(remaining, 15),
                )
                filename = f'page_{number}.png'
                with Image.open(rendered.with_suffix('.ppm')) as page:
                    with white_to_transparent(page) as image:
                        image.save(save_dir / filename, 'PNG')
                saved_files.append({
                    'url': url_for('static', filename=f'temp/{batch_id}/{filename}'),
                    'name': filename,
                })

        download_url = saved_files[0]['url']
        download_name = saved_files[0]['name']
        if page_count > 1:
            with zipfile.ZipFile(save_dir / 'converted.zip', 'w', zipfile.ZIP_DEFLATED) as archive:
                for page in saved_files:
                    archive.write(save_dir / page['name'], page['name'])
            download_url = url_for('static', filename=f'temp/{batch_id}/converted.zip')
            stem = secure_filename(file.filename.rsplit('.', 1)[0])[:120] or 'document'
            download_name = f'{stem}_converted.zip'

        response = render_template('tools/pdf.html', images=saved_files,
                                   download_url=download_url, download_name=download_name,
                                   max_pdf_pages=MAX_PDF_PAGES)
        completed = True
        return response
    except (PDFPopplerTimeoutError, TimeoutExpired, TimeoutError):
        flash('PDF conversion timed out. Try a smaller document.', 'error')
        return index()
    except Exception:
        flash('This PDF could not be converted. Check that the file is valid.', 'error')
        return index()
    finally:
        if save_dir is not None and not completed:
            shutil.rmtree(save_dir, ignore_errors=True)
