import os
import math
import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (
    Flask, abort, flash, g, redirect, render_template, request, session, url_for
)
from werkzeug.security import check_password_hash, generate_password_hash


app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("HMS_SECRET_KEY") or os.environ.get("SECRET_KEY") or secrets.token_hex(32),
    DATABASE=os.environ.get("HMS_DATABASE") or os.path.join(app.root_path, "database.db"),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("HMS_COOKIE_SECURE") == "1",
)

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('patient', 'doctor', 'admin')),
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS departments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS patients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    phone TEXT NOT NULL DEFAULT '',
    date_of_birth TEXT NOT NULL DEFAULT '',
    gender TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS doctors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    department_id INTEGER NOT NULL REFERENCES departments(id),
    specialty TEXT NOT NULL DEFAULT '',
    license_number TEXT NOT NULL UNIQUE,
    consultation_fee REAL NOT NULL DEFAULT 50 CHECK (consultation_fee >= 0)
);
CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    doctor_id INTEGER NOT NULL REFERENCES doctors(id),
    appointment_date TEXT NOT NULL,
    appointment_time TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Scheduled'
        CHECK (status IN ('Scheduled', 'Confirmed', 'Completed', 'Cancelled')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (doctor_id, appointment_date, appointment_time)
);
CREATE TABLE IF NOT EXISTS medical_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    doctor_id INTEGER NOT NULL REFERENCES doctors(id),
    appointment_id INTEGER REFERENCES appointments(id),
    diagnosis TEXT NOT NULL,
    prescription TEXT NOT NULL DEFAULT '',
    treatment TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS bills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    appointment_id INTEGER NOT NULL UNIQUE REFERENCES appointments(id),
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    amount REAL NOT NULL CHECK (amount >= 0),
    status TEXT NOT NULL DEFAULT 'Unpaid' CHECK (status IN ('Unpaid', 'Paid')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    paid_at TEXT
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    message TEXT NOT NULL,
    read_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(app.config["DATABASE"], timeout=30)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def notify(user_id, message):
    get_db().execute(
        "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
        (user_id, message),
    )


def valid_email(value):
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value))


def ensure_demo_user(db, name, email, password, role):
    user = db.execute("SELECT id, role FROM users WHERE email = ?", (email,)).fetchone()
    if user:
        if user["role"] != role:
            raise RuntimeError("Demo account {} already exists with a different role.".format(email))
        return user["id"]
    cursor = db.execute(
        "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, ?)",
        (name, email, generate_password_hash(password), role),
    )
    return cursor.lastrowid


