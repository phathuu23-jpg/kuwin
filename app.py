import os
import random
import smtplib
import importlib.util
from email.message import EmailMessage
from datetime import datetime, timezone, timedelta
from functools import wraps
from flask import Flask, request, redirect, url_for, session, render_template_string, flash
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.engine.url import make_url
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dice3-gmail-secret-2026")
ADMIN_DEFAULT_PASS = os.environ.get("ADMIN_DEFAULT_PASS", "123456")

# Cấu hình gửi OTP qua Gmail SMTP (tùy chọn)
SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.gmail.com").strip()
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASS = os.environ.get("SMTP_PASS", "").strip()
SHOW_DEV_OTP = os.environ.get("SHOW_DEV_OTP", "1") == "1"

basedir = os.path.abspath(os.path.dirname(__file__))
has_psycopg3 = importlib.util.find_spec("psycopg") is not None
has_psycopg2 = importlib.util.find_spec("psycopg2") is not None
pg_driver = "postgresql+psycopg://" if has_psycopg3 else ("postgresql+psycopg2://" if has_psycopg2 else "postgresql://")

db_url = (os.environ.get("DATABASE_URL") or "").strip().strip('"').strip("'")
db_uri = "sqlite:///" + os.path.join(basedir, "dice3.db")
if db_url:
    candidate = db_url
    for prefix in ("postgresql+psycopg2://", "postgresql+psycopg://", "postgresql://", "postgres://"):
        if candidate.startswith(prefix):
            candidate = pg_driver + candidate[len(prefix):]
            break
    try:
        make_url(candidate)
        db_uri = candidate
    except Exception:
        pass

app.config["SQLALCHEMY_DATABASE_URI"] = db_uri
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
    "pool_pre_ping": True,
    "pool_recycle": 300,
    "connect_args": {"connect_timeout": 8} if db_uri.startswith("postgresql") else {},
}

db = SQLAlchemy(app)
VN_TZ = timezone(timedelta(hours=7))


def now_str():
    return datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    is_verified = db.Column(db.Boolean, default=False)
    otp_code = db.Column(db.String(10), default="")
    is_admin = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.String(25), default=now_str)
    rolls = db.relationship("DiceRoll", backref="user", lazy=True)


class DiceRoll(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    d1 = db.Column(db.Integer, nullable=False)
    d2 = db.Column(db.Integer, nullable=False)
    d3 = db.Column(db.Integer, nullable=False)
    total = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.String(25), default=now_str)


def send_otp_email(to_email, code):
    if not (SMTP_USER and SMTP_PASS):
        return False
    msg = EmailMessage()
    msg["Subject"] = "Ma xac thuc OTP dang ky tai khoan"
    msg["From"] = SMTP_USER
    msg["To"] = to_email
    msg.set_content(f"Ma OTP xac thuc Gmail cua ban la: {code}\nKhong chia se ma nay cho nguoi khac.")
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASS)
        server.send_message(msg)
    return True


def init_db():
    with app.app_context():
        db.create_all()
        admin = User.query.filter_by(email="admin@local.admin").first()
        if not admin:
            admin = User(
                email="admin@local.admin",
                password_hash=generate_password_hash(ADMIN_DEFAULT_PASS),
                is_verified=True,
                is_admin=True,
            )
            db.session.add(admin)
            db.session.commit()


try:
    init_db()
except Exception as exc:
    print(f"Init DB warning: {exc}")


def current_user():
    uid = session.get("user_id")
    return db.session.get(User, uid) if uid else None


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user():
            flash("Vui long dang nhap de choi!", "error")
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        u = current_user()
        if not u or not u.is_admin:
            flash("Chi Admin moi truy cap duoc trang nay!", "error")
            return redirect(url_for("index"))
        return f(*args, **kwargs)
    return decorated


