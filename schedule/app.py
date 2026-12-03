import datetime
import os
import time

import pymongo
import requests
from flask import Flask, jsonify, request

app = Flask(__name__)  # initialize Flask


# ---------------------------------------------------------------------------
# Database (lecture 5, Mongo primer). The "mongo-schedule" container keeps the
# exercises and the appointments. Both schedule instances (schedule1 and
# schedule2) use this same database, so it doesn't matter which one NGINX
# sends a request to.
# ---------------------------------------------------------------------------

client = pymongo.MongoClient(os.environ.get('MONGO_URI', 'mongodb://localhost:27017/'))  # set in docker-compose.yml
db = client['gym']
exercises = db['exercises']  # {"name", "type", "muscle-group", "difficulty", "exercise-code", "deleted"}
appointments = db['appointments']  # {"appt-id", "user-id", "exercise-code", "date", "period", "trainer-id"}
counters = db['counters']    # {"_id": "code-pus", "value": 2} means pus1 and pus2 were given out
                             # {"_id": "appt-3", "value": 2} means user 3 got appt-ids 1 and 2

# The other services, reached by service name and container port on the Docker
# network (lecture 6), not localhost.
REGISTER_URL = os.environ.get('REGISTER_URL', 'http://register:8000')
TRAINER_URL = os.environ.get('TRAINER_URL', 'http://trainer:8000')
NINJA_URL = 'https://api.api-ninjas.com/v1/exercises'

ADMIN_ID = 0

PERIODS = ['morning', 'afternoon', 'evening']  # in this order: without a period, the first free one wins
FIRST_DAY = datetime.date(2026, 11, 15)        # bookings allowed from 15/11/2026 ...
LAST_DAY = datetime.date(2026, 12, 15)         # ... to 15/12/2026, both included
MAX_APPOINTMENTS = 3                           # active appointments per user (slide 15)


def setup_database():
    """Run once when the server starts: wait until Mongo answers."""
    for attempt in range(30):
        try:
            client.admin.command('ping')
            print("database ready", flush=True)
            return
        except Exception as e:
            print("waiting for mongo:", str(e), flush=True)
            time.sleep(2)
    raise RuntimeError("could not connect to mongo")


# ---------------------------------------------------------------------------
# Small helper functions used by several endpoints
# ---------------------------------------------------------------------------

def is_json_request():
    """True if the client said the body is JSON (Content-Type header)."""
    content_type = request.headers.get('Content-Type')
    # startswith also accepts "application/json; charset=utf-8"
    return content_type is not None and content_type.startswith('application/json')


def body_is_valid(data, required_fields, optional_fields=()):
    """Check the JSON body: an object, all required fields present, no unknown
    fields, and every value a non-empty string. Otherwise the request gets 400."""
    if not isinstance(data, dict):
        return False
    for field in required_fields:
        if field not in data:
            return False
    for field in data:
        if field not in required_fields and field not in optional_fields:
            return False
    for value in data.values():
        if not isinstance(value, str) or value.strip() == "":
            return False
    return True


def without_mongo_id(doc):
    """Mongo adds its own "_id" field to every document. It is not part of our
    JSON (and jsonify can't handle it), so remove it before returning."""
    doc.pop('_id', None)
    return doc


def exercise_json(exercise):
    """The exercise as the client sees it: the 5 fields, without our internal
    "deleted" flag and Mongo's "_id"."""
    return {
        "name": exercise['name'],
        "type": exercise['type'],
        "muscle-group": exercise['muscle-group'],
        "difficulty": exercise['difficulty'],
        "exercise-code": exercise['exercise-code'],
    }


# ---------------------------------------------------------------------------
# Who is calling? The register service owns the users, so we ask it.
# ---------------------------------------------------------------------------

def get_role(user_id):
    """Ask register whether the X-Api-Key header belongs to this user-id.
    Returns the user's role ('mngr', 'trainer' or 'cust'), or None if not."""
    key = request.headers.get('X-Api-Key')
    if key is None:
        return None
    response = requests.post(REGISTER_URL + '/validate/' + str(user_id),
                             json={"API-key": key}, timeout=10)
    if response.status_code == 200:
        return response.json()['role']
    if response.status_code == 401:
        return None
    raise RuntimeError("register /validate answered " + str(response.status_code))