def ensure_demo_appointment(db, patient_id, doctor_id, appointment_date, appointment_time, reason, status):
    existing = db.execute(
        """SELECT id FROM appointments
           WHERE patient_id = ? AND doctor_id = ? AND reason = ? ORDER BY id LIMIT 1""",
        (patient_id, doctor_id, reason),
    ).fetchone()
    if existing:
        return existing["id"]

    start_minutes = int(appointment_time[:2]) * 60 + int(appointment_time[3:])
    for day_offset in range(31):
        candidate_date = (appointment_date + timedelta(days=day_offset)).isoformat()
        first_slot = start_minutes if day_offset == 0 else 8 * 60
        for minutes in range(first_slot, 17 * 60, 30):
            slot = "{}:{:02d}".format(minutes // 60, minutes % 60)
            occupied = db.execute(
                """SELECT 1 FROM appointments
                   WHERE doctor_id = ? AND appointment_date = ? AND appointment_time = ?""",
                (doctor_id, candidate_date, slot),
            ).fetchone()
            if not occupied:
                cursor = db.execute(
                    """INSERT INTO appointments
                       (patient_id, doctor_id, appointment_date, appointment_time, reason, status)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (patient_id, doctor_id, candidate_date, slot, reason, status),
                )
                return cursor.lastrowid
    raise RuntimeError("Unable to find an appointment slot for demo data: {}.".format(reason))


def ensure_demo_record(db, patient_id, doctor_id, appointment_id, diagnosis, prescription, treatment):
    existing = db.execute(
        "SELECT id FROM medical_records WHERE appointment_id = ? LIMIT 1", (appointment_id,)
    ).fetchone()
    if not existing:
        db.execute(
            """INSERT INTO medical_records
               (patient_id, doctor_id, appointment_id, diagnosis, prescription, treatment)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (patient_id, doctor_id, appointment_id, diagnosis, prescription, treatment),
        )


def ensure_demo_notification(db, user_id, message):
    existing = db.execute(
        "SELECT 1 FROM notifications WHERE user_id = ? AND message = ? LIMIT 1",
        (user_id, message),
    ).fetchone()
    if not existing:
        db.execute(
            "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
            (user_id, message),
        )


DEMO_ACCOUNT_EMAILS = (
    "patient@hms.demo",
    "patient2@hms.demo",
    "doctor@hms.demo",
    "doctor.neuro@hms.demo",
    "doctor.pediatrics@hms.demo",
    "doctor.ortho@hms.demo",
    "admin@hms.demo",
)


def ensure_production_admin(db):
    active_admin = db.execute(
        "SELECT id FROM users WHERE role = 'admin' AND active = 1 LIMIT 1"
    ).fetchone()
    if active_admin:
        return

    email = os.environ.get("HMS_INITIAL_ADMIN_EMAIL", "").strip().lower()
    password = os.environ.get("HMS_INITIAL_ADMIN_PASSWORD", "")
    if not email and not password:
        raise RuntimeError(
            "No active administrator exists. Set HMS_INITIAL_ADMIN_EMAIL and "
            "HMS_INITIAL_ADMIN_PASSWORD to bootstrap one."
        )
    if not email or not password or not valid_email(email) or len(password) < 16:
        raise RuntimeError(
            "Set a valid HMS_INITIAL_ADMIN_EMAIL and an "
            "HMS_INITIAL_ADMIN_PASSWORD of at least 16 characters."
        )
    if email in DEMO_ACCOUNT_EMAILS:
        raise RuntimeError("Use a unique administrator email, not a demo account email.")

    name = os.environ.get("HMS_INITIAL_ADMIN_NAME", "Hospital Administrator").strip()
    if not name or len(name) > 100:
        raise RuntimeError("HMS_INITIAL_ADMIN_NAME must be between 1 and 100 characters.")
    existing = db.execute("SELECT id, role FROM users WHERE email = ?", (email,)).fetchone()
    password_hash = generate_password_hash(password)
    if existing:
        if existing["role"] != "admin":
            raise RuntimeError("HMS_INITIAL_ADMIN_EMAIL is already assigned to a non-admin account.")
        db.execute(
            "UPDATE users SET name = ?, password_hash = ?, active = 1 WHERE id = ?",
            (name, password_hash, existing["id"]),
        )
    else:
        db.execute(
            "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, 'admin')",
            (name, email, password_hash),
        )


def init_db():
    os.makedirs(os.path.dirname(os.path.abspath(app.config["DATABASE"])), exist_ok=True)
    db = sqlite3.connect(app.config["DATABASE"])
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript(SCHEMA)
    demo_mode = os.environ.get("HMS_DEMO_MODE", "true").strip().lower() in ("1", "true", "yes", "on")

    if demo_mode and db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        departments = [
            ("Cardiology", "Heart and cardiovascular care."),
            ("Neurology", "Care for the brain and nervous system."),
            ("Pediatrics", "Medical care for infants, children and adolescents."),
            ("Orthopedics", "Bone, joint and musculoskeletal care."),
        ]
        db.executemany("INSERT INTO departments (name, description) VALUES (?, ?)", departments)
        department_ids = {
            row["name"]: row["id"]
            for row in db.execute("SELECT id, name FROM departments").fetchall()
        }
        demo_users = [
            ("Avery Morgan", "patient@hms.demo", "patient123", "patient"),
            ("Morgan Ellis", "doctor@hms.demo", "doctor123", "doctor"),
            ("Jordan Patel", "admin@hms.demo", "admin123", "admin"),
        ]
        user_ids = {}
        for name, email, password, role in demo_users:
            cursor = db.execute(
                "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, ?)",
                (name, email, generate_password_hash(password), role),
            )
            user_ids[role] = cursor.lastrowid
        db.execute(
            "INSERT INTO patients (user_id, phone, date_of_birth, gender, address) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_ids["patient"], "555-0101", "1998-06-15", "Prefer not to say", "12 Example Road"),
        )
        db.execute(
            "INSERT INTO doctors (user_id, department_id, specialty, license_number, consultation_fee) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_ids["doctor"], department_ids["Cardiology"], "Cardiologist", "HMS-DEMO-001", 75),
        )
        patient_id = db.execute(
            "SELECT id FROM patients WHERE user_id = ?", (user_ids["patient"],)
        ).fetchone()["id"]
        doctor_id = db.execute(
            "SELECT id FROM doctors WHERE user_id = ?", (user_ids["doctor"],)
        ).fetchone()["id"]
        appointment_date = (date.today() + timedelta(days=2)).isoformat()
        db.execute(
            "INSERT INTO appointments (patient_id, doctor_id, appointment_date, appointment_time, reason, status) "
            "VALUES (?, ?, ?, ?, ?, 'Confirmed')",
            (patient_id, doctor_id, appointment_date, "10:00", "Routine heart health consultation"),
        )
        db.execute(
            "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
            (user_ids["patient"], "Welcome to Sankar Hospital. Your demo appointment is confirmed."),
        )
        db.execute(
            "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
            (user_ids["doctor"], "A new demo appointment has been assigned to you."),
        )

    department_details = [
        ("Cardiology", "Heart rhythm, cardiovascular health and prevention."),
        ("Neurology", "Diagnosis and care for brain and nervous system conditions."),
        ("Pediatrics", "Coordinated health care for infants, children and adolescents."),
        ("Orthopedics", "Bone, joint and mobility care from assessment to recovery."),
    ]
    db.executemany(
        "INSERT OR IGNORE INTO departments (name, description) VALUES (?, ?)",
        department_details,
    )
    department_ids = {
        row["name"]: row["id"]
        for row in db.execute("SELECT id, name FROM departments").fetchall()
    }

    if not demo_mode:
        placeholders = ",".join("?" for _ in DEMO_ACCOUNT_EMAILS)
        db.execute(
            "UPDATE users SET active = 0 WHERE email IN ({})".format(placeholders),
            DEMO_ACCOUNT_EMAILS,
        )
        ensure_production_admin(db)
        db.commit()
        db.close()
        return

    demo_accounts = [
        ("Avery Morgan", "patient@hms.demo", "patient123", "patient"),
        ("Samira Khan", "patient2@hms.demo", "patient123", "patient"),
        ("Morgan Ellis", "doctor@hms.demo", "doctor123", "doctor"),
        ("Priya Nair", "doctor.neuro@hms.demo", "doctor123", "doctor"),
        ("Samuel Chen", "doctor.pediatrics@hms.demo", "doctor123", "doctor"),
        ("Maya Lopez", "doctor.ortho@hms.demo", "doctor123", "doctor"),
        ("Jordan Patel", "admin@hms.demo", "admin123", "admin"),
    ]
    demo_user_ids = {
        email: ensure_demo_user(db, name, email, password, role)
        for name, email, password, role in demo_accounts
    }

    # Rename only untouched first-run fixture names; never overwrite edited profiles.
    for email, old_name, new_name in (
        ("patient@hms.demo", "Avery Patient", "Avery Morgan"),
        ("doctor@hms.demo", "Morgan Doctor", "Morgan Ellis"),
        ("admin@hms.demo", "Jordan Admin", "Jordan Patel"),
    ):
        db.execute(
            "UPDATE users SET name = ? WHERE email = ? AND name = ?",
            (new_name, email, old_name),
        )

    db.execute(
        """INSERT OR IGNORE INTO patients (user_id, phone, date_of_birth, gender, address)
           VALUES (?, ?, ?, ?, ?)""",
        (demo_user_ids["patient@hms.demo"], "555-0101", "1998-06-15", "Prefer not to say", "12 Example Road"),
    )
    db.execute(
        """INSERT OR IGNORE INTO patients (user_id, phone, date_of_birth, gender, address)
           VALUES (?, ?, ?, ?, ?)""",
        (demo_user_ids["patient2@hms.demo"], "555-0142", "1989-11-02", "Female", "48 Willow Lane"),
    )
    db.execute(
        """INSERT OR IGNORE INTO doctors
           (user_id, department_id, specialty, license_number, consultation_fee)
           VALUES (?, ?, ?, ?, ?)""",
        (demo_user_ids["doctor@hms.demo"], department_ids["Cardiology"], "Cardiologist", "HMS-DEMO-001", 75),
    )
    for email, department, specialty, license_number, fee in (
        ("doctor.neuro@hms.demo", "Neurology", "Consultant Neurologist", "HMS-DEMO-002", 90),
        ("doctor.pediatrics@hms.demo", "Pediatrics", "Pediatrician", "HMS-DEMO-003", 65),
        ("doctor.ortho@hms.demo", "Orthopedics", "Orthopedic Surgeon", "HMS-DEMO-004", 85),
    ):
        db.execute(
            """INSERT OR IGNORE INTO doctors
               (user_id, department_id, specialty, license_number, consultation_fee)
               VALUES (?, ?, ?, ?, ?)""",
            (demo_user_ids[email], department_ids[department], specialty, license_number, fee),
        )

    patient_ids = {
        email: db.execute("SELECT id FROM patients WHERE user_id = ?", (user_id,)).fetchone()["id"]
        for email, user_id in demo_user_ids.items()
        if email in ("patient@hms.demo", "patient2@hms.demo")
    }
    doctor_ids = {
        email: db.execute("SELECT id FROM doctors WHERE user_id = ?", (user_id,)).fetchone()["id"]
        for email, user_id in demo_user_ids.items()
        if email.startswith("doctor")
    }

    demo_appointments = [
        ("patient@hms.demo", "doctor@hms.demo", 2, "10:00", "Routine heart health consultation", "Confirmed"),
        ("patient@hms.demo", "doctor@hms.demo", 6, "11:00", "Cardiology follow-up", "Scheduled"),
        ("patient@hms.demo", "doctor@hms.demo", -14, "09:00", "Annual cardiovascular review", "Completed"),
        ("patient2@hms.demo", "doctor.neuro@hms.demo", 4, "09:30", "Migraine assessment", "Confirmed"),
        ("patient2@hms.demo", "doctor.neuro@hms.demo", -21, "14:00", "Neurology follow-up", "Completed"),
        ("patient2@hms.demo", "doctor.ortho@hms.demo", 8, "13:00", "Mobility and joint assessment", "Cancelled"),
        ("patient@hms.demo", "doctor.ortho@hms.demo", 10, "10:30", "Knee mobility consultation", "Scheduled"),
    ]
    for patient_email, doctor_email, days_from_today, appointment_time, reason, status in demo_appointments:
        appointment_id = ensure_demo_appointment(
            db,
            patient_ids[patient_email],
            doctor_ids[doctor_email],
            date.today() + timedelta(days=days_from_today),
            appointment_time,
            reason,
            status,
        )
        if status == "Completed":
            doctor_fee = db.execute(
                "SELECT consultation_fee FROM doctors WHERE id = ?", (doctor_ids[doctor_email],)
            ).fetchone()["consultation_fee"]
            if reason == "Annual cardiovascular review":
                ensure_demo_record(
                    db,
                    patient_ids[patient_email],
                    doctor_ids[doctor_email],
                    appointment_id,
                    "Blood pressure within target range",
                    "Continue current medication as prescribed",
                    "Lifestyle and follow-up plan reviewed",
                )
                db.execute(
                    """INSERT OR IGNORE INTO bills (appointment_id, patient_id, amount, status)
                       VALUES (?, ?, ?, 'Unpaid')""",
                    (appointment_id, patient_ids[patient_email], doctor_fee),
                )
            else:
                ensure_demo_record(
                    db,
                    patient_ids[patient_email],
                    doctor_ids[doctor_email],
                    appointment_id,
                    "Migraine symptoms improving",
                    "Use prescribed medication when needed",
                    "Hydration and symptom diary discussed",
                )
                db.execute(
                    """INSERT OR IGNORE INTO bills
                       (appointment_id, patient_id, amount, status, paid_at)
                       VALUES (?, ?, ?, 'Paid', CURRENT_TIMESTAMP)""",
                    (appointment_id, patient_ids[patient_email], doctor_fee),
                )

    ensure_demo_notification(
        db,
        demo_user_ids["patient@hms.demo"],
        "Your routine heart health consultation is confirmed.",
    )
    ensure_demo_notification(
        db,
        demo_user_ids["patient@hms.demo"],
        "A bill is available for your completed cardiovascular review.",
    )
    ensure_demo_notification(
        db,
        demo_user_ids["patient2@hms.demo"],
        "Your migraine assessment has been confirmed with Dr. Priya Nair.",
    )
    for email in ("doctor@hms.demo", "doctor.neuro@hms.demo", "doctor.pediatrics@hms.demo", "doctor.ortho@hms.demo"):
        ensure_demo_notification(
            db,
            demo_user_ids[email],
            "Demo schedule loaded. Review your assigned appointments in the doctor workspace.",
        )
    db.commit()
    db.close()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login", next=request.path))
        db_user = get_db().execute(
            "SELECT active FROM users WHERE id = ?", (session["user_id"],)
        ).fetchone()
        if not db_user or not db_user["active"]:
            session.clear()
            flash("Your account is inactive. Contact the hospital administrator.", "danger")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def roles_required(*roles):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if session.get("role") not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


@app.before_request
def csrf_protect():
    if request.method == "POST":
        token = session.get("_csrf_token")
        submitted = request.form.get("_csrf_token", "")
        if not token or not secrets.compare_digest(token, submitted):
            abort(400, description="Invalid or missing form security token. Refresh and try again.")


@app.context_processor
def inject_template_values():
    def csrf_token():
        if "_csrf_token" not in session:
            session["_csrf_token"] = secrets.token_urlsafe(32)
        return session["_csrf_token"]
    unread_count = 0
    if session.get("user_id"):
        row = get_db().execute(
            "SELECT COUNT(*) AS count FROM notifications WHERE user_id = ? AND read_at IS NULL",
            (session["user_id"],),
        ).fetchone()
        unread_count = row["count"]
    return {"csrf_token": csrf_token, "unread_count": unread_count, "now_year": datetime.now().year}


def current_patient():
    row = get_db().execute(
        "SELECT id FROM patients WHERE user_id = ?", (session["user_id"],)
    ).fetchone()
    if not row:
        abort(403)
    return row["id"]


def current_doctor():
    row = get_db().execute(
        "SELECT id FROM doctors WHERE user_id = ?", (session["user_id"],)
    ).fetchone()
    if not row:
        abort(403)
    return row["id"]


def appointment_query(where="", params=()):
    return get_db().execute(
        """SELECT a.*, p.id AS patient_id, pu.name AS patient_name,
                  du.name AS doctor_name, d.id AS doctor_id, dep.name AS department
           FROM appointments a
           JOIN patients p ON p.id = a.patient_id
           JOIN users pu ON pu.id = p.user_id
           JOIN doctors d ON d.id = a.doctor_id
           JOIN users du ON du.id = d.user_id
           JOIN departments dep ON dep.id = d.department_id
           """ + where + " ORDER BY a.appointment_date DESC, a.appointment_time DESC",
        params,
    ).fetchall()


@app.route("/")
def home():
    db = get_db()
    departments = db.execute("SELECT * FROM departments ORDER BY name LIMIT 4").fetchall()
    doctors = db.execute(
        """SELECT u.name, d.specialty, dep.name AS department
           FROM doctors d JOIN users u ON u.id = d.user_id
           JOIN departments dep ON dep.id = d.department_id
           WHERE u.active = 1 ORDER BY u.name LIMIT 3"""
    ).fetchall()
    return render_template("home.html", departments=departments, doctors=doctors)


@app.route("/healthz")
def healthcheck():
    get_db().execute("SELECT 1")
    return {"status": "ok"}, 200


@app.route("/about")
def about():
    return render_template("about.html")


@app.route("/departments")
def departments():
    items = get_db().execute(
        """SELECT dep.*, COUNT(d.id) AS doctor_count FROM departments dep
           LEFT JOIN doctors d ON d.department_id = dep.id
           GROUP BY dep.id ORDER BY dep.name"""
    ).fetchall()
    return render_template("departments.html", departments=items)


@app.route("/doctors")
def doctors():
    department_id = request.args.get("department_id", type=int)
    query = """SELECT d.*, u.name, dep.name AS department FROM doctors d
               JOIN users u ON u.id = d.user_id
               JOIN departments dep ON dep.id = d.department_id
               WHERE u.active = 1"""
    params = []
    if department_id:
        query += " AND d.department_id = ?"
        params.append(department_id)
    query += " ORDER BY u.name"
    return render_template(
        "doctors.html",
        doctors=get_db().execute(query, params).fetchall(),
        departments=get_db().execute("SELECT * FROM departments ORDER BY name").fetchall(),
        selected_department=department_id,
    )


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        phone = request.form.get("phone", "").strip()
        if not name or len(name) > 100 or not valid_email(email) or len(email) > 254:
            flash("Enter a valid name and email address.", "danger")
        elif len(password) < 8:
            flash("Password must contain at least 8 characters.", "danger")
        elif password != confirm:
            flash("Passwords do not match.", "danger")
        else:
            db = get_db()
            try:
                cursor = db.execute(
                    "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, 'patient')",
                    (name, email, generate_password_hash(password)),
                )
                db.execute(
                    "INSERT INTO patients (user_id, phone) VALUES (?, ?)",
                    (cursor.lastrowid, phone),
                )
                notify(cursor.lastrowid, "Your patient account has been created successfully.")
                db.commit()
                flash("Registration complete. You can now log in.", "success")
                return redirect(url_for("login"))
            except sqlite3.IntegrityError:
                db.rollback()
                flash("An account with that email already exists.", "danger")
    return render_template("auth/register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = get_db().execute(
            "SELECT * FROM users WHERE email = ?", (email,)
        ).fetchone()
        if not user or not user["active"] or not check_password_hash(user["password_hash"], password):
            flash("Email or password is incorrect.", "danger")
        else:
            session.clear()
            session["user_id"] = user["id"]
            session["name"] = user["name"]
            session["role"] = user["role"]
            target = {"patient": "patient_dashboard", "doctor": "doctor_dashboard", "admin": "admin_dashboard"}
            return redirect(url_for(target[user["role"]]))
    return render_template("auth/login.html")


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("home"))


