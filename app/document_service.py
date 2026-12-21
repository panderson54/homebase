"""Document storage plus generic entity-linking. A Document (an uploaded file or an
external link) can be attached to more than one entity — an appliance, the home
itself, and other kinds later — via DocumentLink; see app/models.py for why that's
a generic (entity_type, entity_id) association rather than a per-relationship FK.
"""
import io
import os
import uuid

from flask import current_app
from PIL import Image
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

from app import db
from app.models import Document, DocumentEntityType, DocumentLink, DocumentType

ALLOWED_IMAGE_EXTENSIONS = {'png', 'jpg', 'jpeg', 'webp'}
ALLOWED_DOC_EXTENSIONS = {'pdf'}
ALLOWED_EXTENSIONS = ALLOWED_IMAGE_EXTENSIONS | ALLOWED_DOC_EXTENSIONS
# Below the app's 16 MB MAX_CONTENT_LENGTH, which caps web uploads but not bytes
# arriving another way (an MCP tool call).
MAX_BYTES_UPLOAD = 10 * 1024 * 1024
MAX_CAPTION_LENGTH = 300


def _clean_caption(caption):
    caption = (caption or '').strip() or None
    if caption is not None and len(caption) > MAX_CAPTION_LENGTH:
        raise ValueError(f'Caption must be {MAX_CAPTION_LENGTH} characters or fewer.')
    return caption


def _extension(filename):
    return filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''


def _save_upload(file_storage, household_id):
    """Validate and persist an uploaded file to disk; re-encode images with Pillow.
    Returns (file_path, content_type) relative to UPLOAD_DIR, or (None, None) if
    the extension isn't allowed."""
    ext = _extension(file_storage.filename)
    if ext not in ALLOWED_EXTENSIONS:
        return None, None

    household_dir = os.path.join(current_app.config['UPLOAD_DIR'], str(household_id))
    os.makedirs(household_dir, exist_ok=True)
    stored_name = f'{uuid.uuid4().hex}_{secure_filename(file_storage.filename)}'
    dest_path = os.path.join(household_dir, stored_name)

    if ext in ALLOWED_IMAGE_EXTENSIONS:
        image = Image.open(file_storage.stream)
        image = image.convert('RGB') if image.mode not in ('RGB', 'L') else image
        image.save(dest_path)
        content_type = f'image/{"jpeg" if ext in ("jpg", "jpeg") else ext}'
    else:
        file_storage.save(dest_path)
        content_type = 'application/pdf'

    return os.path.join(str(household_id), stored_name), content_type


def save_and_link(household_id, entity_type, entity_id, doc_type, file_storage=None, external_url=None,
                  caption=None):
    """Create a Document (from an upload or a link) and link it to one entity.
    Returns the Document, or None if the upload was rejected (bad extension) or
    neither a file nor a link was given — callers flash an error in that case.
    Raises ValueError for an over-long caption."""
    caption = _clean_caption(caption)
    if doc_type not in DocumentType.__members__:
        doc_type = DocumentType.other.value

    if file_storage and file_storage.filename:
        file_path, content_type = _save_upload(file_storage, household_id)
        if file_path is None:
            return None
        document = Document(
            household_id=household_id,
            doc_type=DocumentType(doc_type),
            file_path=file_path,
            original_filename=file_storage.filename,
            content_type=content_type,
            caption=caption,
        )
    elif external_url:
        document = Document(
            household_id=household_id,
            doc_type=DocumentType(doc_type),
            external_url=external_url,
            caption=caption,
        )
    else:
        return None

    db.session.add(document)
    db.session.flush()  # assign document.id before linking
    db.session.add(DocumentLink(
        document_id=document.id, entity_type=DocumentEntityType(entity_type), entity_id=entity_id
    ))
    db.session.commit()
    return document


def save_bytes_and_link(household_id, entity_type, entity_id, doc_type, filename, data, caption=None):
    """save_and_link for raw bytes (e.g. an image sent over MCP), with the same extension
    allowlist and image re-encode. Raises ValueError for an empty, oversize, disallowed or
    undecodable file."""
    if not data:
        raise ValueError('The file is empty.')
    if len(data) > MAX_BYTES_UPLOAD:
        raise ValueError(f'The file is larger than {MAX_BYTES_UPLOAD // (1024 * 1024)} MB.')
    ext = _extension(filename or '')
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f'Only {", ".join(sorted(ALLOWED_EXTENSIONS))} files are allowed.')
    if ext in ALLOWED_IMAGE_EXTENSIONS:
        _verify_image(data)
    elif not data.startswith(b'%PDF-'):
        raise ValueError('The file is not a PDF.')
    return save_and_link(
        household_id, entity_type, entity_id, doc_type,
        file_storage=FileStorage(stream=io.BytesIO(data), filename=filename), caption=caption,
    )


def _verify_image(data):
    # Decode fully in memory first: a truncated or corrupt image would otherwise
    # only fail midway through _save_upload's re-encode, as an unexplained OSError.
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise ValueError('The file is not a readable image.') from None


def update_caption(document, caption):
    """Raises ValueError for an over-long caption."""
    document.caption = _clean_caption(caption)
    db.session.commit()
    return document


def _promote_to_primary(document, entity_type, entity_id):
    """Mark `document`'s link as the entity's primary photo, demoting whatever
    was primary before (it stays linked as an ordinary photo, just not the
    featured one)."""
    entity_type_enum = DocumentEntityType(entity_type)
    DocumentLink.query.filter(
        DocumentLink.entity_type == entity_type_enum,
        DocumentLink.entity_id == entity_id,
        DocumentLink.document_id != document.id,
        DocumentLink.is_primary.is_(True),
    ).update({'is_primary': False})
    DocumentLink.query.filter_by(
        document_id=document.id, entity_type=entity_type_enum, entity_id=entity_id
    ).update({'is_primary': True})
    db.session.commit()


