# Assignment 2 — HA and Robust Applications (Cloud Computing, RUNI)

**Due:** Sunday 13/12/2026, 23:59 · **Partners:** Ron Dahan, Ofri Vaknin · **Zip:** `RonDahan_OfriVaknin.zip`
**Base:** Assignment 1 (`exercise1/`): one Flask `app.py`, all state in memory, `X-Api-Key` header, port 5001.
**Graded by:** `docker compose up --build`, then REST calls to host ports **5001** (register), **5003** (schedule) and **80** (NGINX). They test query strings, restarts after `/kill`, persistence after restarts, NGINX allow/deny, and the 3:1 load balancing.

---

## 0. What carries over from A1 (keep it)

**Style:** keep the course style from A1's CLAUDE.md in each service: one `app.py` per service, `@app.route`, inline checks with `return jsonify({"error": ...}), code`, every handler wrapped in `try/except` → 500, the JSON `errorhandler(404/405)`, and no Blueprints, factories or decorators. Each service copies the helpers it needs (`is_json_request`, `body_is_valid`, `parse_date`, …).

**Conventions (unchanged):**
- Check order in every handler: **415 → 401 → 400 → 404 → 422**.
- Error messages: 400 "Malformed data", 404 "Not found", 415 "Expected application/json media type", 500 "Internal Server error". Ninja failures → 502 `"API response code <n>"` / `"API-Ninjas unavailable"` (already 502 in A1).
- **401** for a missing or bad key **and** for the wrong role or owner (A1 never used 403). Inside the services, 403 is used only by NGINX.
- Strict body (`body_is_valid`): a missing, unknown or non-string field → 400. A bad date format or an invalid `period` → 400. A date outside the window → 422.
- A GET with no defined query string and any `request.args` → 400. `GET /exercises` takes **exactly one** of `type` / `muscle-group` / `difficulty`.
- `POST /validate` → **200** (Piazza). Header `X-Api-Key`. The field in /validate's body is `API-key`.
- Exercise code: per-prefix counter, **never reused**, pad with `x`. Duplicate exercise name (case-insensitive) → 422.
- PUT: body is only `date` + optional `period` (`exercise-code` in the body → 400). On failure it returns only `{"error": ...}`. The appt-id and exercise stay the same.
- `.env` (`NINJA_API_KEY=...`) is listed in `.dockerignore` and never copied into an image. It goes into the zip.

**What changes in A1 code:**

| A1 | A2 |
|---|---|
| Module-level dicts, `global next_user_id` | MongoDB collections + atomic counters |
| `get_caller_id()` looks the key up in `users` | register has the users. The other services call `POST register:8000/validate/{uid}` (see §2.1) |
| `/validate` → `{"privileged": bool}` | → `{"role": "mngr"/"trainer"/"cust"}` |
| `/register` body `{name}` | `{name, role}`, role ∈ trainer/cust. The response and `GET /register` add `role` |
| `DELETE /exercises` does `del exercises[code]` | soft delete (`deleted: true`). GET → 404, POST /schedule → 404, PUT → 422 |
| `GET /exercises/{code}` without `exercise-code` | **with** `exercise-code` (slide 11) |
| POST /schedule 422 = full record with `appt-id: 0` (Piazza @29) | slide 16: **one field, `{"availability": false}`** (ask on Piazza, see §10) |
| Booking needs only a free slot | also needs a trainer. A mngr or trainer can't book. "Active" = not cancelled, past dates included |
| `app.run(port=5001)`, one container | register 8000, trainer 8000, schedule 8080, all set up in compose |
| `make_zip.sh` zips 6 files | zips the whole tree (§7) |

---

## 1. Architecture (docker-compose)

| Service | Build / image | Container port | Host port | DB |
|---|---|---|---|---|
| `register` | `./register` | 8000 | **5001** | `mongo-users`: `users`, `counters` |
| `trainer` | `./trainer` | 8000 | — | `mongo-users`: `trainers` (different collection, required) |
| `schedule1` | `./schedule` | 8080 | **5003** | `mongo-schedule`: `exercises`, `appointments`, `counters` |
| `schedule2` | `./schedule` (same build) | 8080 | — (container port only) | same |
| `mongo-users` | `mongo` | 27017 | — | named volume → `/data/db` |
| `mongo-schedule` | `mongo` | 27017 | — | named volume → `/data/db` |
| `nginx` | `nginx` + `./nginx/nginx.conf` | 80 | **80** | — |

