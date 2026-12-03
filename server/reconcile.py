"""Review or apply administrator-approved legacy mappings to one Firebase project."""
import argparse
import json
import secrets
from pathlib import Path

from google.cloud.firestore_v1.base_query import FieldFilter
from firebase_admin import auth, firestore


def company_change(db, transaction, item, apply):
    ref = db.collection('companies').document(item['id'])
    current = ref.get(transaction=transaction)
    owner = item['owner_uid']
    if current.exists:
        if current.to_dict().get('owner_id') != owner:
            raise ValueError('Company already exists with a different owner')
        return 'already reconciled'
    auth.get_user(owner)
    teams = db.collection('teams').where(filter=FieldFilter('company_id', '==', ref.id)).stream(transaction=transaction)
    members = {owner}
    for team in teams:
        members.update(team.to_dict().get('members', []))
    if apply:
        transaction.create(ref, {'name': item['name'], 'owner_id': owner, 'members': sorted(members),
                                'member_roles': {owner: 'OWNER'}, 'invite_code': secrets.token_urlsafe(16),
                                'created_at': firestore.SERVER_TIMESTAMP})
    return f'create company with {len(members)} confirmed or explicitly approved members'


def duplicate_change(db, transaction, item, apply):
    if item['keep'] == item['duplicate']:
        raise ValueError('Keeper and duplicate must be different documents')
    blockers = db.collection('blockers')
    duplicate = blockers.document(item['duplicate'])
    archive = db.collection('archived_blockers').document(duplicate.id)
    keeper = blockers.document(item['keep']).get(transaction=transaction)
    extra = duplicate.get(transaction=transaction)
    archived = archive.get(transaction=transaction)
    if archived.exists:
        if not extra.exists and archived.to_dict().get('duplicate_of') == keeper.id:
            return 'already archived'
        raise ValueError('Conflicting archive entry')
    if not extra.exists or not keeper.exists:
        raise ValueError('Both blocker records must exist')
    a, b = keeper.to_dict(), extra.to_dict()
    if not all(a.get(k) and a.get(k) == b.get(k) for k in ('team_id', 'user_id', 'context')):
        raise ValueError('Team, author and original text must match')
    if apply:
        transaction.create(archive, {**b, 'duplicate_of': keeper.id, 'archived_at': firestore.SERVER_TIMESTAMP})
        transaction.delete(duplicate)
    return 'archive duplicate and retain keeper'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    from app import db
    if db is None or db.project != args.project:
        parser.error('Configured project must equal --project')
    manifest = json.loads(args.manifest.read_text())
    if set(manifest) - {'companies', 'duplicates'}:
        parser.error('Unknown manifest section')
    for key, operation in [('companies', company_change), ('duplicates', duplicate_change)]:
        for item in manifest.get(key, []):
            def run(tx):
                return operation(db, tx, item, args.apply)
            result = firestore.transactional(run)(db.transaction())
            print('Applied' if args.apply else 'Preview', key, item.get('id') or item.get('duplicate'), result)


if __name__ == '__main__':
    main()
