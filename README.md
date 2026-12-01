# Sankar Hospital Management System

A Flask and SQLite hospital management application for a university project demonstration. It includes patient, doctor and administrator portals, appointment workflows, medical records, billing, notifications and reports.

For deployment to Render, see [DEPLOYMENT_GUIDE.md](./DEPLOYMENT_GUIDE.md). Production deployment disables the public local demo accounts and uses a private, environment-configured administrator bootstrap.

## Requirements

- Python 3.10 or newer
- VS Code (recommended) or another editor
- Internet access for the Bootstrap 5 and Bootstrap Icons CDN assets

## Install and run in VS Code

1. Open this project folder in VS Code.
2. Open **Terminal → New Terminal** and create a virtual environment:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

   If PowerShell blocks activation, use the Python executable directly in the next steps: `.venv\Scripts\python.exe`.

3. Install Flask:

   ```powershell
   python -m pip install -r requirements.txt
   ```

4. Start the website:

   ```powershell
   python app.py
   ```

5. Open **http://127.0.0.1:5000** in a browser. Keep the terminal running while you demonstrate the site; press `Ctrl+C` to stop it.

The app creates `database.db`, creates missing tables and inserts any missing demonstration data automatically at startup. Existing records are preserved; demo users, appointments, medical records, bills and notifications are added only when missing. Database initialization is safe to run again.

To try a separate fresh demo database without replacing `database.db`, open another PowerShell terminal and run:

```powershell
$env:HMS_DATABASE = "hms-demo-fresh.db"
python app.py
```

Set a stable session secret before longer demos. Without `HMS_SECRET_KEY`, the app generates a temporary secret each time it starts, so active logins expire on restart:

```powershell
$env:HMS_SECRET_KEY = "use-a-long-random-value-for-your-demo"
python app.py
```

`HMS_DATABASE` and `HMS_SECRET_KEY` only apply to the terminal where they are set. Set `HMS_COOKIE_SECURE=1` only when running behind HTTPS. `FLASK_DEBUG=1` is for local development only.

## Demo login credentials

| Role | Demo account | Password |
|---|---|---|
| Patient | `patient@hms.demo` | `patient123` |
| Patient | `patient2@hms.demo` | `patient123` |
| Doctor — Cardiology | `doctor@hms.demo` | `doctor123` |
| Doctor — Neurology | `doctor.neuro@hms.demo` | `doctor123` |
| Doctor — Pediatrics | `doctor.pediatrics@hms.demo` | `doctor123` |
| Doctor — Orthopedics | `doctor.ortho@hms.demo` | `doctor123` |
| Administrator | `admin@hms.demo` | `admin123` |

These are public classroom demonstration credentials, not private accounts. Do not use them in a public deployment or with real patient information.

## Sample data

The seeded database contains four departments, two patients, four doctors, upcoming and completed appointments, and appointments in all four statuses. It also includes example diagnoses, prescriptions, treatment notes, paid and unpaid consultation bills, and appointment/billing notifications.

Names and health details in the sample records are fictional and for demonstration only. Dashboard totals are queried from SQLite, not hard-coded.

## Suggested demonstration walkthrough

### Patient portal

1. Sign in as `patient@hms.demo`.
2. Review the dashboard, upcoming appointments and notifications.
3. Open **Appointments** to show upcoming, completed and cancelled visits.
4. Open **Medical records** and **Billing** to show a sample diagnosis, prescription and consultation bill.
5. Select **Book appointment**, choose a doctor, future date and available time, and submit a new request.
6. Sign out and sign in as `patient2@hms.demo` to demonstrate separate patient accounts.

### Doctor portal

1. Sign in as `doctor@hms.demo`.
2. Review assigned appointments and open one to view the patient visit.
3. Change a scheduled appointment to **Confirmed** or **Completed**. Completion creates the consultation bill.
4. Add a diagnosis, prescription and treatment remarks; sign in as the patient to review the resulting record and notification.
5. Sign in as `doctor.neuro@hms.demo` to see a different doctor schedule.

### Administrator portal

1. Sign in as `admin@hms.demo`.
2. Review live patient, doctor, appointment and department totals.
3. Visit **Doctors**, **Patients** and **Departments** to add/update accounts and hospital services.
4. Open **Billing** to review bills, mark an unpaid bill paid, or generate any missing bills for completed appointments.
5. Open **Reports** and filter appointments by department, doctor, status and date range.

## Tests

From the project directory, run:

```powershell
python -m unittest discover -s tests -v
```

The integration suite uses a temporary SQLite database. It covers the FR01–FR10 workflows, role access, demo account initialization and repeatable seeding without changing the project's `database.db`.

## Project structure

```text
app.py                  Flask routes, database schema and seed data
database.db             Local SQLite demonstration database
templates/              Reusable Jinja templates and role dashboards
static/css/style.css    Responsive application styling
static/js/app.js        Shared form interaction
tests/test_app.py       SQLite-backed integration tests
requirements.txt        Python dependencies
```

## Important

This is an educational example, not a production clinical records system. A real deployment would require a security/privacy review, HTTPS, managed secrets, audit logging, backups, operational monitoring and appropriate healthcare compliance controls.
