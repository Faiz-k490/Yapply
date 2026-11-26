"""Pin the reviewed tailoring decision to the exact role, facts and two PDFs.

Hashing proves identity, not truth. The semantic claim review must be performed
by the host before sealing; legacy PDFs are never automatically called reviewed.
"""
import json
from pathlib import Path
from .common import file_hash, atomic_json, ExecutionError
from .identity import canonical_url


def pin(root, path):
    root = Path(root).resolve()
    path = Path(path)
    path = (root / path).resolve() if not path.is_absolute() else path.resolve()
    if root not in path.parents or not path.is_file():
        raise ExecutionError('workspace_file_required')
    return {'path': str(path), 'sha256': file_hash(path)}


def unchanged(record):
    if not Path(record['path']).is_file() or file_hash(record['path']) != record['sha256']:
        raise ExecutionError('review_or_document_changed')


def library_selection(root, item, catalog='output/role-library/catalog.json'):
    """Resolve one saved document/contact selection and verify its bytes."""
    library_ref = pin(root, catalog)
    library = json.loads(Path(library_ref['path']).read_text())
    family, variant = item.get('family'), item.get('contact_variant', 'default')
    selected = library.get('families', {}).get(family, {}).get('variants', {}).get(variant)
    if not selected:
        raise ExecutionError('saved_document_family_or_variant_missing_skip')
    documents = {k: pin(root, selected[k]) for k in ('resume', 'cover_letter')}
    for key, record in documents.items():
        hashes = library.get('output_hashes', {})
        if hashes.get(selected[key], hashes.get(record['path'])) != record['sha256']:
            raise ExecutionError('saved_document_changed_skip')
    return library_ref, selected, documents


def reuse(root, item, destination, catalog='output/role-library/catalog.json'):
    """Use an existing family/variant pair; no new writing or claim review."""
    library_ref, selected, documents = library_selection(root, item, catalog)
    family, variant = item.get('family'), item.get('contact_variant', 'default')
    packet = dict(schema_version=2, mode='saved_library',
                  **{k: item[k] for k in ('slug', 'company', 'requisition')},
                  url=canonical_url(item['url']), family=family, contact_variant=variant,
                  library=library_ref, documents=documents)
    target = Path(destination).resolve()
    if Path(root).resolve() not in target.parents:
        raise ExecutionError('workspace_file_required')
    atomic_json(target, packet)
    return {'packet': pin(root, target), 'documents': documents,
            'family': family, 'contact_variant': variant, 'email': selected.get('email')}


def seal(root, item, review, destination):
    required = ('identity_verified', 'claims_supported', 'resume_role_specific',
                'letter_role_specific', 'visual_review_passed', 'eligibility_verified')
    if not all(review.get(k) is True for k in required) or not review.get('rationale'):
        raise ExecutionError('tailoring_and_eligibility_review_required')
    sources = review.get('claim_sources', [])
    if not sources:
        raise ExecutionError('claim_source_map_required')
    packet = {'schema_version': 1, 'slug': item['slug'], 'company': item['company'],
              'requisition': item['requisition'], 'url': canonical_url(item['url']),
              'review': review, 'profile': pin(root, '.yapply/profile.json'),
              'master': pin(root, review['master_profile']),
              'posting': pin(root, item['posting']),
              'tailoring_plan': pin(root, review['tailoring_plan']),
              'claim_sources': [pin(root, p) for p in sources],
              'documents': {k: pin(root, item['documents'][k]) for k in ('resume', 'cover_letter')}}
    target = Path(destination).resolve()
    if Path(root).resolve() not in target.parents:
        raise ExecutionError('workspace_file_required')
    atomic_json(target, packet)
    return pin(root, target)


def verify(root, item, packet_path, documents):
    packet_ref = pin(root, packet_path)
    packet = json.loads(Path(packet_ref['path']).read_text())
    for key in ('slug', 'company', 'requisition'):
        if not item.get(key) or packet.get(key) != item[key]:
            raise ExecutionError('packet_identity_mismatch')
    if packet.get('url') != canonical_url(item['url']):
        raise ExecutionError('packet_destination_mismatch')
    if packet.get('schema_version') == 2 and packet.get('mode') == 'saved_library':
        # Check the saved selection and bytes, not the already-reviewed factual
        # claims or all profile files for every application.
        pin(root, packet['library']['path'])
        unchanged(packet['library'])
        library = json.loads(Path(packet['library']['path']).read_text())
        family, variant = packet['family'], packet['contact_variant']
        if item.get('family') != family or item.get('contact_variant', 'default') != variant:
            raise ExecutionError('saved_document_selection_mismatch')
        selected = library['families'][family]['variants'][variant]
        for key in ('resume', 'cover_letter'):
            record = pin(root, documents[key])
            if (record != packet['documents'][key] or record != pin(root, selected[key])
                    or library['output_hashes'].get(selected[key], library['output_hashes'].get(record['path'])) != record['sha256']):
                raise ExecutionError('packet_document_mismatch')
        return packet_ref, packet
    if item.get('posting') and packet.get('posting') != pin(root, item['posting']):
        raise ExecutionError('packet_posting_mismatch')
    for key in ('identity_verified', 'claims_supported', 'resume_role_specific',
                'letter_role_specific', 'visual_review_passed', 'eligibility_verified'):
        if packet.get('review', {}).get(key) is not True:
            raise ExecutionError('tailoring_review_required')
    if not packet.get('claim_sources') or not packet.get('review', {}).get('rationale'):
        raise ExecutionError('claim_source_map_required')
    for record in [packet[k] for k in ('profile', 'master', 'posting', 'tailoring_plan')] + packet['claim_sources']:
        # Paths in a packet remain confined to the private workspace.
        pin(root, record['path'])
        unchanged(record)
    if packet['profile']['path'] != str((Path(root) / '.yapply/profile.json').resolve()):
        raise ExecutionError('packet_profile_mismatch')
    for key in ('resume', 'cover_letter'):
        if pin(root, documents[key]) != packet['documents'][key]:
            raise ExecutionError('packet_document_mismatch')
    policy = json.loads((Path(root) / '.yapply/execution/operating-policy.json').read_text())
    if packet['master'] != pin(root, policy['master_profile']):
        raise ExecutionError('packet_master_mismatch')
    if packet['documents']['resume']['sha256'] == policy.get('master_resume_pdf', {}).get('sha256'):
        raise ExecutionError('generic_master_resume_rejected')
    return packet_ref, packet
