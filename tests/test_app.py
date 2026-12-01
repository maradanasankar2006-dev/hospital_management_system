import os
import tempfile
import unittest
from datetime import date, timedelta
from unittest.mock import patch

import app as hms


class HospitalAppTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_database = hms.app.config["DATABASE"]
        hms.app.config.update(TESTING=True, DATABASE=os.path.join(self.temp_dir.name, "test.db"))
        with hms.app.app_context():
            hms.init_db()
        self.client = hms.app.test_client()

    def tearDown(self):
        hms.app.config["DATABASE"] = self.old_database
        self.temp_dir.cleanup()

    def csrf(self):
        self.client.get("/login")
        with self.client.session_transaction() as browser_session:
            return browser_session["_csrf_token"]

    def login(self, email, password):
        return self.client.post(
            "/login",
            data={"_csrf_token": self.csrf(), "email": email, "password": password},
            follow_redirects=True,
        )

    def post(self, path, data=None, follow_redirects=True):
        payload = dict(data or {})
        payload["_csrf_token"] = self.csrf()
        return self.client.post(path, data=payload, follow_redirects=follow_redirects)

    def create_patient(self, name, email):
        with hms.app.app_context():
            db = hms.get_db()
            cursor = db.execute(
                "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, 'patient')",
                (name, email, hms.generate_password_hash("patientpass123")),
            )
            patient = db.execute(
                "INSERT INTO patients (user_id) VALUES (?)", (cursor.lastrowid,)
            )
            db.commit()
            return patient.lastrowid

    def test_registration_creates_patient_and_rejects_duplicate_email(self):
        token = self.csrf()
        response = self.client.post(
            "/register",
            data={
                "_csrf_token": token,
                "name": "New Patient",
                "email": "new@example.com",
                "password": "securepass1",
                "confirm_password": "securepass1",
                "phone": "555-0123",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Registration complete", response.data)
        with hms.app.app_context():
            user = hms.get_db().execute("SELECT role, password_hash FROM users WHERE email = ?", ("new@example.com",)).fetchone()
            self.assertEqual(user["role"], "patient")
            self.assertNotEqual(user["password_hash"], "securepass1")
        response = self.client.post(
            "/register",
            data={
                "_csrf_token": self.csrf(),
                "name": "Duplicate",
                "email": "new@example.com",
                "password": "securepass1",
                "confirm_password": "securepass1",
            },
        )
        self.assertIn(b"already exists", response.data)

    def test_demo_seed_is_complete_and_idempotent(self):
        tables = ("users", "departments", "patients", "doctors", "appointments", "medical_records", "bills", "notifications")
        with hms.app.app_context():
            db = hms.get_db()
            counts_before = {
                table: db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
                for table in tables
            }
            self.assertEqual(counts_before["patients"], 2)
            self.assertEqual(counts_before["doctors"], 4)
            self.assertGreaterEqual(counts_before["appointments"], 6)
            self.assertGreaterEqual(counts_before["medical_records"], 2)
            self.assertGreaterEqual(counts_before["bills"], 2)
            statuses = {
                row["status"] for row in db.execute("SELECT DISTINCT status FROM appointments")
            }
            self.assertEqual(statuses, {"Scheduled", "Confirmed", "Completed", "Cancelled"})
            billing_statuses = {
                row["status"] for row in db.execute("SELECT DISTINCT status FROM bills")
            }
            self.assertEqual(billing_statuses, {"Paid", "Unpaid"})

        with hms.app.app_context():
            hms.init_db()
            db = hms.get_db()
            counts_after = {
                table: db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
                for table in tables
            }
        self.assertEqual(counts_after, counts_before)

    def test_demo_credentials_open_the_correct_role_dashboards(self):
        cases = (
            ("patient@hms.demo", "patient123", b"Patient dashboard"),
            ("patient2@hms.demo", "patient123", b"Patient dashboard"),
            ("doctor@hms.demo", "doctor123", b"Doctor dashboard"),
            ("doctor.neuro@hms.demo", "doctor123", b"Doctor dashboard"),
            ("doctor.pediatrics@hms.demo", "doctor123", b"Doctor dashboard"),
            ("doctor.ortho@hms.demo", "doctor123", b"Doctor dashboard"),
            ("admin@hms.demo", "admin123", b"Admin dashboard"),
        )
        for email, password, expected in cases:
            response = self.login(email, password)
            self.assertIn(expected, response.data)
            self.post("/logout")

    def test_production_mode_bootstraps_an_admin_without_demo_accounts(self):
        production_database = os.path.join(self.temp_dir.name, "production.db")
        previous_database = hms.app.config["DATABASE"]
        hms.app.config["DATABASE"] = production_database
        environment = {
            "HMS_DEMO_MODE": "false",
            "HMS_INITIAL_ADMIN_EMAIL": "bootstrap@example.com",
            "HMS_INITIAL_ADMIN_PASSWORD": "Test-Only-Strong-Password-123!",
            "HMS_INITIAL_ADMIN_NAME": "Bootstrap Admin",
        }
        try:
            with patch.dict(os.environ, environment):
                with hms.app.app_context():
                    hms.init_db()
                with hms.app.app_context():
                    db = hms.get_db()
                    users = db.execute("SELECT email, role FROM users").fetchall()
                    self.assertEqual(len(users), 1)
                    self.assertEqual(users[0]["email"], "bootstrap@example.com")
                    self.assertEqual(users[0]["role"], "admin")
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM patients").fetchone()[0], 0)
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM doctors").fetchone()[0], 0)
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM appointments").fetchone()[0], 0)
                response = self.login("bootstrap@example.com", environment["HMS_INITIAL_ADMIN_PASSWORD"])
                self.assertIn(b"Admin dashboard", response.data)
                self.post("/logout")
                with hms.app.app_context():
                    hms.init_db()
                    self.assertEqual(
                        hms.get_db().execute("SELECT COUNT(*) FROM users").fetchone()[0],
                        1,
                    )
        finally:
            hms.app.config["DATABASE"] = previous_database

    def test_role_boundaries_prevent_patient_from_doctor_pages(self):
        self.login("patient@hms.demo", "patient123")
        response = self.client.get("/doctor/dashboard")
        self.assertEqual(response.status_code, 403)

    def test_patient_booking_and_doctor_completion_create_record_and_bill(self):
        self.login("patient@hms.demo", "patient123")
        with hms.app.app_context():
            doctor_id = hms.get_db().execute("SELECT id FROM doctors").fetchone()["id"]
        response = self.client.post(
            "/appointments/book",
            data={
                "_csrf_token": self.csrf(),
                "doctor_id": str(doctor_id),
                "appointment_date": (date.today() + timedelta(days=4)).isoformat(),
                "appointment_time": "10:30",
                "reason": "Follow-up",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Appointment booked successfully", response.data)
        with hms.app.app_context():
            appointment_id = hms.get_db().execute(
                "SELECT id FROM appointments WHERE reason = ?", ("Follow-up",)
            ).fetchone()["id"]
        self.client.post("/logout", data={"_csrf_token": self.csrf()})
        self.login("doctor@hms.demo", "doctor123")
        response = self.client.post(
            "/doctor/appointments/{}".format(appointment_id),
            data={"_csrf_token": self.csrf(), "action": "status", "status": "Completed"},
            follow_redirects=True,
        )
        self.assertIn(b"Appointment status updated", response.data)
        response = self.client.post(
            "/doctor/appointments/{}".format(appointment_id),
            data={
                "_csrf_token": self.csrf(),
                "action": "record",
                "diagnosis": "Routine follow-up",
                "prescription": "Continue current care plan",
                "treatment": "Reviewed symptoms",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Medical record saved", response.data)
        with hms.app.app_context():
            bill = hms.get_db().execute(
                "SELECT status, amount FROM bills WHERE appointment_id = ?", (appointment_id,)
            ).fetchone()
            self.assertIsNotNone(bill)
            self.assertEqual(bill["status"], "Unpaid")
            self.assertEqual(bill["amount"], 75)
            self.assertEqual(
                hms.get_db().execute(
                    "SELECT diagnosis FROM medical_records WHERE appointment_id = ?", (appointment_id,)
                ).fetchone()["diagnosis"],
                "Routine follow-up",
            )

    def test_post_without_csrf_token_is_rejected(self):
        response = self.client.post("/login", data={"email": "patient@hms.demo", "password": "patient123"})
        self.assertEqual(response.status_code, 400)

    def test_healthcheck_is_public_and_reports_database_readiness(self):
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"status": "ok"})

    def test_role_pages_render_for_each_demo_account(self):
        self.login("patient@hms.demo", "patient123")
        for path in ("/patient/dashboard", "/appointments", "/appointments/book", "/records", "/billing", "/notifications", "/profile"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.client.post("/logout", data={"_csrf_token": self.csrf()})
        self.login("doctor@hms.demo", "doctor123")
        self.assertEqual(self.client.get("/doctor/dashboard").status_code, 200)
        self.client.post("/logout", data={"_csrf_token": self.csrf()})
        self.login("admin@hms.demo", "admin123")
        for path in ("/admin/dashboard", "/admin/doctors", "/admin/patients", "/admin/departments", "/admin/reports", "/billing"):
            self.assertEqual(self.client.get(path).status_code, 200, path)

    def test_fr02_login_rejects_bad_password_and_logout_clears_session(self):
        response = self.login("patient@hms.demo", "incorrect-password")
        self.assertIn(b"Email or password is incorrect", response.data)
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("user_id", browser_session)

        self.login("patient@hms.demo", "patient123")
        with self.client.session_transaction() as browser_session:
            self.assertEqual(browser_session["role"], "patient")
        self.post("/logout")
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("user_id", browser_session)
        self.assertEqual(self.client.get("/patient/dashboard").status_code, 302)

    def test_fr03_booking_persists_and_prevents_double_booking(self):
        self.login("patient@hms.demo", "patient123")
        with hms.app.app_context():
            doctor_id = hms.get_db().execute("SELECT id FROM doctors").fetchone()["id"]
        booking = {
            "doctor_id": str(doctor_id),
            "appointment_date": (date.today() + timedelta(days=8)).isoformat(),
            "appointment_time": "11:30",
            "reason": "New consultation",
        }
        response = self.post("/appointments/book", booking)
        self.assertIn(b"Appointment booked successfully", response.data)
        response = self.post("/appointments/book", booking)
        self.assertIn(b"already has an appointment", response.data)
        with hms.app.app_context():
            count = hms.get_db().execute(
                "SELECT COUNT(*) FROM appointments WHERE appointment_date = ? AND appointment_time = ?",
                (booking["appointment_date"], booking["appointment_time"]),
            ).fetchone()[0]
            self.assertEqual(count, 1)

    def test_fr04_appointment_history_is_patient_scoped_and_tracks_updates(self):
        other_patient_id = self.create_patient("Other Patient", "other@example.com")
        with hms.app.app_context():
            db = hms.get_db()
            doctor_id = db.execute("SELECT id FROM doctors").fetchone()["id"]
            db.execute(
                """INSERT INTO appointments
                   (patient_id, doctor_id, appointment_date, appointment_time, reason)
                   VALUES (?, ?, ?, ?, ?)""",
                (other_patient_id, doctor_id, (date.today() + timedelta(days=9)).isoformat(), "13:00", "Private visit"),
            )
            db.commit()
        self.login("patient@hms.demo", "patient123")
        response = self.client.get("/appointments")
        self.assertIn(b"Routine heart health consultation", response.data)
        self.assertNotIn(b"Private visit", response.data)

        with hms.app.app_context():
            appointment_id = hms.get_db().execute(
                "SELECT id FROM appointments WHERE reason = ?",
                ("Routine heart health consultation",),
            ).fetchone()["id"]
        self.client.post(
            "/logout", data={"_csrf_token": self.csrf()}, follow_redirects=True
        )
        self.login("doctor@hms.demo", "doctor123")
        response = self.post(
            "/doctor/appointments/{}".format(appointment_id),
            {"action": "status", "status": "Cancelled"},
        )
        self.assertIn(b"Appointment status updated", response.data)
        self.client.post("/logout", data={"_csrf_token": self.csrf()})
        self.login("patient@hms.demo", "patient123")
        response = self.client.get("/appointments")
        self.assertIn(b"Cancelled", response.data)

    def test_fr05_records_are_saved_and_only_visible_to_their_patient(self):
        self.login("doctor@hms.demo", "doctor123")
        with hms.app.app_context():
            appointment_id = hms.get_db().execute(
                "SELECT id FROM appointments WHERE reason = ?",
                ("Routine heart health consultation",),
            ).fetchone()["id"]
        response = self.client.get("/doctor/appointments/{}".format(appointment_id))
        self.assertEqual(response.status_code, 200)
        response = self.post(
            "/doctor/appointments/{}".format(appointment_id),
            {
                "action": "record",
                "diagnosis": "Seasonal allergy",
                "prescription": "Antihistamine as directed",
                "treatment": "Follow up if symptoms continue",
            },
        )
        self.assertIn(b"Medical record saved", response.data)
        other_patient_id = self.create_patient("Second Patient", "second@example.com")
        with hms.app.app_context():
            db = hms.get_db()
            doctor_id = db.execute("SELECT id FROM doctors").fetchone()["id"]
            db.execute(
                "INSERT INTO medical_records (patient_id, doctor_id, diagnosis) VALUES (?, ?, ?)",
                (other_patient_id, doctor_id, "Other patient's diagnosis"),
            )
            db.commit()
        self.client.post("/logout", data={"_csrf_token": self.csrf()})
        self.login("patient@hms.demo", "patient123")
        response = self.client.get("/records")
        self.assertIn(b"Seasonal allergy", response.data)
        self.assertIn(b"Antihistamine as directed", response.data)
        self.assertNotIn(b"Other patient&#39;s diagnosis", response.data)

    def test_fr06_status_validation_and_completion_generates_a_bill_once(self):
        self.login("doctor@hms.demo", "doctor123")
        with hms.app.app_context():
            appointment_id = hms.get_db().execute(
                "SELECT id FROM appointments WHERE reason = ?",
                ("Routine heart health consultation",),
            ).fetchone()["id"]
        response = self.post(
            "/doctor/appointments/{}".format(appointment_id),
            {"action": "status", "status": "Not a status"},
        )
        self.assertIn(b"Select a valid appointment status", response.data)
        with hms.app.app_context():
            status = hms.get_db().execute(
                "SELECT status FROM appointments WHERE id = ?", (appointment_id,)
            ).fetchone()["status"]
            self.assertEqual(status, "Confirmed")
        self.post(
            "/doctor/appointments/{}".format(appointment_id),
            {"action": "status", "status": "Completed"},
        )
        self.post(
            "/doctor/appointments/{}".format(appointment_id),
            {"action": "status", "status": "Completed"},
        )
        with hms.app.app_context():
            db = hms.get_db()
            self.assertEqual(
                db.execute("SELECT status FROM appointments WHERE id = ?", (appointment_id,)).fetchone()["status"],
                "Completed",
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM bills WHERE appointment_id = ?", (appointment_id,)).fetchone()[0],
                1,
            )

    def test_fr07_admin_can_generate_and_settle_bill_patient_sees_only_own(self):
        with hms.app.app_context():
            db = hms.get_db()
            appointment_id = db.execute(
                "SELECT id FROM appointments WHERE reason = ?", ("Cardiology follow-up",)
            ).fetchone()["id"]
            db.execute("UPDATE appointments SET status = 'Completed' WHERE id = ?", (appointment_id,))
            db.commit()
        self.login("admin@hms.demo", "admin123")
        response = self.post("/admin/bills/generate")
        self.assertIn(b"1 missing bill(s) generated", response.data)
        self.assertIn(b"$75.00", self.client.get("/billing").data)
        with hms.app.app_context():
            bill_id = hms.get_db().execute(
                "SELECT id FROM bills WHERE appointment_id = ?", (appointment_id,)
            ).fetchone()["id"]
        response = self.post("/admin/bills/{}/paid".format(bill_id))
        self.assertIn(b"Bill marked as paid", response.data)
        self.post("/logout")
        self.login("patient@hms.demo", "patient123")
        response = self.client.get("/billing")
        self.assertIn(b"Paid", response.data)
        with hms.app.app_context():
            paid_notification = hms.get_db().execute(
                """SELECT COUNT(*) FROM notifications n JOIN users u ON u.id = n.user_id
                   WHERE u.email = ? AND n.message LIKE '%marked as paid%'""",
                ("patient@hms.demo",),
            ).fetchone()[0]
            self.assertEqual(paid_notification, 1)

    def test_fr08_notifications_are_user_scoped_and_can_be_marked_read(self):
        with hms.app.app_context():
            db = hms.get_db()
            patient_id = db.execute("SELECT id FROM users WHERE email = ?", ("patient@hms.demo",)).fetchone()["id"]
            doctor_id = db.execute("SELECT id FROM users WHERE email = ?", ("doctor@hms.demo",)).fetchone()["id"]
            db.execute("INSERT INTO notifications (user_id, message) VALUES (?, ?)", (patient_id, "Patient-only update"))
            db.execute("INSERT INTO notifications (user_id, message) VALUES (?, ?)", (doctor_id, "Doctor-only update"))
            db.commit()
            doctor_unread_before = db.execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND read_at IS NULL",
                (doctor_id,),
            ).fetchone()[0]
        self.login("patient@hms.demo", "patient123")
        response = self.client.get("/notifications")
        self.assertIn(b"Patient-only update", response.data)
        self.assertNotIn(b"Doctor-only update", response.data)
        response = self.post("/notifications")
        self.assertIn(b"marked as read", response.data)
        with hms.app.app_context():
            patient_unread = hms.get_db().execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND read_at IS NULL", (patient_id,)
            ).fetchone()[0]
            doctor_unread = hms.get_db().execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND read_at IS NULL", (doctor_id,)
            ).fetchone()[0]
            self.assertEqual(patient_unread, 0)
            self.assertEqual(doctor_unread, doctor_unread_before)

    def test_fr09_admin_manages_departments_doctors_and_patient_accounts(self):
        self.login("admin@hms.demo", "admin123")
        response = self.post(
            "/admin/departments",
            {"name": "Oncology", "description": "Cancer care"},
        )
        self.assertIn(b"Department added", response.data)
        with hms.app.app_context():
            db = hms.get_db()
            department = db.execute("SELECT id FROM departments WHERE name = 'Oncology'").fetchone()
            department_id = department["id"]
        response = self.post(
            "/admin/departments",
            {"department_id": str(department_id), "name": "Cancer Care", "description": "Updated specialty"},
        )
        self.assertIn(b"Department updated", response.data)
        response = self.post(
            "/admin/doctors",
            {
                "name": "Taylor Clinician",
                "email": "taylor@example.com",
                "password": "doctorpass123",
                "department_id": str(department_id),
                "specialty": "Oncologist",
                "license_number": "TEST-ONC-100",
                "consultation_fee": "120",
            },
        )
        self.assertIn(b"Doctor account created", response.data)
        with hms.app.app_context():
            db = hms.get_db()
            doctor_id = db.execute(
                "SELECT id FROM doctors WHERE license_number = 'TEST-ONC-100'"
            ).fetchone()["id"]
            user_id = db.execute(
                "SELECT user_id FROM doctors WHERE id = ?", (doctor_id,)
            ).fetchone()["user_id"]
        response = self.post(
            "/admin/doctors/{}/update".format(doctor_id),
            {
                "name": "Taylor Specialist",
                "department_id": str(department_id),
                "specialty": "Medical Oncology",
                "consultation_fee": "135",
            },
        )
        self.assertIn(b"Doctor details updated", response.data)
        self.post("/admin/doctors/{}/toggle".format(doctor_id))
        self.post("/logout")
        response = self.login("taylor@example.com", "doctorpass123")
        self.assertIn(b"Email or password is incorrect", response.data)
        self.login("admin@hms.demo", "admin123")
        with hms.app.app_context():
            patient_user_id = hms.get_db().execute(
                "SELECT id FROM users WHERE email = 'patient@hms.demo'"
            ).fetchone()["id"]
        self.post("/admin/patients", {"user_id": str(patient_user_id)})
        self.post("/logout")
        response = self.login("patient@hms.demo", "patient123")
        self.assertIn(b"Email or password is incorrect", response.data)
        with hms.app.app_context():
            db = hms.get_db()
            self.assertEqual(
                db.execute("SELECT active FROM users WHERE id = ?", (user_id,)).fetchone()["active"],
                0,
            )
            self.assertEqual(
                db.execute("SELECT active FROM users WHERE id = ?", (patient_user_id,)).fetchone()["active"],
                0,
            )

    def test_fr10_reports_filter_by_department_doctor_status_and_date(self):
        with hms.app.app_context():
            db = hms.get_db()
            appointment = db.execute(
                """SELECT a.id, a.doctor_id, d.department_id FROM appointments a
                   JOIN doctors d ON d.id = a.doctor_id
                   WHERE a.reason = ?""",
                ("Annual cardiovascular review",),
            ).fetchone()
            appointment_date = (date.today() + timedelta(days=2)).isoformat()
            db.execute(
                "UPDATE appointments SET appointment_date = ?, status = 'Completed' WHERE id = ?",
                (appointment_date, appointment["id"]),
            )
            db.commit()
            department_id = appointment["department_id"]
            doctor_id = appointment["doctor_id"]
        self.login("admin@hms.demo", "admin123")
        queries = (
            ("?department_id={}".format(department_id), b"$75.00 billed"),
            ("?doctor_id={}".format(doctor_id), b"$75.00 billed"),
            ("?status=Completed", b"$165.00 billed"),
            ("?from_date={}&to_date={}".format(appointment_date, appointment_date), b"$75.00 billed"),
            (
                "?department_id={}&doctor_id={}&status=Completed&from_date={}&to_date={}".format(
                    department_id, doctor_id, appointment_date, appointment_date
                ),
                b"$75.00 billed",
            ),
        )
        for query, expected_total in queries:
            response = self.client.get("/admin/reports" + query)
            self.assertEqual(response.status_code, 200, query)
            self.assertIn(expected_total, response.data, query)
            self.assertIn(b"Completed", response.data, query)
        response = self.client.get("/admin/reports?department_id=999999")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"0", response.data)


if __name__ == "__main__":
    unittest.main()
