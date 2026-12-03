import os
import time
import uuid

import pymongo
from flask import Flask, jsonify, request

app = Flask(__name__)  # initialize Flask


# ---------------------------------------------------------------------------
# Database (lecture 5, Mongo primer). Everything is saved in MongoDB (the
# "mongo-users" container), so a restart after /kill/register starts with the
# same users and the same counter. The trainer service uses the same Mongo,
# but its own collection ("trainers").
# ---------------------------------------------------------------------------

client = pymongo.MongoClient(os.environ.get('MONGO_URI', 'mongodb://localhost:27017/'))  # set in docker-compose.yml
db = client['gym']
users = db['users']        # one document per user: {"name", "user-id", "role", "API-key"}
counters = db['counters']  # {"_id": "user-id", "value": <last user-id given out>}

ADMIN_ID = 0
ADMIN_NAME = "admin"
ADMIN_KEY = "ytngh52@gb&&ubt8"
ROLES = ['trainer', 'cust']  # the roles a user may register with ('mngr' is only the admin)


def setup_database():
    """Run once when the server starts. Mongo may still be starting, so try again
    for a while before giving up."""
    for attempt in range(30):
        try:
            # Create the admin only if he isn't there yet (slide 4): after a
            # restart the existing admin and all the other users stay as they are.
            if users.find_one({"user-id": ADMIN_ID}) is None:
                users.insert_one({"name": ADMIN_NAME, "user-id": ADMIN_ID,
                                  "role": "mngr", "API-key": ADMIN_KEY})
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


def get_caller():
    """The user whose API-key is in the X-Api-Key header, or None."""
    key = request.headers.get('X-Api-Key')
    if key is None:
        return None
    return users.find_one({"API-key": key})


def next_user_id():
    """The next free user-id: 1, 2, 3, ...
    The counter is a document in Mongo, not a Python variable, so after a crash
    it continues from where it was and ids already given out are never reused."""
    counter = counters.find_one({"_id": "user-id"})
    if counter is None:  # the very first user
        user_id = ADMIN_ID + 1
        counters.insert_one({"_id": "user-id", "value": user_id})
    else:
        user_id = counter['value'] + 1
        counters.update_one({"_id": "user-id"}, {"$set": {"value": user_id}})
    return user_id


def generate_api_key():
    """A random 16-character key that no other user has."""
    while True:
        key = uuid.uuid4().hex[:16]
        if users.find_one({"API-key": key}) is None:
            return key


# ---------------------------------------------------------------------------
# 1. /register
# ---------------------------------------------------------------------------

@app.route('/register', methods=['POST'])
def register():
    try:
        if not is_json_request():
            return jsonify({"error": "Expected application/json media type"}), 415
        data = request.get_json(silent=True)  # silent: bad JSON gives None instead of an exception
        if not body_is_valid(data, ['name', 'role']):  # both mandatory, empty name -> 400
            return jsonify({"error": "Malformed data"}), 400

        name = data['name']
        role = data['role']
        if role not in ROLES:  # e.g. "mngr": there is only one manager, the admin
            return jsonify({"error": "Role must be 'trainer' or 'cust'"}), 422
        if users.find_one({"name": name}) is not None:  # a user can only register once
            return jsonify({"error": "User already registered"}), 422

        user = {"name": name, "user-id": next_user_id(), "role": role, "API-key": generate_api_key()}
        users.insert_one(dict(user))  # a copy: insert_one adds "_id" to the dict it gets
        return jsonify(user), 201
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


@app.route('/register', methods=['GET'])
def get_users():
    try:
        caller = get_caller()
        if caller is None or caller['role'] != 'mngr':  # only the manager may list users
            return jsonify({"error": "Unauthorized"}), 401
        if request.args:  # this GET does not take a query string
            return jsonify({"error": "Malformed data"}), 400

        result = []
        for user in users.find({}):
            result.append(without_mongo_id(user))
        result.sort(key=lambda user: user['user-id'])  # admin (0) first, then 1, 2, ...
        return jsonify(result), 200
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


# ---------------------------------------------------------------------------
# 2. /validate/{user-id}
# ---------------------------------------------------------------------------

@app.route('/validate/<string:user_id>', methods=['POST'])
def validate(user_id):
    # Only other services call this (schedule and trainer), to check that the
    # user-id is registered with this key and to learn the user's role. NGINX
    # doesn't forward it, so end-users can't reach it through port 80. The key
    # comes in the body; an X-Api-Key header, if sent, is ignored.
    try:
        if not is_json_request():
            return jsonify({"error": "Expected application/json media type"}), 415
        data = request.get_json(silent=True)
        if not body_is_valid(data, ['API-key']):
            return jsonify({"error": "Malformed data"}), 400

        # The user-id comes from the URL as a string ("3"). Ids are ints in the
        # database, so convert it. Something like "abc" can't be any user's id.
        try:
            uid = int(user_id)
        except ValueError:
            return jsonify({"error": "Unauthorized"}), 401

        user = users.find_one({"user-id": uid, "API-key": data['API-key']})
        if user is None:
            # Wrong user-id and wrong key get the same 401 (never 404, slide 8).
            return jsonify({"error": "Unauthorized"}), 401
        return jsonify({"role": user['role']}), 200  # 200, not 201 (Piazza ruling in A1)
    except Exception as e:
        print("Exception: ", str(e), flush=True)
        return jsonify({"error": "Internal Server error"}), 500


# ---------------------------------------------------------------------------
# /kill/register  (slide 32): crash this service on purpose, to test that
# Docker compose restarts it (restart policy) and that no data is lost
# (everything is in Mongo, nothing in memory).
# ---------------------------------------------------------------------------

@app.route('/kill/register', methods=['GET'])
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
    print("running register service", flush=True)
    setup_database()
    app.run(host='0.0.0.0', port=8000, debug=False)