@app.route("/dashboard")
@login_required
def dashboard():
    target = {"patient": "patient_dashboard", "doctor": "doctor_dashboard", "admin": "admin_dashboard"}
    return redirect(url_for(target[session["role"]]))


@app.route("/patient/dashboard")
@roles_required("patient")
def patient_dashboard():
    patient_id = current_patient()
    db = get_db()
    upcoming = db.execute(
        """SELECT a.*, u.name AS doctor_name, dep.name AS department FROM appointments a
           JOIN doctors d ON d.id = a.doctor_id JOIN users u ON u.id = d.user_id
           JOIN departments dep ON dep.id = d.department_id
           WHERE a.patient_id = ? AND a.appointment_date >= date('now')
             AND a.status != 'Cancelled' ORDER BY a.appointment_date, a.appointment_time LIMIT 5""",
        (patient_id,),
    ).fetchall()
    stats = {
        "appointments": db.execute("SELECT COUNT(*) FROM appointments WHERE patient_id = ?", (patient_id,)).fetchone()[0],
        "records": db.execute("SELECT COUNT(*) FROM medical_records WHERE patient_id = ?", (patient_id,)).fetchone()[0],
        "unpaid": db.execute("SELECT COUNT(*) FROM bills WHERE patient_id = ? AND status = 'Unpaid'", (patient_id,)).fetchone()[0],
    }
    return render_template("dashboard/patient.html", appointments=upcoming, stats=stats)


