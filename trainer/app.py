import datetime
import os
import time

import pymongo
import requests
from flask import Flask, jsonify, request

app = Flask(__name__)  # initialize Flask


# ---------------------------------------------------------------------------
# Database (lecture 5, Mongo primer). The trainer service shares the
# "mongo-users" container with register, but uses its own collection
# ("trainers"), as slide 24 requires.
# ---------------------------------------------------------------------------

client = pymongo.MongoClient(os.environ.get('MONGO_URI', 'mongodb://localhost:27017/'))  # set in docker-compose.yml
db = client['gym']
trainers = db['trainers']  # {"user-id", "name", "not-avail": [dates], "appt-dates": [dates]}

# The register service, reached by service name and container port on the
# Docker network (lecture 6), not localhost.
REGISTER_URL = os.environ.get('REGISTER_URL', 'http://register:8000')

FIRST_DAY = datetime.date(2026, 11, 15)  # the scheduling period (slide 15) ...
LAST_DAY = datetime.date(2026, 12, 15)   # ... both days included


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


def parse_date(text):
    """Return the date for a string in exactly DD/MM/YYYY form ("01/12/2026"),
    or None for anything else ("1/12/2026", "2026-12-01", "31/02/2026")."""
    if not isinstance(text, str) or len(text) != 10 or text[2] != '/' or text[5] != '/':
        return None
    for ch in text[0:2] + text[3:5] + text[6:10]:
        if ch not in '0123456789':  # not str.isdigit(): that also accepts digits like '２'
            return None
    try:
        return datetime.datetime.strptime(text, '%d/%m/%Y').date()
    except ValueError:  # e.g. 31/02/2026: right shape, but no such day
        return None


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


def trainer_body_is_valid(data):
    """The POST /trainers body (slide 20): exactly the fields name (non-empty
    string), user-id (integer) and not-avail (a list of DD/MM/YYYY dates).
    Otherwise the request gets 400."""
    if not isinstance(data, dict):
        return False
    if sorted(data.keys()) != ['name', 'not-avail', 'user-id']:  # missing or unknown field
        return False
    if not isinstance(data['name'], str) or data['name'].strip() == "":
        return False
    # bool is a kind of int in Python (True == 1), so reject it explicitly
    if not isinstance(data['user-id'], int) or isinstance(data['user-id'], bool):
        return False
    if not isinstance(data['not-avail'], list):
        return False
    for date in data['not-avail']:
        if parse_date(date) is None:
            return False
    return True


# ---------------------------------------------------------------------------
# 8. /trainers
# ---------------------------------------------------------------------------

@app.route('/trainers', methods=['POST'])
def add_trainer():
    try:
        if not is_json_request():
            return jsonify({"error": "Expected application/json media type"}), 415
        if request.headers.get('X-Api-Key') is None:  # every request must carry the key (slide 20)
            return jsonify({"error": "Unauthorized"}), 401
        data = request.get_json(silent=True)
        # The user-id we must validate comes from the body, so the body is
        # checked before /validate can be called.
        if not trainer_body_is_valid(data):
            return jsonify({"error": "Malformed data"}), 400

        user_id = data['user-id']
        # /validate checks that the key belongs to this user-id, and that he
        # registered as a trainer. Only trainers may POST here (slide 20).
        if get_role(user_id) != 'trainer':
            return jsonify({"error": "Unauthorized"}), 401
        if trainers.find_one({"user-id": user_id}) is not None:  # a trainer can only POST once
            return jsonify({"error": "Trainer already added"}), 422

        # From now on the trainer can be given appointments. appt-dates starts
        # empty and is filled by the schedule service (POST/PUT /trainers/{id}/appts).
        trainers.insert_one({"user-id": user_id, "name": data['name'],
                             "not-avail": data['not-avail'], "appt-dates": []})
        return '', 201  # 201 with no JSON (slide 20)
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


# ---------------------------------------------------------------------------
# 9. /trainers/{user-id}/appts
#    GET  - the trainer himself: the dates on which he has an appointment
#    POST - only the schedule service: book the trainer on a date
#    PUT  - only the schedule service: add one date or remove one date
#    POST and PUT are internal: NGINX doesn't forward them, so end-users can't
#    send them through port 80 (slide 25), and there is no API-key to check.
# ---------------------------------------------------------------------------

def find_trainer(user_id_text):
    """The trainer document for the user-id in the URL, or None if this user
    never did POST /trainers (or the id isn't a number)."""
    try:
        user_id = int(user_id_text)
    except ValueError:
        return None
    return trainers.find_one({"user-id": user_id})


def book_date(user_id, date):
    """Add the date to the trainer's appointment dates, but only if he is
    available on it: not in his not-avail list, and no appointment on it yet
    (one appointment per date, slide 16). Returns True if the date was added.

    The check and the change are ONE update_one: Mongo only updates the
    document if it still matches the filter. Two schedule instances may book
    the same trainer at the same moment; with one update_one only one of them
    can succeed, the other gets modified_count == 0."""
    result = trainers.update_one({"user-id": user_id,
                                  "not-avail": {"$ne": date},     # the list does not contain date
                                  "appt-dates": {"$ne": date}},
                                 {"$push": {"appt-dates": date}})  # add date to the list
    return result.modified_count == 1


