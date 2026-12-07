"""Regression coverage for the authenticated FELTUS dashboard projection."""
import json

from test_workspace import (
    Base, CLIENT_EMAIL, CLIENT_PW, OWNER_EMAIL, OWNER_PW, call, login, server,
)


class Dashboards(Base):
    def test_dashboard_entry_requires_authentication_and_uses_session_role(self):
        self.assertEqual(call('GET', '/dashboard').header('Location'), '/')
        self.assertEqual(call('GET', '/api/dashboard').status, 401)
        self.assertEqual(call('GET', '/dashboard.html').status, 401)
        for role, email, password in (
            ('owner', OWNER_EMAIL, OWNER_PW), ('client', CLIENT_EMAIL, CLIENT_PW),
        ):
            with self.subTest(role=role):
                response, cookie = login(email, password)
                self.assertEqual(response.status, 200)
                self.assertTrue(cookie)
                landing = call('GET', '/', cookie=cookie)
                self.assertEqual(landing.status, 302)
                self.assertEqual(landing.header('Location'), '/dashboard')
                dashboard = call('GET', '/dashboard', cookie=cookie)
                self.assertEqual(dashboard.status, 200)
                self.assertIn(b'/workspace#messages-section', dashboard.body)
                self.assertIn(b'/api/messages?limit=5', dashboard.body)
                # A user-supplied role has no influence on the authenticated view.
                api = call('GET', '/api/dashboard?role=owner', cookie=cookie)
                self.assertEqual(api.json()['role'], role)
                self.assertEqual(api.header('Cache-Control'), 'no-store')

    def test_dashboard_progress_matches_shared_plan_and_filters_client_tasks(self):
        starting_state = call('GET', '/api/state', cookie=self.owner).json()['state']
        marker = {'checks': {'0-owner-0': True, '0-client-0': True, '4-owner-0': True},
                  'notes': {}, 'start': '2026-12-07', 'blockers': ''}
        try:
            with server.db() as connection:
                connection.execute('UPDATE state SET data=? WHERE id=1', (json.dumps(marker),))
            owner = call('GET', '/api/dashboard', cookie=self.owner).json()
            client = call('GET', '/api/dashboard', cookie=self.client).json()
            self.assertEqual(owner['totals'], client['totals'])
            self.assertEqual(owner['weeks'], client['weeks'])
            self.assertEqual(client['start'], marker['start'])
            self.assertEqual(len(owner['weeks']), 4)
            self.assertEqual(owner['totals']['all']['done'], 2)
            self.assertEqual(owner['totals']['owner']['done'], 1)
            self.assertEqual(client['totals']['client']['done'], 1)
            self.assertEqual(owner['weeks'][0]['done'], 2)
            self.assertEqual(owner['totals']['all']['total'],
                             sum(len(week[3]) + len(week[4]) for week in server.W[:4]))
            self.assertTrue(owner['myOpenTasks'])
            self.assertTrue(owner['clientOpenTasks'])
            self.assertTrue(client['myOpenTasks'])
            self.assertTrue(all(task['owner'] == 'owner' for task in owner['myOpenTasks']))
            self.assertTrue(all(task['owner'] == 'client' for task in client['myOpenTasks']))
            self.assertEqual(client['clientOpenTasks'], [])
            self.assertIsNone(client['clientOpenTaskCount'])
            for task in owner['myOpenTasks']:
                self.assertNotIn(task['title'], json.dumps(client))
        finally:
            with server.db() as connection:
                connection.execute('UPDATE state SET data=? WHERE id=1', (json.dumps(starting_state),))
