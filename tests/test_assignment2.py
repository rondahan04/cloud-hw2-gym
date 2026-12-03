# End-to-end tests for assignment 2, in the style of assignment 1's tests:
# real HTTP requests to the running application.
#
# 1. start from an EMPTY database:   docker compose down -v
#                                    docker compose up --build -d
# 2. run the tests:                  pytest -v tests/test_assignment2.py
#
# The tests run in the order they are written and build on each other (users,
# trainers, exercises and appointments made by earlier tests are used later),
# like a TA going through the slides. Customers and trainers go through NGINX
# (port 80), the manager uses the register (5001) and schedule (5003) ports.

import os
import uuid

import requests

NGINX = os.environ.get('NGINX_URL', 'http://localhost')              # port 80
REGISTER = os.environ.get('REGISTER_URL', 'http://localhost:5001')   # register service, manager only
SCHEDULE = os.environ.get('SCHEDULE_URL', 'http://localhost:5003')   # schedule1, manager only
ADMIN = {'X-Api-Key': 'ytngh52@gb&&ubt8'}

S = {}  # shared between tests: users and trainers -> (user-id, headers)


def new_user(role):
    """Register a user with a fresh name through NGINX. Returns (user-id, headers)."""
    response = requests.post(NGINX + '/register', json={'name': role + '-' + uuid.uuid4().hex[:8], 'role': role})
    assert response.status_code == 201
    user = response.json()
    return user['user-id'], {'X-Api-Key': user['API-key']}


def add_trainer(user_id, headers, not_avail):
    return requests.post(NGINX + '/trainers', json={'name': 't', 'user-id': user_id, 'not-avail': not_avail},
                         headers=headers)


def trainer_dates(name):
    user_id, headers = S[name]
    response = requests.get(NGINX + f'/trainers/{user_id}/appts', headers=headers)
    assert response.status_code == 200
    return sorted(response.json())


def book(name, code, body):
    user_id, headers = S[name]
    return requests.post(NGINX + f'/schedule/{user_id}/{code}', json=body, headers=headers)


def appt_url(name, appt_id):
    return NGINX + f'/schedule/{S[name][0]}/appts/{appt_id}'


# ------------------------------------------------------------------ setup

def test_database_is_empty():
    users = requests.get(REGISTER + '/register', headers=ADMIN).json()
    assert [u['name'] for u in users] == ['admin'], "run 'docker compose down -v' and start again"
    assert users[0] == {'name': 'admin', 'user-id': 0, 'role': 'mngr', 'API-key': 'ytngh52@gb&&ubt8'}


# ------------------------------------------------------------- 1. /register

def test_register():
    response = requests.post(NGINX + '/register', json={'name': 'dana', 'role': 'cust'})
    assert response.status_code == 201
    user = response.json()
    assert set(user) == {'name', 'role', 'user-id', 'API-key'}
    assert user['role'] == 'cust' and user['user-id'] == 1 and len(user['API-key']) == 16
    S['dana'] = (user['user-id'], {'X-Api-Key': user['API-key']})


def test_register_errors():
    assert requests.post(NGINX + '/register', json={'name': 'dana', 'role': 'trainer'}).status_code == 422
    assert requests.post(NGINX + '/register', json={'name': 'boss', 'role': 'mngr'}).status_code == 422
    assert requests.post(NGINX + '/register', json={'name': '', 'role': 'cust'}).status_code == 400
    assert requests.post(NGINX + '/register', json={'name': 'x'}).status_code == 400


def test_get_register_manager_only():
    users = requests.get(REGISTER + '/register', headers=ADMIN).json()
    assert [u['name'] for u in users] == ['admin', 'dana'] and users[1]['role'] == 'cust'
    assert requests.get(REGISTER + '/register', headers=S['dana'][1]).status_code == 401
    assert requests.get(NGINX + '/register', headers=ADMIN).status_code == 403  # not forwarded


# ------------------------------------------------------------- 2. /validate