def is_manager():
    """True if the caller is the manager. The manager is always user-id 0."""
    return get_role(ADMIN_ID) == 'mngr'


# ---------------------------------------------------------------------------
# API-Ninjas and exercise codes (same as assignment 1, counters now in Mongo)
# ---------------------------------------------------------------------------

def fetch_from_ninjas(name):
    """Look an exercise up in API-Ninjas.

    Returns (exercise, None) when Ninjas has an exercise with exactly this name
    (ignoring upper/lower case), otherwise (None, (error_message, status_code)):
    422 if there is no exact match, 502 for any other Ninjas problem (slide 13).
    """
    api_key = os.environ.get('NINJA_API_KEY')  # from .env, never written in the code (lecture 5)
    try:
        response = requests.get(NINJA_URL, params={'name': name},
                                headers={'X-Api-Key': api_key}, timeout=10)
    except requests.exceptions.RequestException:  # no network, DNS error, timeout, ...
        return None, ("API-Ninjas unavailable", 502)
    if response.status_code != 200:
        return None, ("API response code " + str(response.status_code), 502)
    try:
        results = response.json()
    except ValueError:  # the answer was not JSON
        return None, ("API-Ninjas returned an invalid response", 502)
    if not isinstance(results, list):
        return None, ("API-Ninjas returned an invalid response", 502)

    # Ninjas matches partially ("press" finds "Dumbbell Bench Press") and returns
    # several results. We need the one whose name is exactly the requested name.
    for result in results:
        if isinstance(result, dict) and str(result.get('name', '')).lower() == name.lower():
            exercise = {
                "name": result.get('name'),
                "type": result.get('type'),
                "muscle-group": result.get('muscle'),  # Ninjas calls it "muscle"
                "difficulty": result.get('difficulty'),
            }
            return exercise, None
    return None, ("Exercise not found in API-Ninjas", 422)


def make_exercise_code(name):
    """First 3 letters of the name in lower case + a digit: "Push-up" -> "pus1",
    the next exercise starting with "pus" -> "pus2", and so on.
    The counter for each prefix is a document in Mongo, so it survives a crash.
    It never goes down, so a deleted exercise's code is never handed out again
    (its old appointments still use that code)."""
    letters = ''
    for ch in name.lower():
        if 'a' <= ch <= 'z':
            letters += ch
    prefix = (letters + 'xxx')[:3]  # names with fewer than 3 letters are padded with x

    counter = counters.find_one({"_id": "code-" + prefix})
    if counter is None:  # first exercise with this prefix
        number = 1
        counters.insert_one({"_id": "code-" + prefix, "value": number})
    else:
        number = counter['value'] + 1
        counters.update_one({"_id": "code-" + prefix}, {"$set": {"value": number}})
    return prefix + str(number)


# ---------------------------------------------------------------------------
# 3. /exercises
# ---------------------------------------------------------------------------

@app.route('/exercises', methods=['POST'])
def add_exercise():
    try:
        if not is_json_request():
            return jsonify({"error": "Expected application/json media type"}), 415
        if not is_manager():  # only the manager adds exercises
            return jsonify({"error": "Unauthorized"}), 401
        data = request.get_json(silent=True)
        if not body_is_valid(data, ['name']):  # empty name -> 400
            return jsonify({"error": "Malformed data"}), 400

        name = data['name']
        for exercise in exercises.find({"deleted": False}):
            if exercise['name'].lower() == name.lower():
                return jsonify({"error": "Exercise already exists"}), 422

        exercise, problem = fetch_from_ninjas(name)
        if problem is not None:
            message, status = problem
            return jsonify({"error": message}), status

        exercise['exercise-code'] = make_exercise_code(exercise['name'])
        exercise['deleted'] = False  # DELETE /exercises/{code} sets it to True
        exercises.insert_one(dict(exercise))  # a copy: insert_one adds "_id" to the dict it gets
        return jsonify(exercise_json(exercise)), 201
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


