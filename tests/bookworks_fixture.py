"""Synthetic approved releases in the layout BookWorks' wordpress_approve_book.py writes."""
import hashlib
import json
from pathlib import Path


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n')
    return digest(path.read_bytes())


def html(text):
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>Example</title></head>'
            f'<body><h1>Example guide</h1><p>{text}</p></body></html>\n').encode()


def release(root, publication, text, commit, profile='public-introduction', slug=None, style='wordpress-original-html'):
    slug = slug or publication
    target = Path(root) / publication / style / profile / commit
    (target / 'original-html').mkdir(parents=True)
    (target / 'media/assets').mkdir(parents=True)
    key = f'{publication}:{profile}'
    cover = b'synthetic cover ' + publication.encode()
    (target / 'media/assets/cover.png').write_bytes(cover)
    manifest = write(target / 'media/manifest.json', {'schema_version': 1, 'publication_key': key, 'assets': [
        {'role': 'cover', 'filename': 'cover.png', 'sha256': digest(cover), 'mime': 'image/png', 'alt': 'Cover', 'caption': 'Cover'}]})
    payload = write(target / 'wordpress.json', {'schema_version': 1, 'publication_id': publication, 'profile': profile,
                                                'slug': slug, 'title': "Example 'guide'", 'source_commit': commit})
    document = target / 'original-html' / f'{slug}.html'
    document.write_bytes(html(text))
    write(target / 'original-html-approval.json', {
        'schema_version': 1, 'approval': 'approved-original-html-for-wordpress-draft', 'publication_key': key,
        'source_commit': commit, 'original_html_filename': document.name, 'original_html_sha256': digest(document.read_bytes())})
    write(target / 'approval.json', {
        'schema_version': 1, 'approval': 'approved-for-wordpress-draft', 'approved_at': '2027-01-01T00:00:00+00:00',
        'publication_key': key, 'source_commit': commit, 'wordpress_slug': slug, 'payload_sha256': payload,
        'media_manifest_sha256': manifest})
    return target