def test_validate():
    dana_id, dana = S['dana']
    response = requests.post(REGISTER + f'/validate/{dana_id}', json={'API-key': dana['X-Api-Key']})
    assert response.status_code == 200 and response.json() == {'role': 'cust'}
    assert requests.post(REGISTER + '/validate/0', json={'API-key': ADMIN['X-Api-Key']}).json() == {'role': 'mngr'}
    assert requests.post(REGISTER + '/validate/0', json={'API-key': dana['X-Api-Key']}).status_code == 401
    assert requests.post(REGISTER + '/validate/99', json={'API-key': dana['X-Api-Key']}).status_code == 401
    assert requests.post(NGINX + '/validate/0', json={'API-key': ADMIN['X-Api-Key']}).status_code == 403


# ------------------------------------------------------------ 3. /exercises

def test_add_exercises():
    expected = {'Pushups': 'pus1', 'Push-press': 'pus2', 'Incline Hammer Curls': 'inc1'}
    for name, code in expected.items():
        response = requests.post(SCHEDULE + '/exercises', json={'name': name}, headers=ADMIN)
        assert response.status_code == 201, response.text
        exercise = response.json()
        assert set(exercise) == {'name', 'type', 'muscle-group', 'difficulty', 'exercise-code'}
        assert exercise['exercise-code'] == code


def test_add_exercise_errors():
    assert requests.post(SCHEDULE + '/exercises', json={'name': 'PUSHUPS'}, headers=ADMIN).status_code == 422
    assert requests.post(SCHEDULE + '/exercises', json={'name': 'flying carpet'}, headers=ADMIN).status_code == 422
    assert requests.post(SCHEDULE + '/exercises', json={'name': ''}, headers=ADMIN).status_code == 400
    assert requests.post(SCHEDULE + '/exercises', json={'name': 'Pushups'}, headers=S['dana'][1]).status_code == 401
    assert requests.post(NGINX + '/exercises', json={'name': 'Pushups'}, headers=ADMIN).status_code == 403


def test_get_exercises_open_to_all():
    response = requests.get(NGINX + '/exercises')  # no API-key needed (Piazza @47)
    assert response.status_code == 200
    assert sorted(e['exercise-code'] for e in response.json()) == ['inc1', 'pus1', 'pus2']
    strength = requests.get(NGINX + '/exercises?type=strength').json()
    assert all(e['type'] == 'strength' for e in strength)
    assert requests.get(NGINX + '/exercises?difficulty=nope').json() == []
    assert requests.get(NGINX + '/exercises?color=red').status_code == 400


# ---------------------------------------------- 4. /exercises/{exercise-code}

def test_get_one_exercise():
    response = requests.get(NGINX + '/exercises/pus1')
    assert response.status_code == 200 and response.json()['exercise-code'] == 'pus1'
    assert requests.get(NGINX + '/exercises/zzz1').status_code == 404
    assert requests.delete(NGINX + '/exercises/pus1', headers=ADMIN).status_code == 403  # not forwarded


# --------------------------------------------------- 8. /trainers (before 5)

def test_no_trainer_means_no_appointment():
    S['avi'] = new_user('cust')
    response = book('avi', 'pus1', {'date': '01/12/2026'})
    assert response.status_code == 422 and response.json() == {'availability': False}


def test_post_trainers():
    S['yossi'] = new_user('trainer')
    user_id, headers = S['yossi']
    response = add_trainer(user_id, headers, ['05/12/2026'])
    assert response.status_code == 201 and response.text == ''
    assert add_trainer(user_id, headers, []).status_code == 422                 # only once
    assert add_trainer(S['dana'][0], S['dana'][1], []).status_code == 401       # a customer
    assert add_trainer(user_id, S['dana'][1], []).status_code == 401            # someone else's key
    bad = requests.post(NGINX + '/trainers', json={'name': 't', 'user-id': user_id}, headers=headers)
    assert bad.status_code == 400                                               # not-avail missing
    assert trainer_dates('yossi') == []


# ------------------------------------------- 5. POST /schedule/{uid}/{code}

def test_book_appointment_reserves_trainer():
    response = book('dana', 'pus1', {'date': '01/12/2026', 'period': 'morning'})
    assert response.status_code == 201
    assert response.json() == {'appt-id': 1, 'user-id': S['dana'][0], 'availability': True,
                               'exercise-code': 'pus1', 'date': '01/12/2026', 'period': 'morning'}
    assert trainer_dates('yossi') == ['01/12/2026']