@app.route('/exercises', methods=['GET'])
def get_exercises():
    try:
        # No API-key check: anyone may list the exercises (Piazza @47).
        query = request.args.to_dict()  # "?type=strength" -> {"type": "strength"}
        if len(query) > 1:
            return jsonify({"error": "Malformed data"}), 400
        for feature in query:
            if feature not in ('type', 'muscle-group', 'difficulty'):
                return jsonify({"error": "Malformed data"}), 400

        # Only exercises that are still offered (slide 11), plus the feature asked for.
        # The query dict is also a Mongo filter: {"type": "strength"}.
        mongo_filter = {"deleted": False}
        for feature, value in query.items():
            mongo_filter[feature] = value

        result = []
        for exercise in exercises.find(mongo_filter):
            result.append(exercise_json(exercise))
        return jsonify(result), 200  # no matches -> [] with 200
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


# ---------------------------------------------------------------------------
# 4. /exercises/{exercise-code}
# ---------------------------------------------------------------------------

@app.route('/exercises/<string:code>', methods=['GET'])
def get_exercise(code):
    try:
        # No API-key check: anyone may look at an exercise (Piazza @47).
        if request.args:  # this GET does not take a query string
            return jsonify({"error": "Malformed data"}), 400
        # A deleted exercise is no longer offered, so it is "not found" (slide 11).
        exercise = exercises.find_one({"exercise-code": code, "deleted": False})
        if exercise is None:
            return jsonify({"error": "Not found"}), 404
        return jsonify(exercise_json(exercise)), 200  # all 5 fields, with exercise-code (slide 11)
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


@app.route('/exercises/<string:code>', methods=['DELETE'])
def delete_exercise(code):
    try:
        if not is_manager():  # only the manager deletes exercises
            return jsonify({"error": "Unauthorized"}), 401
        exercise = exercises.find_one({"exercise-code": code, "deleted": False})
        if exercise is None:  # unknown, or already deleted
            return jsonify({"error": "Not found"}), 404
        # The exercise is no longer offered, but it stays in the database:
        # existing appointments for it remain (slide 11), and they still point
        # to its code. GET and new bookings skip exercises with deleted = True.
        exercises.update_one({"exercise-code": code}, {"$set": {"deleted": True}})
        return '', 204
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


# ---------------------------------------------------------------------------
# Scheduling helpers (from assignment 1; appointments now in Mongo, and every
# appointment also needs a trainer from the trainer service)
# ---------------------------------------------------------------------------

def next_appt_id(user_id):
    """The next appt-id for this user: 1, 2, 3, ... (per user, slide 16).
    Kept in Mongo like the user-id counter, so it survives a crash and a
    deleted appointment's id is never given out again."""
    counter = counters.find_one({"_id": "appt-" + str(user_id)})
    if counter is None:  # this user's first appointment
        appt_id = 1
        counters.insert_one({"_id": "appt-" + str(user_id), "value": appt_id})
    else:
        appt_id = counter['value'] + 1
        counters.update_one({"_id": "appt-" + str(user_id)}, {"$set": {"value": appt_id}})
    return appt_id


def parse_date(text):
    """Return the date for a string in exactly DD/MM/YYYY form ("01/12/2026"),
    or None for anything else ("1/12/2026", "2026-12-01", "31/02/2026")."""
    if len(text) != 10 or text[2] != '/' or text[5] != '/':
        return None
    for ch in text[0:2] + text[3:5] + text[6:10]:
        if ch not in '0123456789':  # not str.isdigit(): that also accepts digits like '２'
            return None
    try:
        return datetime.datetime.strptime(text, '%d/%m/%Y').date()
    except ValueError:  # e.g. 31/02/2026: right shape, but no such day
        return None


def date_in_window(text):
    return FIRST_DAY <= parse_date(text) <= LAST_DAY


