# High-availability tests for assignment 2 (slides 31-33, 35): load balancing,
# restart after /kill, and persistence after a crash and after down/up.
#
# These tests run docker compose commands themselves, so run them on the
# machine where the application runs, from the project folder:
#
#     docker compose up --build -d
#     pytest -v tests/test_assignment2.py     (optional, on an empty database)
#     pytest -v tests/test_ha.py
#
# They work on an empty or a used database. They take about a minute,
# because they wait for crashed containers to come back.

import os
import subprocess
import time
import uuid

import requests

NGINX = os.environ.get('NGINX_URL', 'http://localhost')
REGISTER = os.environ.get('REGISTER_URL', 'http://localhost:5001')
SCHEDULE = os.environ.get('SCHEDULE_URL', 'http://localhost:5003')
ADMIN = {'X-Api-Key': 'ytngh52@gb&&ubt8'}
PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the folder with docker-compose.yml


def compose(*args):
    """Run 'docker compose <args>' in the project folder and return its output."""
    result = subprocess.run(['docker', 'compose', *args], cwd=PROJECT, capture_output=True, text=True, check=True)
    return result.stdout + result.stderr


def restart_count(service):
    """How many times Docker restarted this service's container."""
    container = compose('ps', '-q', service).strip()
    out = subprocess.run(['docker', 'inspect', '-f', '{{.RestartCount}}', container],
                         capture_output=True, text=True, check=True)
    return int(out.stdout.strip())


def wait_until_up(url, headers=None, seconds=60):
    """Wait until url answers with anything but 502 (502 = NGINX can't reach the service)."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            if requests.get(url, headers=headers, timeout=3).status_code != 502:
                return
        except requests.exceptions.RequestException:
            pass  # connection refused while the container starts
        time.sleep(1)
    raise AssertionError(url + ' did not come back within ' + str(seconds) + 's')


def kill(service):
    """GET /kill/<service> through NGINX. The service dies before it can answer."""
    try:
        return requests.get(NGINX + '/kill/' + service, timeout=10).status_code
    except requests.exceptions.RequestException:
        return None


def new_user(role):
    response = requests.post(NGINX + '/register', json={'name': role + '-' + uuid.uuid4().hex[:8], 'role': role})
    assert response.status_code == 201
    user = response.json()
    return user['user-id'], {'X-Api-Key': user['API-key']}


def some_exercise_code():
    """An exercise that exists (adds Pushups if the database is empty)."""
    requests.post(SCHEDULE + '/exercises', json={'name': 'Pushups'}, headers=ADMIN)  # 201, or 422 if it exists
    return requests.get(NGINX + '/exercises').json()[0]['exercise-code']


def count_requests(service, text):
    return compose('logs', '--no-log-prefix', service).count(text)


# ------------------------------------------------------------ load balancing

def test_weighted_round_robin_3_to_1():
    some_exercise_code()
    time.sleep(11)  # NGINX skips a server for 10s after it failed; make sure both are in the rotation
    tag = 'lb' + uuid.uuid4().hex[:8]  # a fresh tag, so requests of earlier runs are not counted
    for i in range(40):
        assert requests.get(NGINX + '/exercises?' + tag + '=1').status_code in (200, 400)
    time.sleep(1)   # Flask writes the log line after the response; give Docker a moment to store it
    got1 = count_requests('schedule1', tag + '=1')
    got2 = count_requests('schedule2', tag + '=1')
    assert (got1, got2) == (30, 10), f'schedule1={got1} schedule2={got2}'


# ---------------------------------------------------- kill -> restart -> data

def test_kill_register_restarts_and_keeps_users():
    first_id, first = new_user('cust')
    before = restart_count('register')
    assert kill('register') in (502, None)
    wait_until_up(REGISTER + '/register', headers=ADMIN)
    assert restart_count('register') == before + 1
    names = [u['user-id'] for u in requests.get(REGISTER + '/register', headers=ADMIN).json()]
    assert first_id in names and 0 in names and names.count(0) == 1   # old users kept, admin not re-created
    second_id, second = new_user('cust')
    assert second_id == first_id + 1                                  # ids continue, no collision


def test_kill_trainer_restarts_and_keeps_trainers():
    trainer_id, headers = new_user('trainer')
    assert requests.post(NGINX + '/trainers', json={'name': 't', 'user-id': trainer_id, 'not-avail': []},
                         headers=headers).status_code == 201
    before = restart_count('trainer')
    assert kill('trainer') in (502, None)
    wait_until_up(NGINX + f'/trainers/{trainer_id}/appts', headers=headers)
    assert restart_count('trainer') == before + 1
    assert requests.get(NGINX + f'/trainers/{trainer_id}/appts', headers=headers).status_code == 200
    again = requests.post(NGINX + '/trainers', json={'name': 't', 'user-id': trainer_id, 'not-avail': []},
                          headers=headers)
    assert again.status_code == 422                                   # still known as a trainer


def test_kill_schedule_twice_crashes_both_and_keeps_data():
    code = some_exercise_code()
    exercises_before = requests.get(NGINX + '/exercises').json()
    schedule_before = requests.get(SCHEDULE + '/schedule', headers=ADMIN).json()
    before1, before2 = restart_count('schedule1'), restart_count('schedule2')
    assert kill('schedule') in (502, None)
    assert kill('schedule') in (502, None)
    wait_until_up(SCHEDULE + '/exercises')
    time.sleep(3)
    assert restart_count('schedule1') > before1 and restart_count('schedule2') > before2   # both crashed
    wait_until_up(NGINX + '/exercises')
    assert requests.get(NGINX + '/exercises').json() == exercises_before
    assert requests.get(SCHEDULE + '/schedule', headers=ADMIN).json() == schedule_before
    assert requests.get(NGINX + '/exercises/' + code).status_code == 200


# ----------------------------------------------------------- down and up

def test_data_survives_compose_down_and_up():
    users = requests.get(REGISTER + '/register', headers=ADMIN).json()
    exercises = requests.get(NGINX + '/exercises').json()
    schedule = requests.get(SCHEDULE + '/schedule', headers=ADMIN).json()
    compose('down')            # no -v: the volumes (the databases) stay
    compose('up', '-d')
    wait_until_up(REGISTER + '/register', headers=ADMIN, seconds=120)
    wait_until_up(SCHEDULE + '/exercises', seconds=120)
    wait_until_up(NGINX + '/exercises', seconds=120)
    assert requests.get(REGISTER + '/register', headers=ADMIN).json() == users
    assert requests.get(NGINX + '/exercises').json() == exercises
    assert requests.get(SCHEDULE + '/schedule', headers=ADMIN).json() == schedule