def test_trainer_has_one_appointment_per_date():
    # yossi is the only trainer and already works on 01/12
    response = book('avi', 'inc1', {'date': '01/12/2026'})
    assert response.status_code == 422 and response.json() == {'availability': False}
    S['rina'] = new_user('trainer')
    assert add_trainer(S['rina'][0], S['rina'][1], []).status_code == 201
    response = book('avi', 'inc1', {'date': '01/12/2026'})
    assert response.status_code == 201 and response.json()['period'] == 'morning'
    assert trainer_dates('rina') == ['01/12/2026']


def test_booking_rules():
    assert book('dana', 'pus1', {'date': '02/12/2026', 'period': 'morning'}).status_code == 201
    taken = book('avi', 'pus1', {'date': '02/12/2026', 'period': 'morning'})          # slot taken
    assert taken.status_code == 422 and taken.json() == {'availability': False}
    assert book('dana', 'inc1', {'date': '02/12/2026', 'period': 'morning'}).status_code == 422  # dana busy
    assert book('dana', 'pus1', {'date': '03/12/2026'}).status_code == 201             # 3rd for dana
    assert book('dana', 'pus2', {'date': '04/12/2026'}).status_code == 422             # 4th
    assert book('avi', 'pus1', {'date': '14/11/2026'}).status_code == 422
    assert book('avi', 'pus1', {'date': '16/12/2026'}).status_code == 422
    assert book('avi', 'pus1', {'date': '1/12/2026'}).status_code == 400
    assert book('avi', 'pus1', {'date': '06/12/2026', 'period': 'night'}).status_code == 400
    assert book('avi', 'zzz1', {'date': '06/12/2026'}).status_code == 404


def test_all_periods_taken():
    # 3 customers take the 3 periods of inc1 on 08/12 (one trainer each would be
    # needed per date, but a trainer works once per date: 2 trainers -> only 2 fit)
    for period in ['morning', 'afternoon']:
        user = 'p-' + period
        S[user] = new_user('cust')
        assert book(user, 'inc1', {'date': '08/12/2026', 'period': period}).status_code == 201
    S['p-evening'] = new_user('cust')
    no_trainer = book('p-evening', 'inc1', {'date': '08/12/2026', 'period': 'evening'})
    assert no_trainer.status_code == 422                     # both trainers already work on 08/12
    S['sara'] = new_user('trainer')
    assert add_trainer(S['sara'][0], S['sara'][1], []).status_code == 201
    assert book('p-evening', 'inc1', {'date': '08/12/2026', 'period': 'evening'}).status_code == 201
    full = book('avi', 'inc1', {'date': '08/12/2026'})       # no period, all 3 periods taken
    assert full.status_code == 422 and full.json() == {'availability': False}


def test_only_customers_book_for_themselves():
    dana_id = S['dana'][0]
    url = NGINX + f'/schedule/{dana_id}/pus1'
    assert requests.post(url, json={'date': '09/12/2026'}, headers=S['avi'][1]).status_code == 401
    yossi_id, yossi = S['yossi']
    assert requests.post(NGINX + f'/schedule/{yossi_id}/pus1', json={'date': '09/12/2026'},
                         headers=yossi).status_code == 401
    assert requests.post(NGINX + '/schedule/0/pus1', json={'date': '09/12/2026'}, headers=ADMIN).status_code == 401


# --------------------------------------- 6. /schedule/{uid}/appts/{appt-id}

def test_get_appointment():
    response = requests.get(appt_url('dana', 1), headers=S['dana'][1])
    assert response.status_code == 200
    assert response.json() == {'appt-id': 1, 'user-id': S['dana'][0], 'exercise-code': 'pus1',
                               'date': '01/12/2026', 'period': 'morning'}
    assert requests.get(appt_url('dana', 9), headers=S['dana'][1]).status_code == 404
    assert requests.get(appt_url('dana', 1), headers=S['avi'][1]).status_code == 401