BASE_HTML = """
<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>3 Xuc Xac - Dang Nhap Gmail</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; font-family: system-ui, sans-serif; }
  body { background: #0f172a; color: #f1f5f9; padding: 20px; }
  .box { max-width: 920px; margin: 0 auto; }
  header { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; background: #1e293b; padding: 14px 18px; border-radius: 12px; margin-bottom: 18px; }
  a { color: #38bdf8; text-decoration: none; font-weight: 600; }
  nav { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
  .card { background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 20px; margin-bottom: 18px; }
  input { width: 100%; padding: 10px 12px; border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: #fff; margin: 6px 0 14px; }
  label { font-size: 13px; color: #cbd5e1; font-weight: 600; }
  button { padding: 11px 16px; border: none; border-radius: 8px; background: #2563eb; color: #fff; font-weight: 700; cursor: pointer; }
  button:hover { background: #1d4ed8; }
  .btn-sec { background: #334155; }
  .dice-row { display: flex; gap: 16px; justify-content: center; margin: 22px 0; }
  .die { width: 78px; height: 78px; background: #f8fafc; color: #0f172a; border-radius: 14px; display: flex; align-items: center; justify-content: center; font-size: 36px; font-weight: 900; box-shadow: 0 6px 18px rgba(0,0,0,0.35); }
  .flash { padding: 11px 14px; border-radius: 8px; margin-bottom: 14px; font-weight: 600; }
  .flash-success { background: #14532d; color: #bbf7d0; }
  .flash-error { background: #7f1d1d; color: #fecaca; }
  table { width: 100%; border-collapse: collapse; font-size: 13.5px; }
  th, td { padding: 9px 8px; border-bottom: 1px solid #334155; text-align: left; }
</style>
</head>
<body>
<div class="box">
  <header>
    <div><b>3 QUAN XUC XAC (1 - 6)</b></div>
    <nav>
      <a href="/">Tung xuc xac</a>
      {% if user %}
        <span>{{ user.email }}</span>
        {% if user.is_admin %}<a href="/admin">Admin</a>{% endif %}
        <a href="/logout">Dang xuat</a>
      {% else %}
        <a href="/login">Dang nhap</a>
        <a href="/register">Dang ky Gmail</a>
      {% endif %}
    </nav>
  </header>
  {% with messages = get_flashed_messages(with_categories=true) %}
    {% for cat, msg in messages %}
      <div class="flash flash-{{ cat }}">{{ msg }}</div>
    {% endfor %}
  {% endwith %}
  {{ content | safe }}
</div>
</body>
</html>
"""


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "").strip()
        if not email.endswith("@gmail.com") or len(email) < 10:
            flash("Vui long nhap dia chi @gmail.com hop le!", "error")
            return redirect(url_for("register"))
        if len(password) < 6:
            flash("Mat khau phai co it nhat 6 ky tu!", "error")
            return redirect(url_for("register"))

        code = f"{random.randint(100000, 999999)}"
        u = User.query.filter_by(email=email).first()
        if u and u.is_verified:
            flash("Gmail nay da duoc dang ky!", "error")
            return redirect(url_for("login"))

        if not u:
            u = User(email=email, password_hash=generate_password_hash(password), is_verified=False, otp_code=code)
            db.session.add(u)
        else:
            u.password_hash = generate_password_hash(password)
            u.otp_code = code
        db.session.commit()

        sent = False
        try:
            sent = send_otp_email(email, code)
        except Exception as exc:
            flash(f"Loi gui email OTP: {exc}", "error")

        if sent:
            flash(f"Da gui ma OTP ve {email}. Vui long kiem tra hop thu!", "success")
        elif SHOW_DEV_OTP:
            flash(f"Chua cau hinh SMTP — Ma OTP test cho {email}: {code}", "success")
        return redirect(url_for("verify_otp", email=email))

    body = """
    <div class="card" style="max-width:440px;margin:0 auto;">
      <h2>Dang ky bang Gmail that</h2>
      <p style="color:#94a3b8;font-size:13px;margin:6px 0 14px;">Nhap Gmail cua ban de nhan ma OTP xac thuc va dat mat khau rieng cho web.</p>
      <form method="POST">
        <label>Dia chi Gmail</label>
        <input type="email" name="email" placeholder="tenban@gmail.com" required>
        <label>Mat khau (tu 6 ky tu)</label>
        <input type="password" name="password" minlength="6" required>
        <button type="submit" style="width:100%;">Gui ma OTP xac thuc</button>
      </form>
    </div>
    """
    return render_template_string(BASE_HTML, content=body, user=current_user())