@app.route("/doctor/dashboard")
@roles_required("doctor")
def doctor_dashboard():
    doctor_id = current_doctor()
    rows = appointment_query("WHERE a.doctor_id = ? AND a.status != 'Cancelled'", (doctor_id,))
    return render_template("dashboard/doctor.html", appointments=rows[:10], total=len(rows))


@app.route("/admin/dashboard")
@roles_required("admin")
def admin_dashboard():
    db = get_db()
    stats = {
        "patients": db.execute("SELECT COUNT(*) FROM patients").fetchone()[0],
        "doctors": db.execute("SELECT COUNT(*) FROM doctors").fetchone()[0],
        "appointments": db.execute("SELECT COUNT(*) FROM appointments").fetchone()[0],
        "departments": db.execute("SELECT COUNT(*) FROM departments").fetchone()[0],
    }
    recent = appointment_query()[:6]
    return render_template("dashboard/admin.html", stats=stats, appointments=recent)


@app.route("/appointments/book", methods=["GET", "POST"])
@roles_required("patient")
def book_appointment():
    db = get_db()
    patient_id = current_patient()
    if request.method == "POST":
        doctor_id = request.form.get("doctor_id", type=int)
        appointment_date = request.form.get("appointment_date", "")
        appointment_time = request.form.get("appointment_time", "")
        reason = request.form.get("reason", "").strip()
        doctor = db.execute(
            "SELECT d.id, d.user_id, u.active FROM doctors d JOIN users u ON u.id = d.user_id WHERE d.id = ?",
            (doctor_id,),
        ).fetchone() if doctor_id else None
        try:
            date_value = date.fromisoformat(appointment_date)
            valid_time = datetime.strptime(appointment_time, "%H:%M")
        except ValueError:
            date_value, valid_time = None, None
        if not doctor or not doctor["active"] or not date_value or date_value < date.today() or not valid_time:
            flash("Choose an available doctor and a valid future date and time.", "danger")
        elif (
            not (8 <= valid_time.hour < 17)
            or valid_time.minute not in (0, 30)
            or (date_value == date.today() and valid_time.time() <= datetime.now().time())
        ):
            flash("Appointments are available from 08:00 to 16:30 in 30-minute slots.", "danger")
        elif len(reason) > 500:
            flash("Appointment notes must be 500 characters or fewer.", "danger")
        else:
            try:
                cursor = db.execute(
                    """INSERT INTO appointments
                       (patient_id, doctor_id, appointment_date, appointment_time, reason)
                       VALUES (?, ?, ?, ?, ?)""",
                    (patient_id, doctor_id, appointment_date, appointment_time, reason),
                )
                notify(doctor["user_id"], "A new appointment request has been booked.")
                notify(session["user_id"], "Your appointment request has been booked.")
                db.commit()
                flash("Appointment booked successfully.", "success")
                return redirect(url_for("appointment_history"))
            except sqlite3.IntegrityError:
                db.rollback()
                flash("That doctor already has an appointment at this time. Select another slot.", "danger")
    return render_template(
        "appointments/book.html",
        doctors=db.execute(
            """SELECT d.id, d.consultation_fee, u.name, d.specialty, dep.name AS department
               FROM doctors d JOIN users u ON u.id = d.user_id
               JOIN departments dep ON dep.id = d.department_id WHERE u.active = 1 ORDER BY u.name"""
        ).fetchall(),
        departments=db.execute("SELECT * FROM departments ORDER BY name").fetchall(),
        min_date=date.today().isoformat(),
    )


