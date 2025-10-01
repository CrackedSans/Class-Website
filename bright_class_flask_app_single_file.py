# BrightClass: single-file Flask app with SQLite, rotating moderator code, and colorful dashboard UI
# Run with:  python app.py
# Requires: Flask (pip install flask), itsdangerous (bundled), sqlite3 (stdlib)
# Optional: python-dateutil (for robust parsing); but we keep stdlib

from __future__ import annotations
import os, sqlite3, hmac, hashlib, time, datetime as dt
from flask import Flask, g, request, redirect, url_for, session, render_template_string, flash

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('BRIGHTCLASS_SECRET', 'dev-secret-change-me')
app.config['DB_PATH'] = os.environ.get('BRIGHTCLASS_DB', 'brightclass.db')

# --- Auth constants ---
ADMIN_PASSWORD = "QWERTYASDFGHZXCVBN123456"  # Fixed per spec
MODERATOR_SECRET = os.environ.get('BRIGHTCLASS_MOD_SECRET', 'rotate-this-secret')  # used to compute rotating codes
MOD_STEP_SECONDS = 900  # 15 minutes

# --- Utility: DB connection ---

def get_db():
    if 'db' not in g:
        g.db = sqlite3.connect(app.config['DB_PATH'])
        g.db.row_factory = sqlite3.Row
    return g.db

@app.teardown_appcontext
def close_db(exc):
    db = g.pop('db', None)
    if db is not None:
        db.close()

# --- DB init with sample data ---

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS announcements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    tags TEXT,
    date TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    subject TEXT NOT NULL,
    due_date TEXT NOT NULL,
    status TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schedule (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,           -- Mon, Tue, Wed, Thu, Fri
    period TEXT NOT NULL,        -- e.g., 1, 2, 3, 4, etc.
    subject TEXT NOT NULL,
    room TEXT NOT NULL,
    start_time TEXT,
    end_time TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    date TEXT NOT NULL,
    description TEXT
);

CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    team TEXT NOT NULL,
    blurb TEXT
);
"""

SAMPLE_SQL = """
INSERT INTO announcements(title, body, tags, date) VALUES
('Welcome to BrightClass!','We\'re excited to kick off the term. Check Assignments for your first tasks.','welcome, general', date('now')),
('Field Trip Friday','Bring signed permission forms by Thursday.','events, trip', date('now','+1 day'));

INSERT INTO assignments(title,subject,due_date,status) VALUES
('Reading Log Week 1','ELA', date('now','+2 day'),'Assigned'),
('Algebra Practice Set A','Math', date('now','+3 day'),'Assigned'),
('Science: Lab Safety Quiz','Science', date('now','+4 day'),'Assigned'),
('History Timeline','Social Studies', date('now','+6 day'),'Assigned');

INSERT INTO schedule(day,period,subject,room,start_time,end_time) VALUES
('Mon','1','ELA','201','09:00','09:40'),
('Mon','2','Math','201','09:45','10:25'),
('Mon','3','Science','Lab A','10:35','11:15'),
('Mon','4','Gym','Gym','11:20','12:00'),
('Tue','1','Math','201','09:00','09:40'),
('Tue','2','ELA','201','09:45','10:25'),
('Tue','3','Art','Art','10:35','11:15'),
('Tue','4','Science','Lab A','11:20','12:00');

INSERT INTO events(title,date,description) VALUES
('Parent-Teacher Night', date('now','+7 day'),'Evening event 6–8 PM'),
('Coding Club Kickoff', date('now','+10 day'),'After school in Lab A');