@app.route('/trainers/<string:user_id>/appts', methods=['GET'])
def get_trainer_appts(user_id):
    try:
        if get_role(user_id) != 'trainer':  # only the trainer with this user-id (slide 21)
            return jsonify({"error": "Unauthorized"}), 401
        if request.args:
            return jsonify({"error": "Malformed data"}), 400
        trainer = find_trainer(user_id)
        if trainer is None:  # registered as a trainer, but never did POST /trainers
            return jsonify({"error": "Not found"}), 404
        return jsonify(trainer['appt-dates']), 200  # e.g. ["01/12/2026", "05/12/2026"]
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


@app.route('/trainers/<string:user_id>/appts', methods=['POST'])
def add_trainer_appt(user_id):
    try:
        if not is_json_request():
            return jsonify({"error": "Expected application/json media type"}), 415
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or list(data.keys()) != ['date'] or parse_date(data['date']) is None:
            return jsonify({"error": "Malformed data"}), 400
        trainer = find_trainer(user_id)
        if trainer is None:
            return jsonify({"error": "Not found"}), 404
        if not book_date(trainer['user-id'], data['date']):
            return jsonify({"success": False}), 422  # not available on that date (slide 21)
        return jsonify({"success": True}), 200
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


@app.route('/trainers/<string:user_id>/appts', methods=['PUT'])
def change_trainer_appts(user_id):
    try:
        if not is_json_request():
            return jsonify({"error": "Expected application/json media type"}), 415
        data = request.get_json(silent=True)
        # Exactly the two fields add-date and remove-date. Exactly one of them is
        # null (None in Python), the other one is a date (slide 21).
        if not isinstance(data, dict) or sorted(data.keys()) != ['add-date', 'remove-date']:
            return jsonify({"error": "Malformed data"}), 400
        add_date = data['add-date']
        remove_date = data['remove-date']
        if (add_date is None) == (remove_date is None):  # both null, or both set
            return jsonify({"error": "Malformed data"}), 400
        if add_date is not None and parse_date(add_date) is None:
            return jsonify({"error": "Malformed data"}), 400
        if remove_date is not None and parse_date(remove_date) is None:
            return jsonify({"error": "Malformed data"}), 400
        trainer = find_trainer(user_id)
        if trainer is None:
            return jsonify({"error": "Not found"}), 404

        if add_date is not None:
            # Same rules as POST: not if he already has an appointment on that date
            if not book_date(trainer['user-id'], add_date):
                return jsonify({"success": False}), 422
        else:
            # Remove the date, but only if it is in his list. Again one
            # update_one: modified_count is 0 if the date wasn't there.
            result = trainers.update_one({"user-id": trainer['user-id'], "appt-dates": remove_date},
                                         {"$pull": {"appt-dates": remove_date}})  # remove date from the list
            if result.modified_count == 0:
                return jsonify({"success": False}), 422
        return jsonify({"success": True}), 200
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


# ---------------------------------------------------------------------------
# 10. /trainers/avail-dates
#     Internal: only the schedule service sends it, so there is no API-key to
#     check (slide 22). NGINX doesn't forward it.
# ---------------------------------------------------------------------------

@app.route('/trainers/avail-dates', methods=['GET'])
def get_avail_dates():
    try:
        query = request.args.to_dict()
        for key in query:
            if key != 'date':  # the only query key allowed (slide 22)
                return jsonify({"error": "Malformed data"}), 400
        if 'date' in query:
            if parse_date(query['date']) is None:
                return jsonify({"error": "Malformed data"}), 400
            dates = [query['date']]
        else:
            # No date given: every day of the scheduling period, 15/11 - 15/12
            dates = []
            day = FIRST_DAY
            while day <= LAST_DAY:
                dates.append(day.strftime('%d/%m/%Y'))
                day += datetime.timedelta(days=1)

        # A trainer is available on a date if he did POST /trainers, the date is
        # not in his not-avail list, and he has no appointment on it yet.
        # We return every available trainer (slide 22 allows more than one per
        # date), so the schedule service can try the next one if the first is
        # booked by someone else a moment later.
        result = []
        for date in dates:
            for trainer in trainers.find({"not-avail": {"$ne": date}, "appt-dates": {"$ne": date}}):
                result.append({"user-id": trainer['user-id'], "date": date})
        return jsonify(result), 200  # nobody available -> [] with 200
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


# ---------------------------------------------------------------------------
# /kill/trainer  (slide 32): crash this service on purpose, to test that
# Docker compose restarts it (restart policy) and that no data is lost
# (everything is in Mongo, nothing in memory).
# ---------------------------------------------------------------------------

@app.route('/kill/trainer', methods=['GET'])
def kill_container():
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
    print("running trainer service", flush=True)
    setup_database()
    app.run(host='0.0.0.0', port=8000, debug=False)
