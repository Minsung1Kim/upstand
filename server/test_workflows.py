import os
import unittest
from unittest.mock import MagicMock, patch

# Run these checks against an isolated server with mocked external services.
with patch.dict(os.environ, {'FIREBASE_SERVICE_ACCOUNT_KEY': '', 'OPENAI_API_KEY': ''}):
    import app as server


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.client = server.app.test_client()
        self.db = MagicMock()
        db_patch = patch.object(server, 'db', self.db)
        db_patch.start()
        self.addCleanup(db_patch.stop)
        auth_patch = patch.object(server.auth, 'verify_id_token', return_value={'uid': 'member'})
        auth_patch.start()
        self.addCleanup(auth_patch.stop)
        self.headers = {'Authorization': 'Bearer test', 'X-Company-ID': 'company'}
        self.team = {'company_id': 'company', 'members': ['member']}
        self.db.collection.return_value.document.return_value.get.return_value.to_dict.return_value = self.team

    def test_standup_and_two_blockers_share_one_commit(self):
        data = {'team_id': 'team', 'today': 'Writing tests', 'blockers': ['A', ' ', 'B']}
        ref = self.db.collection.return_value.document.return_value
        ref.id = 'generated-id'
        res = self.client.post('/api/submit-standup', json=data, headers=self.headers)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json['blocker_created_count'], 2)
        batch = self.db.batch.return_value
        self.assertEqual([call.args[1].get('context') for call in batch.set.call_args_list], [None, 'A', 'B'])
        batch.commit.assert_called_once()

    def test_anonymous_feedback_keeps_text_and_omits_author(self):
        self.db.collection.return_value.add.return_value = (None, MagicMock(id='feedback-id'))
        res = self.client.post('/api/retrospective-feedback', headers=self.headers,
                               json={'team_id': 'team', 'category': 'went_well', 'feedback': 'Pairing helped'})
        self.assertEqual(res.status_code, 200)
        data = self.db.collection.return_value.add.call_args.args[0]
        self.assertEqual(data['feedback'], 'Pairing helped')
        self.assertIsNone(data['created_by'])

    def test_foreign_team_rejected_before_mutation(self):
        self.team['members'] = []
        res = self.client.post('/api/standups', headers=self.headers, json={'team_id': 'team'})
        self.assertEqual(res.status_code, 403)
        self.db.batch.assert_not_called()

    def test_existing_team_contributes_legacy_company(self):
        companies = MagicMock()
        teams = MagicMock()
        self.db.collection.side_effect = {'companies': companies, 'teams': teams}.__getitem__
        legacy = MagicMock()
        legacy.to_dict.return_value = {'company_id': 'OLD'}
        teams.where.return_value.stream.return_value = [legacy]
        result = self.client.get('/api/companies', headers=self.headers)
        self.assertEqual(result.json['companies'], [{'id': 'OLD', 'name': 'OLD', 'role': 'MEMBER'}])
        self.assertEqual(teams.where.call_args.kwargs['filter'].value, 'member')

    def test_invite_is_case_sensitive_and_join_is_idempotent(self):
        company = MagicMock(id='company')
        company.to_dict.return_value = {'name': 'Design', 'members': ['owner']}
        invites = self.db.collection.return_value.where
        invites.return_value.limit.return_value.get.return_value = [company]
        res = self.client.post('/api/companies/join', json={'code': ' AbC '}, headers=self.headers)
        self.assertEqual(res.json['company']['role'], 'MEMBER')
        self.assertEqual(invites.call_args.kwargs['filter'].value, 'AbC')
        company.reference.update.assert_called_once_with({'members': server.firestore.ArrayUnion(['member'])})

    def test_task_access_uses_stored_sprint(self):
        with patch.object(server, 'read_record', side_effect=[
            {'sprint_id': 'foreign'}, {'team_id': 'foreign-team'}, {'members': ['other'], 'company_id': 'company'}
        ]) as read:
            res = self.client.put('/api/tasks/task', headers=self.headers, json={'team_id': 'own-team'})
        self.assertEqual(res.status_code, 403)
        self.assertEqual(read.call_args.args, ('teams', 'foreign-team'))

    def test_team_room_requires_identity_and_team_membership(self):
        with patch.object(server.auth, 'verify_id_token', side_effect=ValueError):
            self.assertFalse(server.socketio.test_client(server.app).is_connected())
        socket = server.socketio.test_client(server.app, auth={'token': 'test'})
        self.addCleanup(socket.disconnect)
        socket.get_received()
        self.team['members'] = []
        socket.emit('join_team', {'team_id': 'team', 'company_id': 'company'})
        self.assertFalse(socket.get_received())
        self.team['members'] = ['member']
        socket.emit('join_team', {'team_id': 'team', 'company_id': 'company'})
        self.assertEqual(socket.get_received()[0]['name'], 'team_joined')


if __name__ == '__main__':
    unittest.main()