INSERT INTO projects(title,team,blurb) VALUES
('Solar Oven','Team Phoenix','Designing a pizza-warming solar cooker'),
('Water Quality Tracker','Mia & Zach','IoT sensor + data viz'),
('Poetry Zine','Ava, Liam, Noor','Curated poems and art');
"""

def init_db():
    db = get_db()
    db.executescript(SCHEMA_SQL)
    # seed only if empty
    cur = db.execute('SELECT COUNT(*) as c FROM announcements')
    if cur.fetchone()['c'] == 0:
        # Seed data using parameterized inserts to avoid SQL escaping issues
        db.executemany(
            'INSERT INTO announcements(title, body, tags, date) VALUES (?,?,?,date("now"))',
            [
                ("Welcome to BrightClass!", "We're excited to kick off the term. Check Assignments for your first tasks.", "welcome, general",),
                ("Field Trip Friday", "Bring signed permission forms by Thursday.", "events, trip",),
            ]
        )
        db.executemany(
            'INSERT INTO assignments(title,subject,due_date,status) VALUES (?,?,date(?),?)',
            [
                ("Reading Log Week 1","ELA", (dt.date.today()+dt.timedelta(days=2)).isoformat(), "Assigned"),
                ("Algebra Practice Set A","Math", (dt.date.today()+dt.timedelta(days=3)).isoformat(), "Assigned"),
                ("Science: Lab Safety Quiz","Science", (dt.date.today()+dt.timedelta(days=4)).isoformat(), "Assigned"),
                ("History Timeline","Social Studies", (dt.date.today()+dt.timedelta(days=6)).isoformat(), "Assigned"),
            ]
        )
        db.executemany(
            'INSERT INTO schedule(day,period,subject,room,start_time,end_time) VALUES (?,?,?,?,?,?)',
            [
                ("Mon","1","ELA","201","09:00","09:40"),
                ("Mon","2","Math","201","09:45","10:25"),
                ("Mon","3","Science","Lab A","10:35","11:15"),
                ("Mon","4","Gym","Gym","11:20","12:00"),
                ("Tue","1","Math","201","09:00","09:40"),
                ("Tue","2","ELA","201","09:45","10:25"),
                ("Tue","3","Art","Art","10:35","11:15"),
                ("Tue","4","Science","Lab A","11:20","12:00"),
            ]
        )
        db.executemany(
            'INSERT INTO events(title,date,description) VALUES (?,?,?)',
            [
                ("Parent-Teacher Night", (dt.date.today()+dt.timedelta(days=7)).isoformat(), "Evening event 6–8 PM"),
                ("Coding Club Kickoff", (dt.date.today()+dt.timedelta(days=10)).isoformat(), "After school in Lab A"),
            ]
        )
        db.executemany(
            'INSERT INTO projects(title,team,blurb) VALUES (?,?,?)',
            [
                ("Solar Oven","Team Phoenix","Designing a pizza-warming solar cooker"),
                ("Water Quality Tracker","Mia & Zach","IoT sensor + data viz"),
                ("Poetry Zine","Ava, Liam, Noor","Curated poems and art"),
            ]
        )
        db.commit()

# Flask 3.x: initialize at startup
with app.app_context():
    init_db()

# --- Auth helpers ---

def current_role():
    return session.get('role')  # None, 'admin', 'moderator'

def require_role(role):
    def decorator(fn):
        def wrapper(*args, **kwargs):
            if session.get('role') != role:
                flash('Access denied. Please log in as {}.'.format(role.capitalize()), 'danger')
                return redirect(url_for('login'))
            return fn(*args, **kwargs)
        wrapper.__name__ = fn.__name__
        return wrapper
    return decorator

# Rotating 6-digit code that changes every 15 minutes

def moderator_code_for_epoch(epoch: int | None = None) -> str:
    if epoch is None:
        epoch = int(time.time())
    slice_id = epoch // MOD_STEP_SECONDS
    digest = hmac.new(MODERATOR_SECRET.encode(), str(slice_id).encode(), hashlib.sha256).digest()
    code_int = int.from_bytes(digest, 'big') % 1000000
    return f"{code_int:06d}"

# --- Templates ---

BASE = """
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>BrightClass</title>
  <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Poppins:wght@400;600;800&display=swap" rel="stylesheet">
  <style>
    body { font-family: 'Poppins', sans-serif; background: linear-gradient(135deg,#fdfbfb 0%,#ebedee 100%);} 
    .brand-gradient { background: linear-gradient(135deg, #7b2ff7, #f107a3); -webkit-background-clip: text; -webkit-text-fill-color: transparent; }
    .tile { border: 0; border-radius: 1.25rem; box-shadow: 0 10px 24px rgba(0,0,0,.08); }
    .tile.gradient-1{ background: linear-gradient(135deg,#a18cd1 0%,#fbc2eb 100%); }
    .tile.gradient-2{ background: linear-gradient(135deg,#f6d365 0%,#fda085 100%); }
    .tile.gradient-3{ background: linear-gradient(135deg,#84fab0 0%,#8fd3f4 100%); }
    .tile.gradient-4{ background: linear-gradient(135deg,#89f7fe 0%,#66a6ff 100%); }
    .tile h5, .tile h4, .tile p { color: #111; }
    .card.rounded-24{ border-radius: 1.25rem; }
    .navbar{ backdrop-filter: saturate(180%) blur(8px); }
    .nav-gradient { background: linear-gradient(90deg,#7b2ff7,#f107a3,#ff6a00); }
    .badge-tag{ background: rgba(0,0,0,.08); color:#333; border-radius:999px; }
    .table thead th{ background:#f7f7fb; font-weight:600; }
    .pill{ border-radius:999px; padding:.25rem .6rem; font-weight:600; }
    .status-Assigned{ background:#e9f2ff; color:#1a56db; }
    .status-Done{ background:#e8f5e9; color:#2e7d32; }
    .status-Late{ background:#ffebee; color:#c62828; }
    footer{ color:#777; }
  </style>
</head>
<body>
<nav class="navbar navbar-expand-lg nav-gradient navbar-dark">
  <div class="container-fluid">
    <a class="navbar-brand fw-bold" href="{{ url_for('home') }}">BrightClass</a>
    <button class="navbar-toggler" type="button" data-bs-toggle="collapse" data-bs-target="#nav" aria-controls="nav" aria-expanded="false" aria-label="Toggle navigation">
      <span class="navbar-toggler-icon"></span>
    </button>
    <div class="collapse navbar-collapse" id="nav">
      <ul class="navbar-nav me-auto mb-2 mb-lg-0">
        {% for name, endpoint in nav %}
          <li class="nav-item"><a class="nav-link {% if request.endpoint==endpoint %}active{% endif %}" href="{{ url_for(endpoint) }}">{{ name }}</a></li>
        {% endfor %}
      </ul>
      <div class="d-flex gap-2">
        {% if role %}
          <span class="badge bg-light text-dark">{{ role|capitalize }}</span>
          <a class="btn btn-outline-light btn-sm" href="{{ url_for('logout') }}">Logout</a>
        {% else %}
          <a class="btn btn-light btn-sm" href="{{ url_for('login') }}">Login</a>
        {% endif %}
      </div>
    </div>
  </div>
</nav>
<div class="container my-4">
  {% with messages = get_flashed_messages(with_categories=true) %}
    {% if messages %}
      {% for cat, msg in messages %}
        <div class="alert alert-{{ 'warning' if cat=='danger' else cat }} rounded-24" role="alert">{{ msg }}</div>
      {% endfor %}
    {% endif %}
  {% endwith %}
  {{ content|safe }}
</div>
<footer class="text-center py-4">© {{ now.year }} BrightClass</footer>
<script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js"></script>
</body>
</html>
"""

# --- Routes ---

def base_context():
    nav = [
        ("Home", 'home'),
        ("Announcements", 'announcements'),
        ("Assignments", 'assignments'),
        ("Projects", 'projects'),
        ("Schedule", 'schedule'),
        ("About", 'about'),
        ("Admin", 'admin'),
        ("Moderator", 'moderator'),
    ]
    return dict(nav=nav, role=current_role(), now=dt.datetime.now())

# Helper to render content templates so Jinja inside page bodies is evaluated
from typing import Any

def render_page(content_template: str, **ctx: Any):
    # Merge base context so 'now', 'nav', and 'role' are available everywhere
    base = base_context()
    # First render the inner content with full context (so Jinja inside bodies evaluates)
    inner = render_template_string(content_template, **base, **ctx)
    # Then render the BASE layout with the same base context
    return render_template_string(BASE, content=inner, **base)

@app.route('/')
def home():
    db = get_db()
    latest = db.execute('SELECT * FROM announcements ORDER BY date(date) DESC, id DESC LIMIT 1').fetchone()
    today = dt.date.today().isoformat()
    upcoming_assign = db.execute('SELECT * FROM assignments WHERE date(due_date) >= date(?) ORDER BY date(due_date) ASC LIMIT 4', (today,)).fetchall()
    weekday = dt.datetime.today().strftime('%a')  # Mon/Tue...
    todays_sched = db.execute('SELECT * FROM schedule WHERE day = ? ORDER BY period', (weekday,)).fetchall()
    upcoming_events = db.execute('SELECT * FROM events WHERE date(date) >= date(?) ORDER BY date(date) ASC LIMIT 4', (today,)).fetchall()

    return render_page("""
    <div class="row g-4">
      <div class="col-12 col-lg-6">
        <div class="p-4 tile gradient-1">
          <h4 class="fw-bold">Latest Announcement</h4>
          {% if latest %}
            <h5 class="mt-2">{{ latest['title'] }}</h5>
            <p class="mb-1">{{ latest['body'] }}</p>
            <div class="d-flex gap-2 flex-wrap">
              {% for t in (latest['tags'] or '').split(',') if t.strip() %}
                <span class="badge badge-tag">{{ t.strip() }}</span>
              {% endfor %}
            </div>
            <small class="text-muted">{{ latest['date'] }}</small>
          {% else %}
            <p>No announcements yet.</p>
          {% endif %}
        </div>
      </div>
      <div class="col-12 col-lg-6">
        <div class="p-4 tile gradient-2">
          <h4 class="fw-bold">Today\'s Schedule ({{ weekday }})</h4>
          {% if todays_sched %}
            <ul class="list-unstyled mb-0 mt-2">
              {% for s in todays_sched %}
                <li class="mb-2"><strong>Period {{ s['period'] }}</strong> • {{ s['subject'] }} — Room {{ s['room'] }} <small class="text-muted">{{ s['start_time'] }}–{{ s['end_time'] }}</small></li>
              {% endfor %}
            </ul>
          {% else %}
            <p>No periods scheduled today.</p>
          {% endif %}
        </div>
      </div>
      <div class="col-12 col-lg-6">
        <div class="p-4 tile gradient-3">
          <h4 class="fw-bold mb-3">Upcoming Assignments</h4>
          {% if upcoming_assign %}
            {% for a in upcoming_assign %}
              <div class="d-flex justify-content-between align-items-center bg-white rounded-24 p-3 mb-2">
                <div><strong>{{ a['title'] }}</strong><div class="small text-muted">{{ a['subject'] }}</div></div>
                <div class="text-end">
                  <div class="small">Due {{ a['due_date'] }}</div>
                  <span class="pill status-{{ a['status'] }}">{{ a['status'] }}</span>
                </div>
              </div>
            {% endfor %}
          {% else %}<p>No upcoming assignments.</p>{% endif %}
        </div>
      </div>
      <div class="col-12 col-lg-6">
        <div class="p-4 tile gradient-4">
          <h4 class="fw-bold mb-3">Upcoming Events</h4>
          {% if upcoming_events %}
            {% for e in upcoming_events %}
              <div class="bg-white rounded-24 p-3 mb-2">
                <strong>{{ e['title'] }}</strong>
                <div class="small">{{ e['date'] }}</div>
                <div class="text-muted small">{{ e['description'] }}</div>
              </div>
            {% endfor %}
          {% else %}<p>No upcoming events.</p>{% endif %}
        </div>
      </div>
    </div>
    """, weekday=weekday, latest=latest, todays_sched=todays_sched, upcoming_assign=upcoming_assign, upcoming_events=upcoming_events, )

@app.route('/announcements')
def announcements():
    rows = get_db().execute('SELECT * FROM announcements ORDER BY date(date) DESC, id DESC').fetchall()
    return render_page("""
    <h2 class="fw-bold brand-gradient">Announcements</h2>
    <div class="row g-3 mt-2">
      {% for r in rows %}
        <div class="col-12 col-md-6">
          <div class="card rounded-24 p-3">
            <h5 class="fw-bold">{{ r['title'] }}</h5>
            <div class="small text-muted">{{ r['date'] }}</div>
            <p class="mt-2">{{ r['body'] }}</p>
            <div class="d-flex gap-2 flex-wrap">
              {% for t in (r['tags'] or '').split(',') if t.strip() %}
                <span class="badge badge-tag">{{ t.strip() }}</span>
              {% endfor %}
            </div>
          </div>
        </div>
      {% else %}
        <p>No announcements yet.</p>
      {% endfor %}
    </div>
    """, rows=rows, )

@app.route('/assignments')
def assignments():
    rows = get_db().execute('SELECT * FROM assignments ORDER BY date(due_date) ASC').fetchall()
    return render_page("""
    <h2 class="fw-bold brand-gradient">Assignments</h2>
    <div class="card rounded-24 p-3 mt-2">
      <div class="table-responsive">
        <table class="table align-middle mb-0">
          <thead>
            <tr><th>Title</th><th>Subject</th><th>Due Date</th><th>Status</th></tr>
          </thead>
          <tbody>
          {% for a in rows %}
            <tr>
              <td>{{ a['title'] }}</td>
              <td>{{ a['subject'] }}</td>
              <td>{{ a['due_date'] }}</td>
              <td><span class="pill status-{{ a['status'] }}">{{ a['status'] }}</span></td>
            </tr>
          {% else %}
            <tr><td colspan="4" class="text-center">No assignments yet.</td></tr>
          {% endfor %}
          </tbody>
        </table>
      </div>
    </div>
    """, rows=rows, )

@app.route('/projects')
def projects():
    rows = get_db().execute('SELECT * FROM projects ORDER BY id DESC').fetchall()
    return render_page("""
    <h2 class="fw-bold brand-gradient">Projects</h2>
    <div class="row g-3 mt-2">
      {% for p in rows %}
        <div class="col-12 col-md-6 col-lg-4">
          <div class="card rounded-24 p-3 h-100">
            <h5 class="fw-bold">{{ p['title'] }}</h5>
            <div class="small text-muted">{{ p['team'] }}</div>
            <p class="mt-2 mb-0">{{ p['blurb'] }}</p>
          </div>
        </div>
      {% else %}
        <p>No projects yet.</p>
      {% endfor %}
    </div>
    """, rows=rows, )

@app.route('/schedule')
def schedule():
    db = get_db()
    days = ['Mon','Tue','Wed','Thu','Fri']
    data = {d: db.execute('SELECT * FROM schedule WHERE day=? ORDER BY period', (d,)).fetchall() for d in days}
    return render_page("""
    <h2 class="fw-bold brand-gradient">Weekly Timetable</h2>
    <div class="row g-3 mt-2">
      {% for d, items in data.items() %}
        <div class="col-12 col-md-6 col-lg-4">
          <div class="card rounded-24 p-3">
            <h5 class="fw-bold">{{ d }}</h5>
            <ul class="list-unstyled mb-0 mt-2">
              {% for s in items %}
                <li class="mb-2"><strong>Period {{ s['period'] }}</strong> • {{ s['subject'] }} — {{ s['room'] }} <small class="text-muted">{{ s['start_time'] }}–{{ s['end_time'] }}</small></li>
              {% else %}
                <li class="text-muted">No entries.</li>
              {% endfor %}
            </ul>
          </div>
        </div>
      {% endfor %}
    </div>
    """, data=data, )

@app.route('/about')
def about():
    return render_page("""
    <div class="row g-4">
      <div class="col-12 col-lg-8">
        <div class="card rounded-24 p-4">
          <h2 class="fw-bold brand-gradient">About This Class</h2>
          <p>Welcome to our bright, modern class portal. Here you\'ll find announcements, assignments, projects, schedules, and events—all in one place.</p>
          <h5 class="mt-3">Policies</h5>
          <ul>
            <li>Be kind. Be curious. Be on time.</li>
            <li>Late work policy: communicate early for extensions.</li>
            <li>Academic honesty is expected in all work.</li>
          </ul>
          <h5 class=\"mt-3\">Teacher Contacts</h5>
          <ul>
            <li>Mr. Butler — butler@example.edu</li>
          </ul>
        </div>
      </div>
      <div class="col-12 col-lg-4">
        <div class="tile gradient-4 p-4 h-100">
          <h4 class="fw-bold">Quick Links</h4>
          <ul class="mt-2">
            <li><a class="text-dark" href="{{ url_for('announcements') }}">All Announcements</a></li>
            <li><a class="text-dark" href="{{ url_for('assignments') }}">Assignments Table</a></li>
            <li><a class="text-dark" href="{{ url_for('projects') }}">Project Gallery</a></li>
            <li><a class="text-dark" href="{{ url_for('schedule') }}">Weekly Timetable</a></li>
          </ul>
        </div>
      </div>
    </div>
    """, )

# --- Auth & Roles ---

@app.route('/login', methods=['GET','POST'])
def login():
    if request.method == 'POST':
        role = request.form.get('role')
        if role == 'admin':
            pwd = request.form.get('password','')
            if pwd == ADMIN_PASSWORD:
                session['role'] = 'admin'
                flash('Logged in as Admin', 'success')
                return redirect(url_for('admin'))
            else:
                flash('Invalid admin password', 'danger')
        elif role == 'moderator':
            code = request.form.get('code','').strip()
            valid = moderator_code_for_epoch()
            # also accept previous window to avoid race at boundary
            prev = moderator_code_for_epoch(int(time.time()) - MOD_STEP_SECONDS)
            if code in (valid, prev):
                session['role'] = 'moderator'
                flash('Logged in as Moderator', 'success')
                return redirect(url_for('moderator'))
            else:
                flash('Invalid or expired moderator code', 'danger')
        else:
            flash('Choose a role and provide credentials.', 'warning')
    return render_page("""
    <div class="row g-4">
      <div class="col-12 col-lg-6">
        <div class="card rounded-24 p-4">
          <h4 class="fw-bold">Admin Login</h4>
          <form method="post" class="mt-2">
            <input type="hidden" name="role" value="admin" />
            <div class="mb-3"><label class="form-label">Password</label>
              <input type="password" name="password" class="form-control" required></div>
            <button class="btn btn-primary">Login as Admin</button>
          </form>
        </div>
      </div>
      <div class="col-12 col-lg-6">
        <div class="card rounded-24 p-4">
          <h4 class="fw-bold">Moderator Login</h4>
          <form method="post" class="mt-2">
            <input type="hidden" name="role" value="moderator" />
            <div class="mb-3"><label class="form-label">Current 6-digit Code</label>
              <input type="text" name="code" pattern="\\d{6}" maxlength="6" class="form-control" placeholder="000000" required></div>
            <button class="btn btn-success">Login as Moderator</button>
            <div class="form-text">Ask an Admin for the current code. Changes every 15 minutes.</div>
          </form>
        </div>
      </div>
    </div>
    """, )

@app.route('/logout')
def logout():
    session.clear()
    flash('Logged out.', 'info')
    return redirect(url_for('home'))

# --- Admin Panel ---

@app.route('/admin')
@require_role('admin')
def admin():
    db = get_db()
    anns = db.execute('SELECT * FROM announcements ORDER BY date(date) DESC, id DESC').fetchall()
    assigns = db.execute('SELECT * FROM assignments ORDER BY date(due_date) ASC').fetchall()
    evs = db.execute('SELECT * FROM events ORDER BY date(date) ASC').fetchall()
    code = moderator_code_for_epoch()
    # countdown seconds remaining
    rem = MOD_STEP_SECONDS - (int(time.time()) % MOD_STEP_SECONDS)
    return render_page("""
    <h2 class="fw-bold brand-gradient">Admin Panel</h2>
    <div class="my-2 d-flex flex-wrap gap-2">
      <a class="btn btn-outline-primary btn-sm" href="{{ url_for('admin_assignments') }}">Manage Assignments</a>
      <a class="btn btn-outline-primary btn-sm" href="{{ url_for('admin_projects') }}">Manage Projects</a>
      <a class="btn btn-outline-primary btn-sm" href="{{ url_for('admin_schedule') }}">Manage Schedule</a>
    </div>
    <div class="row g-4 mt-1">
      <div class="col-12 col-lg-4">
        <div class="tile gradient-1 p-4 h-100">
          <h5 class="fw-bold">Moderator Code</h5>
          <div class="display-6 fw-bold">{{ code }}</div>
          <div>Renews in <strong>{{ rem }}</strong> sec</div>
        </div>
      </div>
      <div class="col-12 col-lg-8">
        <div class="card rounded-24 p-4 h-100">
          <h5 class="fw-bold">Add Announcement</h5>
          <form class="row g-2" method="post" action="{{ url_for('admin_add_announcement') }}">
            <div class="col-12 col-md-6"><input name="title" class="form-control" placeholder="Title" required></div>
            <div class="col-12"><textarea name="body" class="form-control" placeholder="Body" required></textarea></div>
            <div class="col-12 col-md-6"><input name="tags" class="form-control" placeholder="tags, comma,separated"></div>
            <div class="col-12 col-md-6"><input name="date" type="date" class="form-control" value="{{ now.date() }}" required></div>
            <div class="col-12"><button class="btn btn-primary">Add</button></div>
          </form>
        </div>
      </div>
    </div>

    <div class="row g-4 mt-1">
      <div class="col-12 col-lg-6">
        <div class="card rounded-24 p-4">
          <h5 class="fw-bold">Announcements</h5>
          {% for a in anns %}
            <div class="border rounded-24 p-3 mb-2 d-flex justify-content-between align-items-start">
              <div><strong>{{ a['title'] }}</strong><div class="small text-muted">{{ a['date'] }}</div><div>{{ a['body'] }}</div></div>
              <div class="ms-3">
                <a class="btn btn-sm btn-outline-secondary" href="{{ url_for('admin_edit_announcement', id=a['id']) }}">Edit</a>
                <a class="btn btn-sm btn-outline-danger" href="{{ url_for('admin_delete_announcement', id=a['id']) }}">Delete</a>
              </div>
            </div>
          {% else %}<p>No announcements.</p>{% endfor %}
        </div>
      </div>
      <div class="col-12 col-lg-6">
        <div class="card rounded-24 p-4">
          <h5 class="fw-bold">Assignments & Events</h5>
          <form class="row g-2" method="post" action="{{ url_for('admin_add_assignment') }}">
            <div class="col-12"><strong>Add Assignment</strong></div>
            <div class="col-6"><input name="title" class="form-control" placeholder="Title" required></div>
            <div class="col-6"><input name="subject" class="form-control" placeholder="Subject" required></div>
            <div class="col-6"><input name="due_date" type="date" class="form-control" required></div>
            <div class="col-6">
              <select name="status" class="form-select"><option>Assigned</option><option>Done</option><option>Late</option></select>
            </div>
            <div class="col-12"><button class="btn btn-primary">Add Assignment</button></div>
          </form>
          <hr>
          <form class="row g-2" method="post" action="{{ url_for('admin_add_event') }}">
            <div class="col-12"><strong>Add Event</strong></div>
            <div class="col-6"><input name="title" class="form-control" placeholder="Title" required></div>
            <div class="col-6"><input name="date" type="date" class="form-control" required></div>
            <div class="col-12"><textarea name="description" class="form-control" placeholder="Description"></textarea></div>
            <div class="col-12"><button class="btn btn-primary">Add Event</button></div>
          </form>
        </div>
      </div>
    </div>
    """, anns=anns, assigns=assigns, evs=evs, code=code, rem=rem, )

@app.post('/admin/announcement/add')
@require_role('admin')
def admin_add_announcement():
    db = get_db()
    db.execute('INSERT INTO announcements(title,body,tags,date) VALUES (?,?,?,?)', (
        request.form['title'], request.form['body'], request.form.get('tags',''), request.form['date']
    ))
    db.commit()
    flash('Announcement added.', 'success')
    return redirect(url_for('admin'))

@app.route('/admin/announcement/<int:id>/edit', methods=['GET','POST'])
@require_role('admin')
def admin_edit_announcement(id):
    db = get_db()
    if request.method == 'POST':
        db.execute('UPDATE announcements SET title=?, body=?, tags=?, date=? WHERE id=?', (
            request.form['title'], request.form['body'], request.form.get('tags',''), request.form['date'], id
        ))
        db.commit()
        flash('Announcement updated.', 'success')
        return redirect(url_for('admin'))
    a = db.execute('SELECT * FROM announcements WHERE id=?', (id,)).fetchone()
    if not a:
        flash('Not found', 'danger')
        return redirect(url_for('admin'))
    return render_page("""
    <h3 class="fw-bold">Edit Announcement</h3>
    <form method="post" class="card rounded-24 p-4">
      <div class="mb-2"><input class="form-control" name="title" value="{{ a['title'] }}" required></div>
      <div class="mb-2"><textarea class="form-control" name="body" required>{{ a['body'] }}</textarea></div>
      <div class="mb-2"><input class="form-control" name="tags" value="{{ a['tags'] }}"></div>
      <div class="mb-2"><input class="form-control" type="date" name="date" value="{{ a['date'] }}" required></div>
      <div class="d-flex gap-2"><button class="btn btn-primary">Save</button><a class="btn btn-outline-secondary" href="{{ url_for('admin') }}">Cancel</a></div>
    </form>
    """, a=a, )

@app.route('/admin/announcement/<int:id>/delete')
@require_role('admin')
def admin_delete_announcement(id):
    db = get_db()
    db.execute('DELETE FROM announcements WHERE id=?', (id,))
    db.commit()
    flash('Announcement deleted.', 'info')
    return redirect(url_for('admin'))

@app.post('/admin/assignment/add')
@require_role('admin')
def admin_add_assignment():
    db = get_db()
    db.execute('INSERT INTO assignments(title,subject,due_date,status) VALUES (?,?,?,?)', (
        request.form['title'], request.form['subject'], request.form['due_date'], request.form['status']
    ))
    db.commit()
    flash('Assignment added.', 'success')
    return redirect(url_for('admin'))

@app.post('/admin/event/add')
@require_role('admin')
def admin_add_event():
    db = get_db()
    db.execute('INSERT INTO events(title,date,description) VALUES (?,?,?)', (
        request.form['title'], request.form['date'], request.form.get('description','')
    ))
    db.commit()
    flash('Event added.', 'success')
    return redirect(url_for('admin'))


# --- Admin Management Sub-Pages ---

@app.route('/admin/assignments')
@require_role('admin')
def admin_assignments():
    db = get_db()
    assigns = db.execute('SELECT * FROM assignments ORDER BY date(due_date) ASC').fetchall()
    return render_page("""
<h2 class="fw-bold brand-gradient">Manage Assignments</h2>
<div class="card rounded-24 p-3 mt-2">
  <div class="table-responsive">
    <table class="table align-middle mb-0">
      <thead><tr><th>Title</th><th>Subject</th><th>Due</th><th>Status</th><th></th></tr></thead>
      <tbody>
        {% for a in assigns %}
          <tr>
            <td>{{ a['title'] }}</td>
            <td>{{ a['subject'] }}</td>
            <td>{{ a['due_date'] }}</td>
            <td>{{ a['status'] }}</td>
            <td class="text-end"><a class="btn btn-sm btn-outline-danger" href="{{ url_for('admin_delete_assignment', id=a['id']) }}">Delete</a></td>
          </tr>
        {% else %}
          <tr><td colspan="5" class="text-center">No assignments.</td></tr>
        {% endfor %}
      </tbody>
    </table>
  </div>
</div>
""", assigns=assigns)

@app.route('/admin/assignment/<int:id>/delete')
@require_role('admin')
def admin_delete_assignment(id):
    db = get_db()
    db.execute('DELETE FROM assignments WHERE id=?', (id,))
    db.commit()
    flash('Assignment deleted.', 'info')
    return redirect(url_for('admin_assignments'))

@app.route('/admin/projects')
@require_role('admin')
def admin_projects():
    db = get_db()
    projs = db.execute('SELECT * FROM projects ORDER BY id DESC').fetchall()
    return render_page("""
<h2 class="fw-bold brand-gradient">Manage Projects</h2>
<div class="row g-3 mt-2">
  <div class="col-12 col-lg-6">
    <div class="card rounded-24 p-3">
      <h5 class="fw-bold">Add Project</h5>
      <form class="row g-2" method="post" action="{{ url_for('admin_add_project') }}">
        <div class="col-12 col-md-6"><input class="form-control" name="title" placeholder="Title" required></div>
        <div class="col-12 col-md-6"><input class="form-control" name="team" placeholder="Student/Team" required></div>
        <div class="col-12"><textarea class="form-control" name="blurb" placeholder="Blurb"></textarea></div>
        <div class="col-12"><button class="btn btn-primary">Add Project</button></div>
      </form>
    </div>
  </div>
  <div class="col-12 col-lg-6">
    <div class="card rounded-24 p-3">
      <h5 class="fw-bold">Existing Projects</h5>
      {% for p in projs %}
        <div class="d-flex justify-content-between align-items-start border rounded-24 p-3 mb-2">
          <div><strong>{{ p['title'] }}</strong><div class="small text-muted">{{ p['team'] }}</div><div>{{ p['blurb'] }}</div></div>
          <a class="btn btn-sm btn-outline-danger" href="{{ url_for('admin_delete_project', id=p['id']) }}">Delete</a>
        </div>
      {% else %}
        <p class="mb-0">No projects yet.</p>
      {% endfor %}
    </div>
  </div>
</div>
""", projs=projs)

@app.post('/admin/project/add')
@require_role('admin')
def admin_add_project():
    db = get_db()
    db.execute('INSERT INTO projects(title,team,blurb) VALUES (?,?,?)', (
        request.form['title'], request.form['team'], request.form.get('blurb','')
    ))
    db.commit()
    flash('Project added.', 'success')
    return redirect(url_for('admin_projects'))

@app.route('/admin/project/<int:id>/delete')
@require_role('admin')
def admin_delete_project(id):
    db = get_db()
    db.execute('DELETE FROM projects WHERE id=?', (id,))
    db.commit()
    flash('Project deleted.', 'info')
    return redirect(url_for('admin_projects'))

@app.route('/admin/schedule')
@require_role('admin')
def admin_schedule():
    db = get_db()
    day = request.args.get('day','Mon')
    days = ['Mon','Tue','Wed','Thu','Fri']
    rows = db.execute('SELECT * FROM schedule WHERE day=? ORDER BY period', (day,)).fetchall()
    return render_page("""
<h2 class="fw-bold brand-gradient">Manage Schedule</h2>
<form class="mb-3" method="get">
  <label class="form-label">Day</label>
  <div class="d-flex gap-2">
    <select class="form-select w-auto" name="day" onchange="this.form.submit()">
      {% for d in days %}<option value="{{ d }}" {% if d==day %}selected{% endif %}>{{ d }}</option>{% endfor %}
    </select>
    <a class="btn btn-outline-secondary" href="{{ url_for('admin_schedule') }}">Reset</a>
  </div>
</form>
<div class="row g-3">
  <div class="col-12 col-lg-6">
    <div class="card rounded-24 p-3">
      <h5 class="fw-bold">Add Entry</h5>
      <form class="row g-2" method="post" action="{{ url_for('admin_add_schedule') }}">
        <input type="hidden" name="day" value="{{ day }}">
        <div class="col-4"><input class="form-control" name="period" placeholder="Period" required></div>
        <div class="col-8"><input class="form-control" name="subject" placeholder="Subject" required></div>
        <div class="col-6"><input class="form-control" name="room" placeholder="Room" required></div>
        <div class="col-3"><input class="form-control" name="start_time" placeholder="09:00"></div>
        <div class="col-3"><input class="form-control" name="end_time" placeholder="09:40"></div>
        <div class="col-12"><button class="btn btn-primary">Add</button></div>
      </form>
    </div>
  </div>
  <div class="col-12 col-lg-6">
    <div class="card rounded-24 p-3">
      <h5 class="fw-bold">{{ day }} Entries</h5>
      {% for s in rows %}
        <div class="d-flex justify-content-between align-items-start border rounded-24 p-3 mb-2">
          <div><strong>Period {{ s['period'] }}</strong> • {{ s['subject'] }} — {{ s['room'] }} <small class="text-muted">{{ s['start_time'] }}–{{ s['end_time'] }}</small></div>
          <div class="d-flex gap-2">
            <a class="btn btn-sm btn-outline-secondary" href="{{ url_for('admin_edit_schedule', id=s['id']) }}">Edit</a>
            <a class="btn btn-sm btn-outline-danger" href="{{ url_for('admin_delete_schedule', id=s['id']) }}">Delete</a>
          </div>
        </div>
      {% else %}
        <p class="mb-0">No entries.</p>
      {% endfor %}
    </div>
  </div>
</div>
""", day=day, days=days, rows=rows)

@app.post('/admin/schedule/add')
@require_role('admin')
def admin_add_schedule():
    db = get_db()
    db.execute('INSERT INTO schedule(day,period,subject,room,start_time,end_time) VALUES (?,?,?,?,?,?)', (
        request.form['day'], request.form['period'], request.form['subject'], request.form['room'], request.form.get('start_time',''), request.form.get('end_time','')
    ))
    db.commit()
    flash('Schedule entry added.', 'success')
    return redirect(url_for('admin_schedule', day=request.form['day']))

@app.route('/admin/schedule/<int:id>/delete')
@require_role('admin')
def admin_delete_schedule(id):
    db = get_db()
    row = db.execute('SELECT day FROM schedule WHERE id=?', (id,)).fetchone()
    db.execute('DELETE FROM schedule WHERE id=?', (id,))
    db.commit()
    flash('Schedule entry deleted.', 'info')
    return redirect(url_for('admin_schedule', day=(row['day'] if row else 'Mon')))

@app.route('/admin/schedule/<int:id>/edit', methods=['GET','POST'])
@require_role('admin')
def admin_edit_schedule(id):
    db = get_db()
    if request.method == 'POST':
        db.execute('UPDATE schedule SET day=?, period=?, subject=?, room=?, start_time=?, end_time=? WHERE id=?', (
            request.form['day'], request.form['period'], request.form['subject'], request.form['room'], request.form.get('start_time',''), request.form.get('end_time',''), id
        ))
        db.commit()
        flash('Schedule entry updated.', 'success')
        return redirect(url_for('admin_schedule', day=request.form['day']))
    s = db.execute('SELECT * FROM schedule WHERE id=?', (id,)).fetchone()
    days = ['Mon','Tue','Wed','Thu','Fri']
    return render_page("""
<h3 class="fw-bold">Edit Schedule Entry</h3>
<form method="post" class="card rounded-24 p-4">
  <div class="row g-2">
    <div class="col-3">
      <label class="form-label">Day</label>
      <select name="day" class="form-select">
        {% for d in days %}<option value="{{ d }}" {% if d==s['day'] %}selected{% endif %}>{{ d }}</option>{% endfor %}
      </select>
    </div>
    <div class="col-3"><label class="form-label">Period</label><input class="form-control" name="period" value="{{ s['period'] }}" required></div>
    <div class="col-6"><label class="form-label">Subject</label><input class="form-control" name="subject" value="{{ s['subject'] }}" required></div>
    <div class="col-6"><label class="form-label">Room</label><input class="form-control" name="room" value="{{ s['room'] }}" required></div>
    <div class="col-3"><label class="form-label">Start</label><input class="form-control" name="start_time" value="{{ s['start_time'] }}"></div>
    <div class="col-3"><label class="form-label">End</label><input class="form-control" name="end_time" value="{{ s['end_time'] }}"></div>
  </div>
  <div class="mt-3 d-flex gap-2">
    <button class="btn btn-primary">Save</button>
    <a class="btn btn-outline-secondary" href="{{ url_for('admin_schedule', day=s['day']) }}">Cancel</a>
  </div>
</form>
""", s=s, days=days)

# --- Moderator Panel ---

@app.route('/moderator')
@require_role('moderator')
def moderator():
    db = get_db()
    anns = db.execute('SELECT * FROM announcements ORDER BY date(date) DESC, id DESC').fetchall()
    evs = db.execute('SELECT * FROM events ORDER BY date(date) ASC').fetchall()
    return render_page("""
    <h2 class="fw-bold brand-gradient">Moderator Panel</h2>
    <div class="row g-4">
      <div class="col-12 col-lg-6">
        <div class="card rounded-24 p-4">
          <h5 class="fw-bold">Remove Announcements</h5>
          {% for a in anns %}
            <div class="d-flex justify-content-between align-items-start border rounded-24 p-3 mb-2">
              <div><strong>{{ a['title'] }}</strong><div class="small text-muted">{{ a['date'] }}</div></div>
              <a class="btn btn-sm btn-outline-danger" href="{{ url_for('mod_delete_announcement', id=a['id']) }}">Remove</a>
            </div>
          {% else %}<p>No announcements.</p>{% endfor %}
        </div>
      </div>
      <div class="col-12 col-lg-6">
        <div class="card rounded-24 p-4">
          <h5 class="fw-bold">Remove Events</h5>
          {% for e in evs %}
            <div class="d-flex justify-content-between align-items-start border rounded-24 p-3 mb-2">
              <div><strong>{{ e['title'] }}</strong><div class="small text-muted">{{ e['date'] }}</div></div>
              <a class="btn btn-sm btn-outline-danger" href="{{ url_for('mod_delete_event', id=e['id']) }}">Remove</a>
            </div>
          {% else %}<p>No events.</p>{% endfor %}
        </div>
      </div>
    </div>
    """, anns=anns, evs=evs, )

@app.route('/moderator/announcement/<int:id>/delete')
@require_role('moderator')
def mod_delete_announcement(id):
    db = get_db()
    db.execute('DELETE FROM announcements WHERE id=?', (id,))
    db.commit()
    flash('Announcement removed.', 'info')
    return redirect(url_for('moderator'))

@app.route('/moderator/event/<int:id>/delete')
@require_role('moderator')
def mod_delete_event(id):
    db = get_db()
    db.execute('DELETE FROM events WHERE id=?', (id,))
    db.commit()
    flash('Event removed.', 'info')
    return redirect(url_for('moderator'))

# --- Entry point ---

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=True)