def set_primary_photo(household_id, entity_type, entity_id, file_storage):
    """Upload a photo and mark it as the entity's one profile picture. Returns
    the new Document, or None if the upload was rejected (bad extension or
    missing file)."""
    document = save_and_link(household_id, entity_type, entity_id, DocumentType.photo.value, file_storage=file_storage)
    if document is None:
        return None
    _promote_to_primary(document, entity_type, entity_id)
    return document


def set_primary_photo_url(household_id, entity_type, entity_id, external_url):
    """Same as set_primary_photo, but for a photo hosted elsewhere (e.g. a
    vendor's favicon) rather than an upload. Returns None if `external_url`
    is falsy."""
    document = save_and_link(
        household_id, entity_type, entity_id, DocumentType.photo.value, external_url=external_url
    )
    if document is None:
        return None
    _promote_to_primary(document, entity_type, entity_id)
    return document


def get_primary_photo_for(entity_type, entity_id):
    """The entity's featured photo, or None if it doesn't have one set."""
    return (
        Document.query.join(DocumentLink, DocumentLink.document_id == Document.id)
        .filter(
            DocumentLink.entity_type == DocumentEntityType(entity_type),
            DocumentLink.entity_id == entity_id,
            DocumentLink.is_primary.is_(True),
        )
        .first()
    )


def get_primary_photos_for_many(entity_type, entity_ids):
    """Bulk form of get_primary_photo_for, for list pages — one query instead
    of one per row. Returns {entity_id: Document} for whichever ids have a
    primary photo set."""
    if not entity_ids:
        return {}
    rows = (
        db.session.query(DocumentLink.entity_id, Document)
        .join(Document, DocumentLink.document_id == Document.id)
        .filter(
            DocumentLink.entity_type == DocumentEntityType(entity_type),
            DocumentLink.entity_id.in_(entity_ids),
            DocumentLink.is_primary.is_(True),
        )
        .all()
    )
    return {entity_id: document for entity_id, document in rows}


def get_document_counts_for(entity_type, entity_ids):
    """Bulk document count per entity, for list pages that show a "has documents"
    indicator without a query per row. Returns {entity_id: count}; ids with no
    documents are simply absent rather than mapped to 0."""
    if not entity_ids:
        return {}
    rows = (
        db.session.query(DocumentLink.entity_id, db.func.count(DocumentLink.id))
        .filter(
            DocumentLink.entity_type == DocumentEntityType(entity_type),
            DocumentLink.entity_id.in_(entity_ids),
        )
        .group_by(DocumentLink.entity_id)
        .all()
    )
    return {entity_id: count for entity_id, count in rows}


def get_documents_for(entity_type, entity_id):
    """All documents linked to one entity, newest first."""
    return (
        Document.query.join(DocumentLink, DocumentLink.document_id == Document.id)
        .filter(
            DocumentLink.entity_type == DocumentEntityType(entity_type),
            DocumentLink.entity_id == entity_id,
        )
        .order_by(Document.uploaded_at.desc())
        .all()
    )


def unlink_and_maybe_delete(document_id, entity_type, entity_id):
    """Remove the link from one entity to a document; if that was the document's
    last remaining link, delete the Document row and its file on disk too, so
    unlinked uploads don't pile up."""
    link = DocumentLink.query.filter_by(
        document_id=document_id, entity_type=DocumentEntityType(entity_type), entity_id=entity_id
    ).first()
    if link is None:
        return

    db.session.delete(link)
    db.session.flush()

    remaining = DocumentLink.query.filter_by(document_id=document_id).count()
    if remaining == 0:
        document = db.session.get(Document, document_id)
        if document is not None:
            if document.file_path:
                abs_path = os.path.join(current_app.config['UPLOAD_DIR'], document.file_path)
                if os.path.exists(abs_path):
                    os.remove(abs_path)
            db.session.delete(document)

    db.session.commit()


def find_household_document(household_id, document_id):
    return Document.query.filter_by(id=document_id, household_id=household_id).first()


def image_preview(document, max_side=1568):
    """(bytes, format) of an uploaded image, shrunk to fit max_side, for showing to an AI
    agent (larger images only cost it context). Raises ValueError for a link or a non-image."""
    if not document.file_path:
        raise ValueError(f'Document {document.id} is a link, not an uploaded file: {document.external_url}')
    if not (document.content_type or '').startswith('image/'):
        raise ValueError(f'Document {document.id} is not an image ({document.content_type}).')
    with Image.open(os.path.join(current_app.config['UPLOAD_DIR'], document.file_path)) as image:
        image_format = image.format or 'PNG'
        image.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        image.save(buf, format=image_format)
    return buf.getvalue(), image_format.lower()


def first_images_for_many(entity_type, entity_ids):
    """{entity_id: Document} of each entity's earliest uploaded image, in one query, for
    list-page thumbnails. Ids with no uploaded image are absent."""
    if not entity_ids:
        return {}
    rows = (
        db.session.query(DocumentLink.entity_id, Document)
        .join(Document, DocumentLink.document_id == Document.id)
        .filter(
            DocumentLink.entity_type == DocumentEntityType(entity_type),
            DocumentLink.entity_id.in_(entity_ids),
            Document.file_path.isnot(None),
            Document.content_type.like('image/%'),
        )
        .order_by(Document.uploaded_at, Document.id)
        .all()
    )
    images = {}
    for entity_id, document in rows:
        images.setdefault(entity_id, document)
    return images
