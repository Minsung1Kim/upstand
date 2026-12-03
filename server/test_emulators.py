"""Integration checks against a disposable local Firebase demo project."""
import os
import unittest
import uuid

import requests


@unittest.skipUnless(os.getenv('GCLOUD_PROJECT') == 'demo-upstand' and
                     all(os.getenv(key, '').startswith('127.0.0.1:') for key in
                         ('FIRESTORE_EMULATOR_HOST', 'FIREBASE_AUTH_EMULATOR_HOST')),
                     'requires the local Upstand Firebase emulators')
class EmulatorWorkflows(unittest.TestCase):
    def test_team_lifecycle(self):
        import app as server
        client = server.app.test_client()
        def user():
            host = os.environ['FIREBASE_AUTH_EMULATOR_HOST']
            response = requests.post(f'http://{host}/identitytoolkit.googleapis.com/v1/accounts:signUp?key=demo',
                                     json={'email': f'{uuid.uuid4().hex}@example.test', 'password': 'local-demo-only',
                                           'returnSecureToken': True}, timeout=10)
            response.raise_for_status()
            return {'Authorization': 'Bearer ' + response.json()['idToken']}
        owner, member, outsider = user(), user(), user()
        def call(method, path, headers, data=None, status=200):
            res = client.open('/api/' + path, method=method, headers=headers, json=data)
            self.assertEqual(res.status_code, status, (path, res.get_data(as_text=True)))
            return res.get_json()
        company = call('POST', 'companies', owner, {'name': 'Example'})['company']
        for h in (owner, member, outsider):
            h['X-Company-ID'] = company['id']
        call('POST', 'companies/join', member, {'code': company['code']})
        team = call('POST', 'teams', owner, {'name': 'Engineering'})['team']['id']
        call('POST', f'teams/{team}/join', member)
        call('GET', f'dashboard?team_id={team}', outsider, status=403)
        fields = {'team_id': team, 'name': 'Iteration', 'goals': ['Ship'], 'startDate': '2026-01-01', 'endDate': '2026-01-15'}
        call('POST', 'sprints', member, fields, 403)
        sprint = call('POST', 'sprints', owner, fields, 201)['sprint']['id']
        path = 'sprints/' + sprint
        call('PUT', path, owner, {**fields, 'name': 'First'})
        call('POST', path + '/assign', owner)
        other = call('POST', 'sprints', owner, fields, 201)['sprint']['id']
        call('POST', 'sprints/' + other + '/assign', owner, status=409)
        task = call('POST', 'tasks', member, {'sprint_id': sprint, 'title': 'Review', 'estimate': 3})['task']['id']
        call('PUT', 'tasks/' + task, member, {'status': 'done'})
        server.db.collection('sprint_tasks').document().set({'sprint_id': sprint, 'team_id': team, 'points': 2, 'status': 'todo'})
        self.assertEqual(call('GET', 'sprint/progress?team_id=' + team, member)['progress']['total_points'], 5)
        self.assertEqual(call('GET', 'sprint/burndown?team_id=' + team, member)['burndown']['total_points'], 5)
        update = call('POST', 'standups', member, {'team_id': team, 'yesterday': 'Design', 'today': 'Review', 'blockers': ['Waiting for approval']})
        blocker = 'blockers/' + update['blocker_ids'][0]
        call('POST', blocker + '/escalate', member)
        call('POST', blocker + '/priority', member, {'priority': 'medium'})
        call('POST', blocker + '/resolve', member)
        stats = call('GET', 'blockers/stats?team_id=' + team, member)['stats']
        self.assertEqual((stats['resolved'], stats['blocker_rate']), (1, 100))
        self.assertEqual(call('GET', 'analytics/dashboard?team_id=' + team, member)['analytics']['performance_metrics']['tasks_completed'], 1)
        dashboard = call('GET', 'dashboard?team_id=' + team, member)['dashboard']
        self.assertEqual(dashboard['standup_count'], 1)
        self.assertEqual(dashboard['blocker_analysis']['active_blockers'], [])
        self.assertEqual(call('POST', blocker + '/analyze', member, status=503)['error'], 'AI analysis not available')
        call('POST', path + '/complete', member, status=403)
        call('POST', path + '/complete', owner)
        call('DELETE', 'tasks/' + task, owner, status=409)
        call('DELETE', path, owner)
        self.assertTrue(server.db.collection('archived_sprints').document(sprint).get().exists)
        sock = server.socketio.test_client(server.app, auth={'token': member['Authorization'][7:]})
        sock.emit('join_team', {'team_id': team, 'company_id': company['id']})
        self.assertTrue(sock.is_connected())
        call('POST', 'teams/' + team + '/leave', member)
        self.assertFalse(sock.is_connected())
        call('DELETE', 'teams/' + team, owner)
        self.assertTrue(server.db.collection('archived_teams').document(team).get().exists)

    def test_reviewed_migration_is_reversible_and_retryable(self):
        import app as server
        from reconcile import duplicate_change
        collection = server.db.collection('blockers')
        keep, extra = collection.document(), collection.document()
        item = {'keep': keep.id, 'duplicate': extra.id}
        for ref in (keep, extra):
            ref.set({'team_id': 'migration-fixture', 'user_id': 'author', 'context': 'Same reviewed blocker'})
        def reconcile(apply):
            return server.firestore.transactional(lambda tx: duplicate_change(server.db, tx, item, apply))(server.db.transaction())
        reconcile(False)
        self.assertTrue(extra.get().exists)
        reconcile(True)
        self.assertEqual(reconcile(True), 'already archived')
        self.assertTrue(keep.get().exists)
        archived = server.db.collection('archived_blockers').document(extra.id).get().to_dict()
        self.assertEqual(archived['duplicate_of'], keep.id)
        self.assertEqual(archived['context'], 'Same reviewed blocker')

    def test_legacy_company_preview_apply_and_repeat(self):
        import app as server
        from reconcile import company_change
        owner = server.auth.create_user(email=f'{uuid.uuid4().hex}@example.test')
        company = server.db.collection('companies').document()
        server.db.collection('teams').document().set({'company_id': company.id, 'members': [owner.uid, 'legacy-member']})
        item = {'id': company.id, 'name': 'Historical', 'owner_uid': owner.uid}
        def run(apply):
            return server.firestore.transactional(lambda tx: company_change(server.db, tx, item, apply))(server.db.transaction())
        run(False)
        self.assertFalse(company.get().exists)
        run(True)
        created = company.get().to_dict()
        self.assertEqual(set(created['members']), {owner.uid, 'legacy-member'})
        self.assertEqual(run(True), 'already reconciled')
        self.assertEqual(company.get().to_dict()['invite_code'], created['invite_code'])