@app.route("/verify", methods=["GET", "POST"])
def verify_otp():
    email = (request.args.get("email") or request.form.get("email") or "").strip().lower()
    if request.method == "POST":
        otp = request.form.get("otp", "").strip()
        u = User.query.filter_by(email=email).first()
        if not u or u.otp_code != otp:
            flash("Ma OTP khong chinh xac!", "error")
            return redirect(url_for("verify_otp", email=email))
        u.is_verified = True
        u.otp_code = ""
        db.session.commit()
        session["user_id"] = u.id
        flash("Xac thuc Gmail thanh cong! Ban co the choi ngay.", "success")
        return redirect(url_for("index"))

    body = render_template_string(
        """
        <div class="card" style="max-width:420px;margin:0 auto;">
          <h2>Xac thuc ma OTP</h2>
          <p style="color:#94a3b8;font-size:13px;margin:6px 0 14px;">Gmail: <b>{{ email }}</b></p>
          <form method="POST">
            <input type="hidden" name="email" value="{{ email }}">
            <label>Ma OTP 6 so</label>
            <input type="text" name="otp" maxlength="6" placeholder="123456" required>
            <button type="submit" style="width:100%;">Xac nhan tai khoan</button>
          </form>
        </div>
        """,
        email=email,
    )
    return render_template_string(BASE_HTML, content=body, user=current_user())


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        account = request.form.get("account", "").strip().lower()
        password = request.form.get("password", "").strip()

        u = User.query.filter_by(email=account).first()
        if not u or not check_password_hash(u.password_hash, password):
            flash("Tai khoan hoac mat khau khong chinh xac!", "error")
            return redirect(url_for("login"))

        if not u.is_verified and not u.is_admin:
            flash("Gmail chua xac thuc OTP! Vui long xac thuc truoc.", "error")
            return redirect(url_for("verify_otp", email=u.email))

        session["user_id"] = u.id
        flash("Dang nhap thanh cong!", "success")
        return redirect(url_for("admin" if u.is_admin else "index"))

    body = """
    <div class="card" style="max-width:420px;margin:0 auto;">
      <h2>Dang nhap</h2>
      <p style="color:#94a3b8;font-size:13px;margin:6px 0 14px;">Dien day du tai khoan (Gmail hoac admin@local.admin) va mat khau chinh xac.</p>
      <form method="POST">
        <label>Tai khoan (Gmail)</label>
        <input type="text" name="account" placeholder="tenban@gmail.com" required>
        <label>Mat khau</label>
        <input type="password" name="password" required>
        <button type="submit" style="width:100%;">Dang nhap</button>
      </form>
    </div>
    """
    return render_template_string(BASE_HTML, content=body, user=current_user())


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/", methods=["GET", "POST"])
@login_required
def index():
    user = current_user()
    latest = DiceRoll.query.filter_by(user_id=user.id).order_by(DiceRoll.id.desc()).first()

    if request.method == "POST":
        d1 = random.randint(1, 6)
        d2 = random.randint(1, 6)
        d3 = random.randint(1, 6)
        total = d1 + d2 + d3
        latest = DiceRoll(user_id=user.id, d1=d1, d2=d2, d3=d3, total=total)
        db.session.add(latest)
        db.session.commit()
        flash(f"Ket qua tung: {d1} - {d2} - {d3} (Tong: {total})", "success")
        return redirect(url_for("index"))

    history = DiceRoll.query.filter_by(user_id=user.id).order_by(DiceRoll.id.desc()).limit(15).all()
    d_vals = [latest.d1, latest.d2, latest.d3] if latest else ["?", "?", "?"]
    total_val = latest.total if latest else 0

    body = render_template_string(
        """
        <div class="card" style="text-align:center;">
          <h2>Tung 3 quan xuc xac (moi quan 1 - 6)</h2>
          <div class="dice-row">
            <div class="die">{{ d_vals[0] }}</div>
            <div class="die">{{ d_vals[1] }}</div>
            <div class="die">{{ d_vals[2] }}</div>
          </div>
          <p style="font-size:18px;margin-bottom:16px;">Tong diem: <b>{{ total_val }}</b></p>
          <form method="POST">
            <button type="submit" style="padding:13px 28px;font-size:16px;">Tung xuc xac</button>
          </form>
        </div>

        <div class="card">
          <h3>Lich su tung cua ban</h3>
          <table>
            <thead><tr><th>#</th><th>3 quan</th><th>Tong</th><th>Thoi gian</th></tr></thead>
            <tbody>
              {% for r in history %}
                <tr>
                  <td>#{{ r.id }}</td>
                  <td><b>{{ r.d1 }} - {{ r.d2 }} - {{ r.d3 }}</b></td>
                  <td>{{ r.total }}</td>
                  <td>{{ r.created_at }}</td>
                </tr>
              {% else %}
                <tr><td colspan="4" style="color:#94a3b8;">Chua co luot tung nao</td></tr>
              {% endfor %}
            </tbody>
          </table>
        </div>
        """,
        d_vals=d_vals,
        total_val=total_val,
        history=history,
    )
    return render_template_string(BASE_HTML, content=body, user=user)