def check_schedule_body(data):
    """Shared by POST and PUT on /schedule. Returns an error message for a bad
    body (-> 400), or None if date and the optional period are well-formed."""
    if not body_is_valid(data, ['date'], ['period']):
        return "Malformed data"
    if parse_date(data['date']) is None:
        return "Malformed data"
    if 'period' in data and data['period'] not in PERIODS:
        return "Malformed data"
    return None


def is_slot_taken(code, date, period, ignore=None):
    """True if anyone has an appointment for this exercise on this date and period.
    ignore=(user_id, appt_id) skips one appointment (used by PUT, which replaces it)."""
    for appt in appointments.find({"exercise-code": code, "date": date, "period": period}):
        if (appt['user-id'], appt['appt-id']) == ignore:
            continue
        return True
    return False


def is_user_busy(user_id, date, period, ignore_appt_id=None):
    """True if this user already has an appointment (any exercise) on this date and period."""
    for appt in appointments.find({"user-id": user_id, "date": date, "period": period}):
        if appt['appt-id'] == ignore_appt_id:
            continue
        return True
    return False


def find_free_period(user_id, code, date, ignore_appt_id=None):
    """The first period on this date where the exercise slot is free and the
    user has nothing else, or None if there is no such period."""
    for period in PERIODS:
        if not is_slot_taken(code, date, period, (user_id, ignore_appt_id)) \
                and not is_user_busy(user_id, date, period, ignore_appt_id):
            return period
    return None


def reserve_trainer(date):
    """Find a trainer who is free on this date and book him with the trainer
    service (slide 23). Returns the trainer's user-id, or None if nobody is free.
    A trainer has at most one appointment per date (slide 16), the trainer
    service enforces that."""
    response = requests.get(TRAINER_URL + '/trainers/avail-dates', params={'date': date}, timeout=10)
    if response.status_code != 200:
        raise RuntimeError("trainer /avail-dates answered " + str(response.status_code))
    for entry in response.json():  # [{"user-id": 4, "date": "01/12/2026"}, ...]
        trainer_id = entry['user-id']
        booked = requests.post(TRAINER_URL + '/trainers/' + str(trainer_id) + '/appts',
                               json={"date": date}, timeout=10)
        if booked.status_code == 200:
            return trainer_id
        # 422: someone else booked this trainer a moment ago, try the next one
    return None


def release_trainer(trainer_id, date):
    """Tell the trainer service that this trainer is free again on this date."""
    requests.put(TRAINER_URL + '/trainers/' + str(trainer_id) + '/appts',
                 json={"add-date": None, "remove-date": date}, timeout=10)


# ---------------------------------------------------------------------------
# 5. /schedule/{user-id}/{exercise-code}   (POST: book an appointment)
# ---------------------------------------------------------------------------

@app.route('/schedule/<string:user_id>/<string:code>', methods=['POST'])
def book_appointment(user_id, code):
    try:
        if not is_json_request():
            return jsonify({"error": "Expected application/json media type"}), 415
        # /validate checks that the key belongs to the user-id in the URL, so only
        # the user himself can book (slide 15). A mngr or trainer can't book at all.
        if get_role(user_id) != 'cust':
            return jsonify({"error": "Unauthorized"}), 401
        caller = int(user_id)  # safe: /validate accepted it, so it is a number
        data = request.get_json(silent=True)
        if check_schedule_body(data) is not None:
            return jsonify({"error": "Malformed data"}), 400
        # Unknown, or deleted (no longer offered) -> 404 (slide 16)
        if exercises.find_one({"exercise-code": code, "deleted": False}) is None:
            return jsonify({"error": "Not found"}), 404

        date = data['date']
        not_available = {"availability": False}  # every 422 below (slide 16: one field)

        if not date_in_window(date):  # 15/11/2026 - 15/12/2026 (slide 15)
            return jsonify(not_available), 422
        # Active = not cancelled, even if its date has passed (slide 15)
        if appointments.count_documents({"user-id": caller}) >= MAX_APPOINTMENTS:
            return jsonify(not_available), 422

        if 'period' in data:
            period = data['period']
            if is_slot_taken(code, date, period):
                return jsonify(not_available), 422
            if is_user_busy(caller, date, period):
                return jsonify(not_available), 422
        else:
            period = find_free_period(caller, code, date)
            if period is None:
                return jsonify(not_available), 422

        # Only now book a trainer: the appointment is returned only after the
        # trainer service accepted the date for this trainer (slide 23).
        trainer_id = reserve_trainer(date)
        if trainer_id is None:
            return jsonify(not_available), 422

        try:
            appt_id = next_appt_id(caller)
            appointments.insert_one({"appt-id": appt_id, "user-id": caller, "exercise-code": code,
                                     "date": date, "period": period, "trainer-id": trainer_id})
        except Exception:
            # The trainer is already booked but the appointment wasn't saved
            # (e.g. Mongo went down right now). Free the trainer again, or he
            # would stay "taken" on this date with no appointment.
            release_trainer(trainer_id, date)
            raise  # the outer except prints it and returns 500
        return jsonify({"appt-id": appt_id, "user-id": caller, "availability": True,
                        "exercise-code": code, "date": date, "period": period}), 201
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


