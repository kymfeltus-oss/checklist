"""Role-scoped FELTUS dashboard projection; uses existing source-of-truth tables."""
import json


def summary(connection, role, weeks, email_alerts_available):
    """Read only. Never invent statuses or copy any clinical/patient data."""
    if role not in ('owner', 'client'):
        raise ValueError('Invalid dashboard role')
    row = connection.execute('SELECT data FROM state WHERE id=1').fetchone()
    state = json.loads(row[0]) if row else {'checks': {}, 'start': ''}
    checks = state.get('checks') or {}
    rows = []
    week_summaries = []
    totals = {'all': {'done': 0, 'total': 0},
              'owner': {'done': 0, 'total': 0},
              'client': {'done': 0, 'total': 0}}
    for idx, week in enumerate(weeks[:4]):
        week_done, week_total = 0, 0
        for actor, tasks in (('owner', week[3]), ('client', week[4])):
            for n, title in enumerate(tasks):
                complete = checks.get(f'{idx}-{actor}-{n}') is True
                totals[actor]['total'] += 1
                totals['all']['total'] += 1
                week_total += 1
                if complete:
                    totals[actor]['done'] += 1
                    totals['all']['done'] += 1
                    week_done += 1
                # Client data is role-scoped; owner may see both parties' dependencies.
                if role == 'owner' or actor == 'client':
                    rows.append({'id': f'{idx}-{actor}-{n}', 'week': idx + 1,
                                 'owner': actor, 'title': title, 'done': complete})
        week_summaries.append({'week': idx + 1, 'label': week[0],
                               'fromDay': week[1], 'toDay': week[2],
                               'done': week_done, 'total': week_total})
    primary = [x for x in rows if x['owner'] == role and not x['done']]
    client_dependencies = [x for x in rows if x['owner'] == 'client' and not x['done']]
    return {
        'role': role, 'start': state.get('start') or '',
        'totals': totals,
        'weeks': week_summaries,
        'myOpenTasks': primary[:6],
        'myOpenTaskCount': len(primary),
        'clientOpenTasks': client_dependencies[:5] if role == 'owner' else [],
        'clientOpenTaskCount': len(client_dependencies) if role == 'owner' else None,
        'emailAlertsAvailable': bool(email_alerts_available),
    }