@app.route("/admin")
@admin_required
def admin():
    users = User.query.order_by(User.id.desc()).all()
    rolls = DiceRoll.query.order_by(DiceRoll.id.desc()).limit(50).all()

    user_rows = []
    for u in users:
        cnt = DiceRoll.query.filter_by(user_id=u.id).count()
        user_rows.append({"u": u, "cnt": cnt})

    body = render_template_string(
        """
        <div class="card">
          <h2>Danh sach tai khoan da luu ({{ users|length }})</h2>
          <table>
            <thead><tr><th>ID</th><th>Tai khoan (Gmail)</th><th>Xac thuc</th><th>So lan tung</th><th>Ngay tao</th></tr></thead>
            <tbody>
              {% for item in user_rows %}
                <tr>
                  <td>{{ item.u.id }}</td>
                  <td><b>{{ item.u.email }}</b></td>
                  <td>{{ 'Da xac thuc' if item.u.is_verified else 'Chua OTP' }}</td>
                  <td>{{ item.cnt }}</td>
                  <td>{{ item.u.created_at }}</td>
                </tr>
              {% endfor %}
            </tbody>
          </table>
        </div>

        <div class="card">
          <h2>Lich su tung xuc xac toan he thong (50 luot gan nhat)</h2>
          <table>
            <thead><tr><th>#</th><th>Tai khoan</th><th>3 quan</th><th>Tong</th><th>Thoi gian</th></tr></thead>
            <tbody>
              {% for r in rolls %}
                <tr>
                  <td>#{{ r.id }}</td>
                  <td>{{ r.user.email }}</td>
                  <td><b>{{ r.d1 }} - {{ r.d2 }} - {{ r.d3 }}</b></td>
                  <td>{{ r.total }}</td>
                  <td>{{ r.created_at }}</td>
                </tr>
              {% endfor %}
            </tbody>
          </table>
        </div>
        """,
        users=users,
        user_rows=user_rows,
        rolls=rolls,
    )
    return render_template_string(BASE_HTML, content=body, user=current_user())


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