# ---------------------------------------------------------------------------
# 6. /schedule/{user-id}/appts/{appt-id}   (GET, PUT, DELETE one appointment)
# ---------------------------------------------------------------------------

def find_appointment(user_id, appt_id_text):
    """The appointment of this user with this appt-id (from the URL), or None."""
    try:
        appt_id = int(appt_id_text)
    except ValueError:  # "abc" can't be an appt-id
        return None
    return appointments.find_one({"user-id": user_id, "appt-id": appt_id})


def appointment_json(appt):
    """The appointment as the client sees it (slide 17): without Mongo's "_id"
    and without the trainer-id, which is only for us."""
    return {"appt-id": appt['appt-id'], "user-id": appt['user-id'],
            "exercise-code": appt['exercise-code'], "date": appt['date'], "period": appt['period']}


@app.route('/schedule/<string:user_id>/appts/<string:appt_id>', methods=['GET'])
def get_appointment(user_id, appt_id):
    try:
        if get_role(user_id) != 'cust':  # only the user himself (slide 15)
            return jsonify({"error": "Unauthorized"}), 401
        if request.args:
            return jsonify({"error": "Malformed data"}), 400
        appt = find_appointment(int(user_id), appt_id)
        if appt is None:
            return jsonify({"error": "Not found"}), 404
        return jsonify(appointment_json(appt)), 200
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


@app.route('/schedule/<string:user_id>/appts/<string:appt_id>', methods=['PUT'])
def change_appointment(user_id, appt_id):
    # A PUT replaces the appointment with a new date/period. The appt-id and
    # exercise-code stay the same. If it fails, nothing changes (neither the
    # appointment nor the trainers), and the answer is only an error message
    # (Piazza ruling in A1).
    try:
        if not is_json_request():
            return jsonify({"error": "Expected application/json media type"}), 415
        if get_role(user_id) != 'cust':
            return jsonify({"error": "Unauthorized"}), 401
        caller = int(user_id)
        data = request.get_json(silent=True)
        if check_schedule_body(data) is not None:  # "exercise-code" in the body -> 400 too
            return jsonify({"error": "Malformed data"}), 400
        appt = find_appointment(caller, appt_id)
        if appt is None:
            return jsonify({"error": "Not found"}), 404

        code = appt['exercise-code']
        own_id = appt['appt-id']
        old_date = appt['date']
        old_trainer = appt['trainer-id']
        date = data['date']
        # Deleted exercise -> 422 (not 404 like POST), original stays (slide 17)
        if exercises.find_one({"exercise-code": code, "deleted": False}) is None:
            return jsonify({"error": "Exercise is no longer offered"}), 422
        if not date_in_window(date):
            return jsonify({"error": "Date must be between 15/11/2026 and 15/12/2026"}), 422

        # Check as if the old appointment were already gone: it may keep its own
        # slot, and it doesn't count against the user.
        if 'period' in data:
            period = data['period']
            if is_slot_taken(code, date, period, (caller, own_id)):
                return jsonify({"error": "This slot is already taken"}), 422
            if is_user_busy(caller, date, period, own_id):
                return jsonify({"error": "User already has an appointment at that date and period"}), 422
        else:
            period = find_free_period(caller, code, date, own_id)
            if period is None:
                return jsonify({"error": "No free period on that date"}), 422

        if date == old_date:
            # Same date, only the period changes: keep the same trainer (slide 17).
            trainer_id = old_trainer
        else:
            # New date: first book a trainer on the new date. If nobody is free,
            # stop here, and the old appointment and trainer stay as they were.
            trainer_id = reserve_trainer(date)
            if trainer_id is None:
                return jsonify({"error": "No trainer available on that date"}), 422

        try:
            appointments.update_one({"user-id": caller, "appt-id": own_id},
                                    {"$set": {"date": date, "period": period, "trainer-id": trainer_id}})
        except Exception:
            # A failed PUT must leave the trainers as they were (slide 23): if we
            # booked a new trainer above, free him again. The old trainer was not
            # touched yet, so he still has the old date.
            if date != old_date:
                release_trainer(trainer_id, date)
            raise  # the outer except prints it and returns 500
        if date != old_date:
            release_trainer(old_trainer, old_date)  # the old trainer is free on the old date again (slide 23)

        return jsonify({"appt-id": own_id, "user-id": caller, "availability": True,
                        "exercise-code": code, "date": date, "period": period}), 200
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