Calls between services use the service name and container port (`http://register:8000/...`), never `localhost`.
- schedule → register `/validate`. trainer → register `/validate`.
- schedule → trainer: `GET /trainers/avail-dates`, `POST|PUT /trainers/{x}/appts`.

**Compose:**
- [ ] `restart: on-failure` on register, trainer, schedule1 and schedule2 (`os._exit(1)` → exit code 1). nginx gets one too.
- [ ] Order with `depends_on`: mongos (`healthcheck` + `service_healthy`) → register → trainer → schedule1/2 → nginx. The apps also retry the Mongo connection at startup.
- [ ] Named volumes for the mongos. Data has to survive both `/kill` and `docker compose down` / `up` (without `-v`).
- [ ] `env_file: .env` on schedule1/2. Keep the A1 rule: never `COPY .env`.
- [ ] Each image works like A1's: `python:3.12-slim`, `CMD ["python3", "app.py"]`, a **single process** (with gunicorn workers `/kill` wouldn't fail the container). `requirements.txt` adds `pymongo`.
- [ ] Mongo URLs come from the `environment:` in compose (`MONGO_URL=mongodb://mongo-users:27017`), not hardcoded.

---

## 2. Shared rules

### 2.1 Identifying the caller (the most important design decision)
In A1 the key alone identified the user. In A2, `/validate` needs **user-id + key**, and the TA sends only `X-Api-Key`. So we take the user-id from wherever the request has it:

| Endpoint | user-id comes from | Check |
|---|---|---|
| `/schedule/{uid}/...` | the path | `validate(uid, key)`, role must be `cust` |
| `GET /trainers/{uid}/appts` | the path | `validate(uid, key)`, role `trainer` |
| `POST /trainers` | the body's `user-id` | `validate(body uid, key)`, role `trainer` |
| mngr only: `POST /exercises`, `DELETE /exercises/{c}`, `GET /schedule` | the admin is always id **0** | `validate(0, key)` → otherwise 401 |
| `GET /register` | the register service itself | look the key up in `users` (as in A1) |
| `GET /exercises`, `GET /exercises/{c}` | — | **no check: anyone may call them (Piazza @47)** |

`/validate` failure → 401. Register down → 500 (try/except).

### 2.2 Persistence and restarts
- [ ] **No state in memory.** Users, trainers, exercises, code counters, appointments, appt counters: all of it in Mongo.
- [ ] **Admin seeded only if missing** (`update_one({"user-id":0}, {"$setOnInsert": admin}, upsert=True)`). Never reset at startup.
- [ ] **Atomic counters:** `find_one_and_update({"_id": "user-id"}, {"$inc": {"seq": 1}}, upsert=True, return_document=AFTER)`. The first real user gets 1. Same for `appt:<uid>` and for the code prefix `code:<pus>`. Never reused, as in A1.
- [ ] Unique indexes: users `name`, `user-id`, `API-key`. exercises `exercise-code`. appointments `(exercise-code, date, period)`, `(user-id, date, period)` and `(user-id, appt-id)`.
- [ ] **Two schedule instances share one DB.** Booking does an insert and catches `DuplicateKeyError` → 422. A check followed by an insert alone isn't enough.
- [ ] Store the documents without Mongo's `_id` in responses (`projection={"_id": 0}`), otherwise `jsonify` fails.
- [ ] `GET /kill/register`, `/kill/schedule`, `/kill/trainer` → `os._exit(1)`.

---

## 3. register MS (5001 → 8000)

- [ ] **POST /register** `{name, role}`: 415 → 400 (strict body, empty name) → role not `trainer`/`cust` (including `mngr`) → 422 (§10) → duplicate name → 422 → 201 `{name, role, user-id, API-key}` (`uuid4().hex[:16]`, unique).
- [ ] **GET /register**: admin key only (otherwise 401). Query string → 400. Array of `{name, user-id, role, API-key}`, admin included.
- [ ] **POST /validate/{uid}** `{API-key}` → 200 `{role}`. A wrong id / wrong key / non-integer id → 401.
- [ ] `/kill/register`.

---

## 4. schedule MS (5003 → 8080, ×2)