def test_put_same_date_keeps_trainer():
    response = requests.put(appt_url('dana', 1), json={'date': '01/12/2026', 'period': 'evening'},
                            headers=S['dana'][1])
    assert response.status_code == 200 and response.json()['period'] == 'evening'
    assert '01/12/2026' in trainer_dates('yossi')


def test_put_new_date_moves_trainer():
    # 05/12: yossi is not available, so the appointment must move to rina or sara
    response = requests.put(appt_url('dana', 1), json={'date': '05/12/2026'}, headers=S['dana'][1])
    assert response.status_code == 200 and response.json()['appt-id'] == 1
    assert '01/12/2026' not in trainer_dates('yossi')              # old trainer released
    assert '05/12/2026' in trainer_dates('rina') + trainer_dates('sara')   # new trainer reserved


def test_failed_put_changes_nothing():
    def state():
        return (requests.get(appt_url('dana', 1), headers=S['dana'][1]).json(),
                trainer_dates('yossi'), trainer_dates('rina'), trainer_dates('sara'))
    before = state()
    for body in [{'date': '16/12/2026'}, {'date': '02/12/2026', 'period': 'morning'}, {'date': '2026-12-09'}]:
        assert requests.put(appt_url('dana', 1), json=body, headers=S['dana'][1]).status_code in (400, 422)
    assert state() == before


def test_delete_appointment_releases_trainer():
    holder = 'rina' if '05/12/2026' in trainer_dates('rina') else 'sara'
    assert requests.delete(appt_url('dana', 1), headers=S['dana'][1]).status_code == 204
    assert '05/12/2026' not in trainer_dates(holder)
    assert requests.get(appt_url('dana', 1), headers=S['dana'][1]).status_code == 404
    assert requests.delete(appt_url('dana', 1), headers=S['dana'][1]).status_code == 404


def test_deleted_exercise():
    response = book('avi', 'pus2', {'date': '10/12/2026'})
    assert response.status_code == 201
    avi_appt = response.json()['appt-id']
    assert requests.delete(SCHEDULE + '/exercises/pus2', headers=ADMIN).status_code == 204
    assert requests.get(NGINX + '/exercises/pus2').status_code == 404
    assert 'pus2' not in [e['exercise-code'] for e in requests.get(NGINX + '/exercises').json()]
    assert book('dana', 'pus2', {'date': '11/12/2026'}).status_code == 404                    # POST -> 404
    put = requests.put(appt_url('avi', avi_appt), json={'date': '11/12/2026'}, headers=S['avi'][1])
    assert put.status_code == 422                                                             # PUT -> 422
    assert requests.get(appt_url('avi', avi_appt), headers=S['avi'][1]).status_code == 200    # still there


# --------------------------------------------------------------- 7. /schedule

def test_get_schedule_manager_only():
    everything = requests.get(SCHEDULE + '/schedule', headers=ADMIN)
    assert everything.status_code == 200 and len(everything.json()) >= 6
    only = requests.get(SCHEDULE + '/schedule?exercise-code=inc1', headers=ADMIN).json()
    assert only and all(a['exercise-code'] == 'inc1' for a in only)
    assert all(set(a) == {'appt-id', 'user-id', 'exercise-code', 'date', 'period'} for a in only)
    assert requests.get(SCHEDULE + '/schedule?exercise-code=zzz1', headers=ADMIN).json() == []
    assert requests.get(SCHEDULE + '/schedule?user-id=1', headers=ADMIN).status_code == 400
    assert requests.get(SCHEDULE + '/schedule', headers=S['dana'][1]).status_code == 401
    assert requests.get(NGINX + '/schedule', headers=ADMIN).status_code == 403


# ------------------------------------------------------ 9-10. internal routes

def test_internal_routes_blocked_by_nginx():
    yossi_id = S['yossi'][0]
    assert requests.post(NGINX + f'/trainers/{yossi_id}/appts', json={'date': '12/12/2026'}).status_code == 403
    assert requests.put(NGINX + f'/trainers/{yossi_id}/appts',
                        json={'add-date': '12/12/2026', 'remove-date': None}).status_code == 403
    assert requests.get(NGINX + '/trainers/avail-dates').status_code == 403
    assert requests.get(NGINX + f'/trainers/{yossi_id}/appts', headers=S['rina'][1]).status_code == 401