@app.route("/appointments")
@roles_required("patient")
def appointment_history():
    rows = appointment_query("WHERE a.patient_id = ?", (current_patient(),))
    return render_template("appointments/history.html", appointments=rows)


@app.route("/doctor/appointments/<int:appointment_id>", methods=["GET", "POST"])
@roles_required("doctor")
def doctor_appointment(appointment_id):
    db = get_db()
    doctor_id = current_doctor()
    appointment = db.execute(
        """SELECT a.*, p.id AS patient_id, pu.name AS patient_name, pu.email AS patient_email,
                  p.phone, p.date_of_birth, d.consultation_fee
           FROM appointments a JOIN patients p ON p.id = a.patient_id
           JOIN users pu ON pu.id = p.user_id JOIN doctors d ON d.id = a.doctor_id
           WHERE a.id = ? AND a.doctor_id = ?""",
        (appointment_id, doctor_id),
    ).fetchone()
    if not appointment:
        abort(404)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "status":
            status = request.form.get("status", "")
            if status not in ("Scheduled", "Confirmed", "Completed", "Cancelled"):
                flash("Select a valid appointment status.", "danger")
            else:
                db.execute("UPDATE appointments SET status = ? WHERE id = ?", (status, appointment_id))
                notify(
                    db.execute("SELECT user_id FROM patients WHERE id = ?", (appointment["patient_id"],)).fetchone()["user_id"],
                    "Your appointment status was updated to " + status + ".",
                )
                if status == "Completed":
                    db.execute(
                        "INSERT OR IGNORE INTO bills (appointment_id, patient_id, amount) VALUES (?, ?, ?)",
                        (appointment_id, appointment["patient_id"], appointment["consultation_fee"]),
                    )
                    notify(
                        db.execute("SELECT user_id FROM patients WHERE id = ?", (appointment["patient_id"],)).fetchone()["user_id"],
                        "A bill is available for your completed consultation.",
                    )
                db.commit()
                flash("Appointment status updated.", "success")
        elif action == "record":
            diagnosis = request.form.get("diagnosis", "").strip()
            prescription = request.form.get("prescription", "").strip()
            treatment = request.form.get("treatment", "").strip()
            if not diagnosis or len(diagnosis) > 2000 or len(prescription) > 2000 or len(treatment) > 2000:
                flash("Diagnosis is required; each record field must be 2,000 characters or fewer.", "danger")
            else:
                db.execute(
                    """INSERT INTO medical_records
                       (patient_id, doctor_id, appointment_id, diagnosis, prescription, treatment)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (appointment["patient_id"], doctor_id, appointment_id, diagnosis, prescription, treatment),
                )
                patient_user_id = db.execute(
                    "SELECT user_id FROM patients WHERE id = ?", (appointment["patient_id"],)
                ).fetchone()["user_id"]
                notify(patient_user_id, "A new medical record is available in your account.")
                db.commit()
                flash("Medical record saved.", "success")
        return redirect(url_for("doctor_appointment", appointment_id=appointment_id))
    history = appointment_query("WHERE a.patient_id = ?", (appointment["patient_id"],))
    records = db.execute(
        "SELECT * FROM medical_records WHERE patient_id = ? ORDER BY created_at DESC",
        (appointment["patient_id"],),
    ).fetchall()
    return render_template("appointments/doctor_detail.html", appointment=appointment, history=history, records=records)


@app.route("/records")
@roles_required("patient")
def medical_records():
    rows = get_db().execute(
        """SELECT mr.*, u.name AS doctor_name, dep.name AS department FROM medical_records mr
           JOIN doctors d ON d.id = mr.doctor_id JOIN users u ON u.id = d.user_id
           JOIN departments dep ON dep.id = d.department_id
           WHERE mr.patient_id = ? ORDER BY mr.created_at DESC""",
        (current_patient(),),
    ).fetchall()
    return render_template("records.html", records=rows)


@app.route("/billing")
@roles_required("patient", "admin")
def billing():
    if session["role"] == "patient":
        where, params = "WHERE b.patient_id = ?", (current_patient(),)
    else:
        where, params = "", ()
    rows = get_db().execute(
        """SELECT b.*, a.appointment_date, pu.name AS patient_name, du.name AS doctor_name
           FROM bills b JOIN appointments a ON a.id = b.appointment_id
           JOIN patients p ON p.id = b.patient_id JOIN users pu ON pu.id = p.user_id
           JOIN doctors d ON d.id = a.doctor_id JOIN users du ON du.id = d.user_id """
        + where + " ORDER BY b.created_at DESC",
        params,
    ).fetchall()
    return render_template("billing.html", bills=rows)


@app.route("/admin/bills/generate", methods=["POST"])
@roles_required("admin")
def generate_bills():
    db = get_db()
    cursor = db.execute(
        """INSERT OR IGNORE INTO bills (appointment_id, patient_id, amount)
           SELECT a.id, a.patient_id, d.consultation_fee
           FROM appointments a JOIN doctors d ON d.id = a.doctor_id
           WHERE a.status = 'Completed'"""
    )
    db.commit()
    flash("{} missing bill(s) generated.".format(cursor.rowcount), "success")
    return redirect(url_for("billing"))


@app.route("/admin/bills/<int:bill_id>/paid", methods=["POST"])
@roles_required("admin")
def mark_bill_paid(bill_id):
    db = get_db()
    cursor = db.execute(
        "UPDATE bills SET status = 'Paid', paid_at = CURRENT_TIMESTAMP WHERE id = ? AND status = 'Unpaid'",
        (bill_id,),
    )
    if not cursor.rowcount:
        abort(404)
    patient_user_id = db.execute(
        "SELECT p.user_id FROM bills b JOIN patients p ON p.id = b.patient_id WHERE b.id = ?",
        (bill_id,),
    ).fetchone()["user_id"]
    notify(patient_user_id, "Your hospital bill has been marked as paid.")
    db.commit()
    flash("Bill marked as paid.", "success")
    return redirect(url_for("billing"))


@app.route("/notifications", methods=["GET", "POST"])
@login_required
def notifications():
    db = get_db()
    if request.method == "POST":
        db.execute(
            "UPDATE notifications SET read_at = CURRENT_TIMESTAMP WHERE user_id = ? AND read_at IS NULL",
            (session["user_id"],),
        )
        db.commit()
        flash("Notifications marked as read.", "success")
        return redirect(url_for("notifications"))
    rows = db.execute(
        "SELECT * FROM notifications WHERE user_id = ? ORDER BY created_at DESC",
        (session["user_id"],),
    ).fetchall()
    return render_template("notifications.html", notifications=rows)


@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    db = get_db()
    user = db.execute("SELECT id, name, email, role FROM users WHERE id = ?", (session["user_id"],)).fetchone()
    patient = db.execute("SELECT * FROM patients WHERE user_id = ?", (session["user_id"],)).fetchone()
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        phone = request.form.get("phone", "").strip()
        address = request.form.get("address", "").strip()
        if not name or len(name) > 100 or len(phone) > 30 or len(address) > 300:
            flash("Check your name, phone and address lengths.", "danger")
        else:
            db.execute("UPDATE users SET name = ? WHERE id = ?", (name, session["user_id"]))
            if patient:
                db.execute(
                    "UPDATE patients SET phone = ?, address = ? WHERE user_id = ?",
                    (phone, address, session["user_id"]),
                )
            db.commit()
            session["name"] = name
            flash("Profile updated.", "success")
            return redirect(url_for("profile"))
    return render_template("profile.html", user=user, patient=patient)


@app.route("/admin/doctors", methods=["GET", "POST"])
@roles_required("admin")
def manage_doctors():
    db = get_db()
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        department_id = request.form.get("department_id", type=int)
        specialty = request.form.get("specialty", "").strip()
        license_number = request.form.get("license_number", "").strip()
        fee = request.form.get("consultation_fee", type=float)
        department_exists = db.execute(
            "SELECT 1 FROM departments WHERE id = ?", (department_id,)
        ).fetchone() if department_id else None
        if (
            not name or len(name) > 100 or not valid_email(email) or len(email) > 254
            or len(password) < 8 or not department_exists or not specialty
            or len(specialty) > 100 or not license_number or len(license_number) > 80
            or fee is None or not math.isfinite(fee) or fee < 0
        ):
            flash("Complete all doctor fields; password must be 8+ characters and fee cannot be negative.", "danger")
        else:
            try:
                cursor = db.execute(
                    "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, 'doctor')",
                    (name, email, generate_password_hash(password)),
                )
                db.execute(
                    """INSERT INTO doctors (user_id, department_id, specialty, license_number, consultation_fee)
                       VALUES (?, ?, ?, ?, ?)""",
                    (cursor.lastrowid, department_id, specialty, license_number, fee),
                )
                db.commit()
                flash("Doctor account created.", "success")
                return redirect(url_for("manage_doctors"))
            except sqlite3.IntegrityError:
                db.rollback()
                flash("Email or license number is already in use, or the department is invalid.", "danger")
    items = db.execute(
        """SELECT d.*, u.name, u.email, u.active, dep.name AS department FROM doctors d
           JOIN users u ON u.id = d.user_id JOIN departments dep ON dep.id = d.department_id
           ORDER BY u.name"""
    ).fetchall()
    return render_template(
        "admin/doctors.html", doctors=items,
        departments=db.execute("SELECT * FROM departments ORDER BY name").fetchall(),
    )


@app.route("/admin/doctors/<int:doctor_id>/update", methods=["POST"])
@roles_required("admin")
def update_doctor(doctor_id):
    db = get_db()
    doctor = db.execute("SELECT * FROM doctors WHERE id = ?", (doctor_id,)).fetchone()
    if not doctor:
        abort(404)
    department_id = request.form.get("department_id", type=int)
    fee = request.form.get("consultation_fee", type=float)
    specialty = request.form.get("specialty", "").strip()
    name = request.form.get("name", "").strip()
    department_exists = db.execute(
        "SELECT 1 FROM departments WHERE id = ?", (department_id,)
    ).fetchone() if department_id else None
    if (
        not department_exists or fee is None or not math.isfinite(fee) or fee < 0
        or not specialty or len(specialty) > 100 or not name or len(name) > 100
    ):
        flash("Enter a valid name, specialty, department and fee.", "danger")
    else:
        db.execute("UPDATE users SET name = ? WHERE id = ?", (name, doctor["user_id"]))
        db.execute(
            "UPDATE doctors SET department_id = ?, specialty = ?, consultation_fee = ? WHERE id = ?",
            (department_id, specialty, fee, doctor_id),
        )
        db.commit()
        flash("Doctor details updated.", "success")
    return redirect(url_for("manage_doctors"))


@app.route("/admin/doctors/<int:doctor_id>/toggle", methods=["POST"])
@roles_required("admin")
def toggle_doctor(doctor_id):
    db = get_db()
    row = db.execute("SELECT user_id FROM doctors WHERE id = ?", (doctor_id,)).fetchone()
    if not row:
        abort(404)
    db.execute("UPDATE users SET active = 1 - active WHERE id = ?", (row["user_id"],))
    db.commit()
    flash("Doctor account status changed.", "success")
    return redirect(url_for("manage_doctors"))


@app.route("/admin/departments", methods=["GET", "POST"])
@roles_required("admin")
def manage_departments():
    db = get_db()
    if request.method == "POST":
        department_id = request.form.get("department_id", type=int)
        name = request.form.get("name", "").strip()
        description = request.form.get("description", "").strip()
        if not name or len(name) > 80 or len(description) > 500:
            flash("Enter a department name (up to 80 characters) and description (up to 500).", "danger")
        else:
            try:
                if department_id:
                    db.execute("UPDATE departments SET name = ?, description = ? WHERE id = ?", (name, description, department_id))
                    flash("Department updated.", "success")
                else:
                    db.execute("INSERT INTO departments (name, description) VALUES (?, ?)", (name, description))
                    flash("Department added.", "success")
                db.commit()
            except sqlite3.IntegrityError:
                db.rollback()
                flash("That department name already exists or it is in use.", "danger")
        return redirect(url_for("manage_departments"))
    rows = db.execute(
        """SELECT dep.*, COUNT(d.id) AS doctor_count FROM departments dep
           LEFT JOIN doctors d ON d.department_id = dep.id GROUP BY dep.id ORDER BY dep.name"""
    ).fetchall()
    return render_template("admin/departments.html", departments=rows)


@app.route("/admin/departments/<int:department_id>/delete", methods=["POST"])
@roles_required("admin")
def delete_department(department_id):
    db = get_db()
    try:
        cursor = db.execute("DELETE FROM departments WHERE id = ?", (department_id,))
        if not cursor.rowcount:
            abort(404)
        db.commit()
        flash("Department deleted.", "success")
    except sqlite3.IntegrityError:
        db.rollback()
        flash("Departments assigned to doctors cannot be deleted.", "danger")
    return redirect(url_for("manage_departments"))


@app.route("/admin/patients", methods=["GET", "POST"])
@roles_required("admin")
def manage_patients():
    db = get_db()
    if request.method == "POST":
        user_id = request.form.get("user_id", type=int)
        row = db.execute("SELECT role FROM users WHERE id = ?", (user_id,)).fetchone() if user_id else None
        if not row or row["role"] != "patient":
            abort(404)
        db.execute("UPDATE users SET active = 1 - active WHERE id = ?", (user_id,))
        db.commit()
        flash("Patient account status changed.", "success")
        return redirect(url_for("manage_patients"))
    patients = db.execute(
        """SELECT p.*, u.id AS user_id, u.name, u.email, u.active FROM patients p
           JOIN users u ON u.id = p.user_id ORDER BY u.name"""
    ).fetchall()
    return render_template("admin/patients.html", patients=patients)


@app.route("/admin/reports")
@roles_required("admin")
def reports():
    db = get_db()
    filters = {
        "department_id": request.args.get("department_id", type=int),
        "doctor_id": request.args.get("doctor_id", type=int),
        "status": request.args.get("status", ""),
        "from_date": request.args.get("from_date", ""),
        "to_date": request.args.get("to_date", ""),
    }
    clauses, params = [], []
    if filters["department_id"]:
        clauses.append("d.department_id = ?")
        params.append(filters["department_id"])
    if filters["doctor_id"]:
        clauses.append("a.doctor_id = ?")
        params.append(filters["doctor_id"])
    if filters["status"] in ("Scheduled", "Confirmed", "Completed", "Cancelled"):
        clauses.append("a.status = ?")
        params.append(filters["status"])
    for key, operator in (("from_date", ">="), ("to_date", "<=")):
        if filters[key]:
            try:
                date.fromisoformat(filters[key])
                clauses.append("a.appointment_date " + operator + " ?")
                params.append(filters[key])
            except ValueError:
                flash("Report dates must be valid calendar dates.", "danger")
                filters[key] = ""
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = appointment_query(where, tuple(params))
    total_billed = sum(
        row["amount"] for row in db.execute(
            """SELECT b.amount FROM bills b
               JOIN appointments a ON a.id = b.appointment_id
               JOIN doctors d ON d.id = a.doctor_id """ + where,
            tuple(params),
        ).fetchall()
    ) if clauses else db.execute("SELECT COALESCE(SUM(amount), 0) FROM bills").fetchone()[0]
    return render_template(
        "admin/reports.html", appointments=rows, filters=filters,
        total_billed=total_billed,
        departments=db.execute("SELECT * FROM departments ORDER BY name").fetchall(),
        doctors=db.execute(
            "SELECT d.id, u.name FROM doctors d JOIN users u ON u.id = d.user_id ORDER BY u.name"
        ).fetchall(),
    )


@app.errorhandler(403)
def forbidden(_error):
    return render_template("error.html", code=403, message="You do not have permission to access this page."), 403


@app.errorhandler(404)
def not_found(_error):
    return render_template("error.html", code=404, message="The page or record you requested could not be found."), 404


with app.app_context():
    init_db()


if __name__ == "__main__":
    app.run(
        host=os.environ.get("HMS_DEV_HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
        debug=os.environ.get("FLASK_DEBUG") == "1",
    )