- [ ] **POST /exercises** (mngr, `validate(0)`). A1 logic + persistent counter + `deleted: false`. Duplicate name, deleted ones included → 422.
- [ ] **GET /exercises**: only `deleted: false`. A1 query rules.
- [ ] **GET /exercises/{c}** → the 5 fields, **including `exercise-code`**. Deleted / unknown → 404.
- [ ] **DELETE /exercises/{c}** (mngr) → `deleted: true`, 204. Deleted / unknown → 404.
- [ ] **POST /schedule/{uid}/{c}**, order:
  1. 415 → 401 (validate uid from the path, role `cust`).
  2. 400 (body / date format / period).
  3. 404 (exercise unknown **or deleted**).
  4. 422 `{"availability": false}` for: date outside 15/11–15/12; 3 active appointments; slot taken; user busy in that date+period; no free period; **no trainer on that date**.
  5. Period = the requested one, or the first free one in morning → afternoon → evening (A1's `find_free_period`).
  6. `GET trainer:8000/trainers/avail-dates?date=d` → try `POST /trainers/{x}/appts {date}` for each candidate until one returns 200. None → 422.
  7. `insert` the appointment `{appt-id, user-id, exercise-code, date, period, trainer-id}`. On `DuplicateKeyError` → **release the trainer** (`PUT {add-date:null, remove-date:d}`) → 422.
  8. 201 `{appt-id, user-id, availability: true, exercise-code, date, period}` (`trainer-id` is not returned).
- [ ] **GET /schedule/{uid}/appts/{id}** → `{appt-id, user-id, exercise-code, date, period}`. 404 if none. ⚠ The URL changed from A1 (`/appts/` added), so the old `/schedule/{uid}/{id}` routes are dropped.
- [ ] **PUT /schedule/{uid}/appts/{id}** (A1 order + trainers):
  - exercise deleted → 422. Date outside the window → 422. Slot / user busy / no free period → 422 (the old appointment doesn't count).
  - **Same date** → same trainer, update only the period.
  - **New date** → reserve a trainer on the new date (same as POST) → update the appointment (catch `DuplicateKeyError` → release the new trainer → 422) → release the old trainer from the old date.
  - Any failure → the appointment and trainer assignments stay unchanged. Failure body `{"error"}`. Success 200 = POST shape.
- [ ] **DELETE /schedule/{uid}/appts/{id}** → `PUT remove-date` on the trainer → delete the document → 204.
- [ ] **GET /schedule** (mngr) → A1 logic, from Mongo.
- [ ] `/kill/schedule`.

---

## 5. trainer MS (→ 8000, no host port)

Document in `trainers`: `{user-id, name, not-avail: [...], appt-dates: [...]}`.
- [ ] **POST /trainers** `{name, user-id, not-avail}`: 415 → 401 (validate body uid, role `trainer`) → 400 (`user-id` int, `not-avail` a list of DD/MM/YYYY strings, name a non-empty string) → already posted → 422 → **201 with an empty body**. Until a trainer POSTs here, he gets no appointments.
- [ ] **GET /trainers/{uid}/appts** (that trainer only) → array of dates.
- [ ] **POST /trainers/{uid}/appts** (internal) `{date}` → atomic: `find_one_and_update({user-id:x, not-avail:{$ne:d}, appt-dates:{$ne:d}}, {$addToSet:{appt-dates:d}})` → 200 `{success:true}` / 422 `{success:false}`.
- [ ] **PUT /trainers/{uid}/appts** (internal) `{add-date, remove-date}`: exactly one is null (otherwise 400). add = same as POST. remove: not in the list → 422 `{success:false}`, otherwise `$pull` → 200 `{success:true}`.
- [ ] **GET /trainers/avail-dates[?date=]** (internal, no auth) → `[{user-id, date}]`: trainers who POSTed, the date not in `not-avail` and not in `appt-dates`. With no `date` → every date in the window. Another key / bad date → 400.
- [ ] `/kill/trainer`.

The `trainer` name in the body comes from the trainer. We don't check that it matches the name in register (§10).

---

## 6. NGINX (80)

Allow only these. **Everything else → 403** (a catch-all `location / { return 403; }`).

| Route | Methods | → |
|---|---|---|
| `= /register` | POST | `register:8000` |
| `= /exercises` | GET | upstream schedule |
| `~ ^/exercises/[^/]+$` | GET | upstream schedule |
| `~ ^/schedule/[^/]+/appts/[^/]+$` | GET, PUT, DELETE | upstream schedule (**before** the next rule) |
| `~ ^/schedule/[^/]+/[^/]+$` | POST | upstream schedule |
| `= /trainers` | POST | `trainer:8000` |
| `~ ^/trainers/[^/]+/appts$` | GET | `trainer:8000` |
| `= /kill/register` · `= /kill/schedule` · `= /kill/trainer` | GET | matching service |

- [ ] Method check inside each location: `limit_except GET { deny all; }` (deny → 403). Note: `limit_except GET` also allows HEAD.
- [x] `upstream schedule_svc { server schedule1:8080 weight=3; server schedule2:8080 weight=1; }` (tested: 40 GETs -> 30 / 10).
- [x] NGINX defaults kept (`proxy_next_upstream error timeout`, `max_fails=1`). Tested: one `GET /kill/schedule` crashes **both** instances, because NGINX retries the failed GET on the other instance. The TA's second `/kill/schedule` then gets 502 too, so the scheduler is fully down as slide 32 expects. With `proxy_next_upstream off` the second kill could hit the already-dead instance again and leave the other one up, so we don't use it. Bonus: while one instance is down, GETs are retried on the other one (POST/PUT/DELETE are not retried).
- [ ] Must be 403: `GET /schedule`, `POST|DELETE /exercises…`, `GET /register`, `/validate`, `POST|PUT /trainers/{uid}/appts`, `/trainers/avail-dates`.
- [ ] Headers (`X-Api-Key`, `Content-Type`) pass through by default.

---

## 7. Layout and submission

```
exercise2/
├── docker-compose.yml
├── .env  .env.example  .gitignore
├── nginx/nginx.conf
├── register/  app.py  Dockerfile  requirements.txt  .dockerignore
├── schedule/  app.py  Dockerfile  requirements.txt  .dockerignore
├── trainer/   app.py  Dockerfile  requirements.txt  .dockerignore
├── partners.txt          # update the title to Assignment 2
├── make_zip.sh           # zip the whole tree with its folders (without tests/ docs/ .venv)
├── tests/                # pytest + requests against localhost:80/5001/5003 (A1 style)
└── docs/ CLAUDE.md README.md (repo only)
```

---

## 8. Work plan

- [ ] **P0** Create `exercise2/` (a new git repo or a branch), copy partners/zip/tests from A1, write the compose file with the 2 mongos. Post the §10 questions on Piazza.
- [ ] **P1 register:** move the users part of A1 → Mongo, roles, admin seed, counter, `/validate` with role, kill.
- [ ] **P2 trainer:** all of §5.
- [ ] **P3 schedule:** move the rest of A1 → Mongo, new URLs `/appts/`, soft delete, role checks through validate, trainer reservation + rollback, kill.
- [ ] **P4 compose:** restarts, healthchecks, order, schedule2.
- [ ] **P5 NGINX.**
- [ ] **P6 tests** (§9) + adapt A1's tests (`test_users`, `test_exercises`, `test_schedule`, `test_extended`) to the new ports, URLs and roles.
- [ ] **P7** Run from the unzipped zip on a second machine (Ofri's) → submit by 13/12.

---

## 9. Test checklist

**register:** admin exists after the first `up` and isn't duplicated after a restart · trainer/cust → 201 with role · `role:"mngr"` rejected · duplicate name 422 · `GET /register` admin only · `/validate` returns role, wrong → 401.
**trainer:** POST /trainers via NGINX → 201 empty, twice → 422, cust → 401 · a not-avail date is respected · a trainer booked on date d isn't assigned another appointment on d.
**schedule:** exercises as in A1 + GET by code includes `exercise-code` · after DELETE: GET 404, POST appt 404, PUT 422, old appointment kept · booking with no trainer → 422 `{availability:false}` · 4th active → 422 · mngr/trainer can't book · PUT same date keeps the trainer · PUT new date moves the trainer · a failed PUT changes nothing (check the trainer's `GET /appts`) · DELETE releases the trainer · `GET /schedule` with/without `?exercise-code=`.
**HA:** `/kill/*` → 502 → restart → data and new ids continue (no collisions) · `/kill/schedule` ×2 kills both instances · `down` / `up` keeps the data.
**NGINX:** everything outside the table → 403 · 40 × `GET /exercises` → about 30/10 (`docker compose logs schedule1 schedule2`).

---

## 10. Open questions → Piazza `homework_#2` (current default in brackets)

1. ~~How does `GET /exercises*` identify the caller?~~ **Answered (Piazza @47): no API-key check, anyone may call them.**
2. POST /schedule 422 body: just `{"availability": false}` (slide 16) or the full record from A1 (Piazza @29)? [slide 16]
3. Wrong role / wrong owner: 401 as in A1, or 403? [401]
4. `/register` with a `role` string that isn't valid (`"mngr"`, `"boss"`): 400 or 422? [422]
5. `/trainers/avail-dates` with no `date`: every date in the window? [yes]
6. POST /trainers: should the `name` match the name in register? [not checked]