@app.route('/schedule/<string:user_id>/appts/<string:appt_id>', methods=['DELETE'])
def cancel_appointment(user_id, appt_id):
    try:
        if get_role(user_id) != 'cust':
            return jsonify({"error": "Unauthorized"}), 401
        caller = int(user_id)
        appt = find_appointment(caller, appt_id)
        if appt is None:
            return jsonify({"error": "Not found"}), 404
        release_trainer(appt['trainer-id'], appt['date'])  # slide 23: DELETE releases the trainer's date
        appointments.delete_one({"user-id": caller, "appt-id": appt['appt-id']})
        return '', 204
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


# ---------------------------------------------------------------------------
# 7. /schedule   (GET: every appointment in the gym, manager only)
# ---------------------------------------------------------------------------

@app.route('/schedule', methods=['GET'])
def get_schedule():
    try:
        if not is_manager():  # only the manager (slide 18)
            return jsonify({"error": "Unauthorized"}), 401
        query = request.args.to_dict()
        if len(query) > 1:
            return jsonify({"error": "Malformed data"}), 400
        for key in query:
            if key != 'exercise-code':  # the only query key allowed (slides 18-19)
                return jsonify({"error": "Malformed data"}), 400

        # {} = all appointments, or {"exercise-code": "ben1"} = only that exercise.
        # Appointments of a deleted exercise are included: they still exist (slide 11).
        mongo_filter = {}
        if 'exercise-code' in query:
            mongo_filter['exercise-code'] = query['exercise-code']

        result = []
        for appt in appointments.find(mongo_filter):
            result.append(appointment_json(appt))
        return jsonify(result), 200  # no matches -> [] with 200 (slide 19)
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


# ---------------------------------------------------------------------------
# /kill/schedule  (slide 32): crash this service on purpose, to test that
# Docker compose restarts it (restart policy) and that no data is lost
# (everything is in Mongo, nothing in memory).
# ---------------------------------------------------------------------------

@app.route('/kill/schedule', methods=['GET'])
def kill_container():
    # There are two schedule instances. NGINX sends each /kill/schedule to one
    # of them, so the TA sends it twice to crash both (slide 32).
    os._exit(1)  # ends the main process at once -> the container exits with code 1


# ---------------------------------------------------------------------------
# Unknown URLs and wrong methods: Flask answers these itself with an HTML
# page. These two handlers make it answer with JSON like everything else.
# ---------------------------------------------------------------------------

@app.errorhandler(404)
def not_found(e):
    return jsonify({"error": "Not found"}), 404


@app.errorhandler(405)
def method_not_allowed(e):
    return jsonify({"error": "Method not allowed"}), 405


if __name__ == '__main__':
    print("running schedule service", flush=True)
    setup_database()
    app.run(host='0.0.0.0', port=8080, debug=False)
