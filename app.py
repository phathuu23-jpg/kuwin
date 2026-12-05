import os
import re
import random
import smtplib
import importlib.util
from email.message import EmailMessage
from datetime import datetime, timezone, timedelta
from functools import wraps
from flask import Flask, request, redirect, url_for, session, render_template_string, flash, jsonify
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.engine.url import make_url
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dice3-gmail-secret-2026")
ADMIN_DEFAULT_PASS = os.environ.get("ADMIN_DEFAULT_PASS", "123456")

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


class GameConfig(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    w1 = db.Column(db.Integer, default=10)
    w2 = db.Column(db.Integer, default=10)
    w3 = db.Column(db.Integer, default=10)
    w4 = db.Column(db.Integer, default=10)
    w5 = db.Column(db.Integer, default=10)
    w6 = db.Column(db.Integer, default=10)
    queue_enabled = db.Column(db.Boolean, default=False)
    queue_raw = db.Column(db.Text, default="")
    queue_index = db.Column(db.Integer, default=0)
    target_total_enabled = db.Column(db.Boolean, default=False)
    target_total_value = db.Column(db.Integer, default=10)


def parse_queue_items(raw_text):
    items = []
    for part in re.split(r"[,\n;]+", raw_text or ""):
        digits = [int(ch) for ch in re.findall(r"[1-6]", part)]
        if len(digits) >= 3:
            items.append((digits[0], digits[1], digits[2]))
    return items


def dice_for_target_total(target):
    target = max(3, min(18, int(target)))
    combos = []
    for a in range(1, 7):
        for b in range(1, 7):
            for c in range(1, 7):
                if a + b + c == target:
                    combos.append((a, b, c))
    return random.choice(combos) if combos else (3, 3, 4)


def get_or_create_config():
    cfg = db.session.get(GameConfig, 1)
    if not cfg:
        cfg = GameConfig(id=1)
        db.session.add(cfg)
        db.session.commit()
    return cfg


def pick_dice_values():
    cfg = get_or_create_config()

    if cfg.target_total_enabled:
        d1, d2, d3 = dice_for_target_total(cfg.target_total_value)
        cfg.target_total_enabled = False
        db.session.commit()
        return d1, d2, d3

    if cfg.queue_enabled:
        seq = parse_queue_items(cfg.queue_raw)
        if seq and cfg.queue_index < len(seq):
            d1, d2, d3 = seq[cfg.queue_index]
            cfg.queue_index += 1
            if cfg.queue_index >= len(seq):
                cfg.queue_enabled = False
            db.session.commit()
            return d1, d2, d3

    weights = [
        max(0, int(cfg.w1 or 0)),
        max(0, int(cfg.w2 or 0)),
        max(0, int(cfg.w3 or 0)),
        max(0, int(cfg.w4 or 0)),
        max(0, int(cfg.w5 or 0)),
        max(0, int(cfg.w6 or 0)),
    ]
    if sum(weights) <= 0:
        weights = [1, 1, 1, 1, 1, 1]

    faces = [1, 2, 3, 4, 5, 6]
    d1, d2, d3 = random.choices(faces, weights=weights, k=3)
    return d1, d2, d3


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
        get_or_create_config()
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
<title>3 Xuc Xac 3D</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Segoe UI', system-ui, sans-serif; }
  body {
    background: radial-gradient(circle at top, #1e293b 0%, #090d16 100%);
    color: #f8fafc;
    min-height: 100vh;
    padding: 18px;
  }
  .box { max-width: 980px; margin: 0 auto; }
  header {
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;
    background: rgba(30, 41, 59, 0.85);
    backdrop-filter: blur(10px);
    border: 1px solid rgba(255, 255, 255, 0.08);
    padding: 14px 20px; border-radius: 16px; margin-bottom: 20px;
    box-shadow: 0 10px 25px rgba(0, 0, 0, 0.35);
  }
  .brand { font-size: 18px; font-weight: 800; letter-spacing: 0.5px; color: #fbbf24; text-shadow: 0 2px 10px rgba(251, 191, 36, 0.3); }
  a { color: #38bdf8; text-decoration: none; font-weight: 600; transition: 0.2s; }
  a:hover { color: #7dd3fc; }
  nav { display: flex; gap: 14px; align-items: center; flex-wrap: wrap; font-size: 14px; }
  .card {
    background: rgba(30, 41, 59, 0.8);
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 18px;
    padding: 22px;
    margin-bottom: 20px;
    box-shadow: 0 12px 30px rgba(0, 0, 0, 0.35);
  }
  input, textarea {
    width: 100%; padding: 11px 14px; border-radius: 10px;
    border: 1px solid #475569; background: #0f172a; color: #fff; margin: 6px 0 14px;
  }
  input:focus, textarea:focus { outline: none; border-color: #fbbf24; }
  label { font-size: 13px; color: #cbd5e1; font-weight: 600; }
  button {
    padding: 12px 22px; border: none; border-radius: 12px;
    background: linear-gradient(135deg, #f59e0b 0%, #d97706 100%);
    color: #0f172a; font-weight: 800; cursor: pointer;
    box-shadow: 0 6px 20px rgba(245, 158, 11, 0.35);
    transition: transform 0.15s, box-shadow 0.15s, opacity 0.2s;
  }
  button:hover:not(:disabled) { transform: translateY(-2px); box-shadow: 0 10px 24px rgba(245, 158, 11, 0.5); }
  button:active:not(:disabled) { transform: scale(0.97); }
  button:disabled { opacity: 0.6; cursor: not-allowed; }
  .btn-sound {
    background: #334155; color: #f8fafc; box-shadow: none; padding: 8px 14px; font-size: 13px; border-radius: 10px;
  }
  .flash { padding: 12px 16px; border-radius: 12px; margin-bottom: 16px; font-weight: 600; }
  .flash-success { background: #14532d; color: #bbf7d0; border: 1px solid #22c55e; }
  .flash-error { background: #7f1d1d; color: #fecaca; border: 1px solid #ef4444; }
  table { width: 100%; border-collapse: collapse; font-size: 13.5px; }
  th, td { padding: 10px 8px; border-bottom: 1px solid #334155; text-align: left; }
  th { color: #94a3b8; font-weight: 700; }
  .grid-6 { display: grid; grid-template-columns: repeat(6, 1fr); gap: 10px; }
  @media (max-width: 640px) { .grid-6 { grid-template-columns: repeat(3, 1fr); } }

  .felt-table {
    background: radial-gradient(circle at center, #065f46 0%, #022c22 100%);
    border: 6px solid #78350f;
    box-shadow: inset 0 0 50px rgba(0,0,0,0.65), 0 16px 35px rgba(0,0,0,0.5);
    border-radius: 26px;
    padding: 28px 18px;
    text-align: center;
    position: relative;
  }
  .stage-3d {
    display: flex; justify-content: center; align-items: center; gap: 36px;
    margin: 34px 0 38px; perspective: 900px; flex-wrap: wrap;
  }
  .die-wrap { width: 86px; height: 86px; position: relative; }
  .die-shadow {
    position: absolute; bottom: -18px; left: 10%; width: 80%; height: 16px;
    background: rgba(0, 0, 0, 0.55); border-radius: 50%; filter: blur(5px);
    transition: transform 0.3s, opacity 0.3s;
  }
  .die-wrap.rolling .die-shadow { transform: scale(1.25); opacity: 0.35; }
  .cube {
    width: 100%; height: 100%; position: relative; transform-style: preserve-3d;
    transition: transform 1.15s cubic-bezier(0.18, 0.89, 0.32, 1.15);
  }
  .face {
    position: absolute; width: 86px; height: 86px;
    background: linear-gradient(145deg, #ffffff 0%, #e2e8f0 100%);
    border: 2px solid #cbd5e1; border-radius: 16px;
    box-shadow: inset 0 0 12px rgba(0, 0, 0, 0.14);
    display: grid; grid-template-columns: repeat(3, 1fr); grid-template-rows: repeat(3, 1fr);
    padding: 12px; backface-visibility: visible;
  }
  .face-1 { transform: rotateY(0deg) translateZ(43px); }
  .face-6 { transform: rotateY(180deg) translateZ(43px); }
  .face-2 { transform: rotateY(90deg) translateZ(43px); }
  .face-5 { transform: rotateY(-90deg) translateZ(43px); }
  .face-3 { transform: rotateX(90deg) translateZ(43px); }
  .face-4 { transform: rotateX(-90deg) translateZ(43px); }

  .pip {
    width: 15px; height: 15px; border-radius: 50%;
    background: radial-gradient(circle at 30% 30%, #334155, #0f172a);
    box-shadow: inset 0 2px 3px rgba(0,0,0,0.6), 0 1px 1px rgba(255,255,255,0.8);
    align-self: center; justify-self: center;
  }
  .pip.red { background: radial-gradient(circle at 30% 30%, #ef4444, #991b1b); }
  .face-1 .pip { width: 24px; height: 24px; }
  .score-badge {
    display: inline-block; background: rgba(15, 23, 42, 0.75);
    border: 1px solid rgba(251, 191, 36, 0.45); padding: 10px 24px;
    border-radius: 999px; font-size: 20px; margin-bottom: 20px;
  }
  .score-badge b { color: #fbbf24; font-size: 26px; }
</style>
</head>
<body>
<div class="box">
  <header>
    <div class="brand">🎲 3 QUÂN XÚC XẮC 3D</div>
    <nav>
      <a href="/">Bàn tung</a>
      {% if user %}
        <span style="color:#cbd5e1;">{{ user.email }}</span>
        {% if user.is_admin %}<a href="/admin" style="color:#fbbf24;">Admin</a>{% endif %}
        <a href="/logout">Đăng xuất</a>
      {% else %}
        <a href="/login">Đăng nhập</a>
        <a href="/register">Đăng ký Gmail</a>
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
      <h2>Đăng ký bằng Gmail thật</h2>
      <p style="color:#94a3b8;font-size:13px;margin:6px 0 14px;">Nhập Gmail của bạn để nhận mã OTP xác thực và đặt mật khẩu riêng cho web.</p>
      <form method="POST">
        <label>Địa chỉ Gmail</label>
        <input type="email" name="email" placeholder="tenban@gmail.com" required>
        <label>Mật khẩu (từ 6 ký tự)</label>
        <input type="password" name="password" minlength="6" required>
        <button type="submit" style="width:100%;">Gửi mã OTP xác thực</button>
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
          <h2>Xác thực mã OTP</h2>
          <p style="color:#94a3b8;font-size:13px;margin:6px 0 14px;">Gmail: <b>{{ email }}</b></p>
          <form method="POST">
            <input type="hidden" name="email" value="{{ email }}">
            <label>Mã OTP 6 số</label>
            <input type="text" name="otp" maxlength="6" placeholder="123456" required>
            <button type="submit" style="width:100%;">Xác nhận tài khoản</button>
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
      <h2>Đăng nhập</h2>
      <p style="color:#94a3b8;font-size:13px;margin:6px 0 14px;">Điền đầy đủ tài khoản (Gmail) và mật khẩu chính xác để vào bàn.</p>
      <form method="POST">
        <label>Tài khoản (Gmail)</label>
        <input type="text" name="account" placeholder="tenban@gmail.com" required>
        <label>Mật khẩu</label>
        <input type="password" name="password" required>
        <button type="submit" style="width:100%;">Đăng nhập</button>
      </form>
    </div>
    """
    return render_template_string(BASE_HTML, content=body, user=current_user())


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/api/roll", methods=["POST"])
@login_required
def api_roll():
    user = current_user()
    d1, d2, d3 = pick_dice_values()
    total = d1 + d2 + d3
    row = DiceRoll(user_id=user.id, d1=d1, d2=d2, d3=d3, total=total)
    db.session.add(row)
    db.session.commit()
    return jsonify({
        "ok": True,
        "id": row.id,
        "d1": d1,
        "d2": d2,
        "d3": d3,
        "total": total,
        "created_at": row.created_at,
    })


@app.route("/")
@login_required
def index():
    user = current_user()
    latest = DiceRoll.query.filter_by(user_id=user.id).order_by(DiceRoll.id.desc()).first()
    history = DiceRoll.query.filter_by(user_id=user.id).order_by(DiceRoll.id.desc()).limit(15).all()
    init_vals = [latest.d1, latest.d2, latest.d3] if latest else [1, 2, 3]
    total_val = latest.total if latest else 6

    body = render_template_string(
        """
        <div class="card felt-table">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;">
            <span style="font-size:13px;color:#a7f3d0;font-weight:700;">Mỗi quân 6 mặt (1 – 6)</span>
            <button type="button" id="soundToggle" class="btn-sound">🔊 Âm thanh: BẬT</button>
          </div>

          <div class="stage-3d" id="stage3d"></div>

          <div class="score-badge">
            Tổng điểm: <b id="totalScore">{{ total_val }}</b>
          </div>

          <div>
            <button type="button" id="rollBtn" style="padding:15px 38px;font-size:18px;letter-spacing:0.5px;">
              🎲 TUNG XÚC XẮC
            </button>
          </div>
        </div>

        <div class="card">
          <h3 style="margin-bottom:12px;">Lịch sử tung của bạn</h3>
          <table>
            <thead><tr><th>Phiên</th><th>3 quân</th><th>Tổng</th><th>Thời gian</th></tr></thead>
            <tbody id="historyBody">
              {% for r in history %}
                <tr>
                  <td>#{{ r.id }}</td>
                  <td><b>{{ r.d1 }} - {{ r.d2 }} - {{ r.d3 }}</b></td>
                  <td><b style="color:#fbbf24;">{{ r.total }}</b></td>
                  <td>{{ r.created_at }}</td>
                </tr>
              {% else %}
                <tr id="emptyRow"><td colspan="4" style="color:#94a3b8;">Chưa có lượt tung nào</td></tr>
              {% endfor %}
            </tbody>
          </table>
        </div>

        <script>
          const INIT_DICE = {{ init_vals | tojson }};
          let soundEnabled = true;
          let audioCtx = null;
          let spinCount = [0, 0, 0];

          const PIP_MAP = {
            1: [5],
            2: [3, 7],
            3: [3, 5, 7],
            4: [1, 3, 7, 9],
            5: [1, 3, 5, 7, 9],
            6: [1, 3, 4, 6, 7, 9]
          };

          const FACE_ROTATION = {
            1: { x: 0, y: 0 },
            6: { x: 0, y: 180 },
            2: { x: 0, y: -90 },
            5: { x: 0, y: 90 },
            3: { x: -90, y: 0 },
            4: { x: 90, y: 0 }
          };

          function buildDiceStage() {
            const stage = document.getElementById("stage3d");
            stage.innerHTML = "";
            for (let i = 0; i < 3; i++) {
              const wrap = document.createElement("div");
              wrap.className = "die-wrap";
              wrap.id = "wrap-" + i;

              const shadow = document.createElement("div");
              shadow.className = "die-shadow";

              const cube = document.createElement("div");
              cube.className = "cube";
              cube.id = "cube-" + i;

              for (let f = 1; f <= 6; f++) {
                const face = document.createElement("div");
                face.className = "face face-" + f;
                const activeCells = PIP_MAP[f];
                for (let cell = 1; cell <= 9; cell++) {
                  const slot = document.createElement("div");
                  if (activeCells.includes(cell)) {
                    slot.className = "pip" + ((f === 1 || f === 4) ? " red" : "");
                  }
                  face.appendChild(slot);
                }
                cube.appendChild(face);
              }

              wrap.appendChild(shadow);
              wrap.appendChild(cube);
              stage.appendChild(wrap);
              setCubeFace(i, INIT_DICE[i], false);
            }
          }

          function setCubeFace(index, value, animate = true) {
            const cube = document.getElementById("cube-" + index);
            const target = FACE_ROTATION[value] || { x: 0, y: 0 };
            if (!animate) {
              cube.style.transition = "none";
              cube.style.transform = `rotateX(${target.x}deg) rotateY(${target.y}deg)`;
              void cube.offsetWidth;
              cube.style.transition = "transform 1.15s cubic-bezier(0.18, 0.89, 0.32, 1.15)";
              return;
            }
            spinCount[index] += 2;
            const extraX = spinCount[index] * 360;
            const extraY = (spinCount[index] + (index % 2 === 0 ? 1 : -1)) * 360;
            cube.style.transform = `rotateX(${target.x + extraX}deg) rotateY(${target.y + extraY}deg)`;
          }

          function ensureAudio() {
            if (!audioCtx) {
              const AudioContext = window.AudioContext || window.webkitAudioContext;
              if (AudioContext) audioCtx = new AudioContext();
            }
            if (audioCtx && audioCtx.state === "suspended") {
              audioCtx.resume();
            }
          }

          function playClack(delaySec, pitch = 650, gainLevel = 0.25) {
            if (!soundEnabled) return;
            ensureAudio();
            if (!audioCtx) return;

            const t = audioCtx.currentTime + delaySec;
            const osc = audioCtx.createOscillator();
            const gain = audioCtx.createGain();
            osc.type = "triangle";
            osc.frequency.setValueAtTime(pitch + Math.random() * 240, t);
            osc.frequency.exponentialRampToValueAtTime(140, t + 0.055);

            gain.gain.setValueAtTime(gainLevel, t);
            gain.gain.exponentialRampToValueAtTime(0.001, t + 0.06);

            osc.connect(gain);
            gain.connect(audioCtx.destination);
            osc.start(t);
            osc.stop(t + 0.065);
          }

          function playRollSequence() {
            const offsets = [0.02, 0.09, 0.17, 0.26, 0.36, 0.48, 0.61, 0.75, 0.90, 1.04];
            offsets.forEach((sec, idx) => {
              const vol = Math.max(0.08, 0.28 - idx * 0.018);
              playClack(sec, 580 + idx * 25, vol);
            });
          }

          function playResultChime() {
            if (!soundEnabled || !audioCtx) return;
            const t = audioCtx.currentTime;
            [523.25, 659.25, 783.99].forEach((freq, i) => {
              const osc = audioCtx.createOscillator();
              const gain = audioCtx.createGain();
              osc.type = "sine";
              osc.frequency.setValueAtTime(freq, t + i * 0.06);
              gain.gain.setValueAtTime(0.14, t + i * 0.06);
              gain.gain.exponentialRampToValueAtTime(0.001, t + i * 0.06 + 0.25);
              osc.connect(gain);
              gain.connect(audioCtx.destination);
              osc.start(t + i * 0.06);
              osc.stop(t + i * 0.06 + 0.26);
            });
          }

          document.getElementById("soundToggle").addEventListener("click", function() {
            soundEnabled = !soundEnabled;
            this.textContent = soundEnabled ? "🔊 Âm thanh: BẬT" : "🔇 Âm thanh: TẮT";
            if (soundEnabled) playClack(0, 720, 0.2);
          });

          document.getElementById("rollBtn").addEventListener("click", async function() {
            const btn = this;
            btn.disabled = true;
            btn.textContent = "ĐANG LẮC...";
            ensureAudio();
            playRollSequence();

            [0, 1, 2].forEach(i => document.getElementById("wrap-" + i).classList.add("rolling"));

            try {
              const res = await fetch("/api/roll", { method: "POST" });
              const data = await res.json();
              if (!data.ok) throw new Error("Roll failed");

              setCubeFace(0, data.d1, true);
              setCubeFace(1, data.d2, true);
              setCubeFace(2, data.d3, true);

              setTimeout(() => {
                [0, 1, 2].forEach(i => document.getElementById("wrap-" + i).classList.remove("rolling"));
                document.getElementById("totalScore").textContent = data.total;
                playResultChime();

                const emptyRow = document.getElementById("emptyRow");
                if (emptyRow) emptyRow.remove();
                const tbody = document.getElementById("historyBody");
                const tr = document.createElement("tr");
                tr.innerHTML = `<td>#${data.id}</td><td><b>${data.d1} - ${data.d2} - ${data.d3}</b></td><td><b style="color:#fbbf24;">${data.total}</b></td><td>${data.created_at}</td>`;
                tbody.prepend(tr);

                btn.disabled = false;
                btn.textContent = "🎲 TUNG XÚC XẮC";
              }, 1180);
            } catch (err) {
              alert("Lỗi kết nối khi tung xúc xắc, vui lòng thử lại!");
              btn.disabled = false;
              btn.textContent = "🎲 TUNG XÚC XẮC";
            }
          });

          buildDiceStage();
        </script>
        """,
        init_vals=init_vals,
        total_val=total_val,
        history=history,
    )
    return render_template_string(BASE_HTML, content=body, user=user)


@app.route("/admin", methods=["GET", "POST"])
@admin_required
def admin():
    cfg = get_or_create_config()

    if request.method == "POST":
        action = request.form.get("action", "save_config")
        if action == "reset_queue":
            cfg.queue_index = 0
            cfg.queue_enabled = True
            db.session.commit()
            flash("Đã đặt lại vị trí cầu về lượt đầu tiên và bật cầu!", "success")
            return redirect(url_for("admin"))

        try:
            cfg.w1 = max(0, int(request.form.get("w1", 10)))
            cfg.w2 = max(0, int(request.form.get("w2", 10)))
            cfg.w3 = max(0, int(request.form.get("w3", 10)))
            cfg.w4 = max(0, int(request.form.get("w4", 10)))
            cfg.w5 = max(0, int(request.form.get("w5", 10)))
            cfg.w6 = max(0, int(request.form.get("w6", 10)))
            cfg.target_total_value = max(3, min(18, int(request.form.get("target_total_value", 10))))
        except ValueError:
            flash("Trọng số và tổng điểm phải là số nguyên!", "error")
            return redirect(url_for("admin"))

        cfg.target_total_enabled = request.form.get("target_total_enabled") == "1"

        new_raw = request.form.get("queue_raw", "").strip()
        if new_raw != (cfg.queue_raw or "").strip():
            cfg.queue_raw = new_raw
            cfg.queue_index = 0

        cfg.queue_enabled = request.form.get("queue_enabled") == "1"
        db.session.commit()
        flash("Đã lưu cấu hình tỷ lệ, tổng điểm và cầu sắp xếp!", "success")
        return redirect(url_for("admin"))

    seq = parse_queue_items(cfg.queue_raw)
    users = User.query.order_by(User.id.desc()).all()
    rolls = DiceRoll.query.order_by(DiceRoll.id.desc()).limit(50).all()

    user_rows = []
    for u in users:
        cnt = DiceRoll.query.filter_by(user_id=u.id).count()
        user_rows.append({"u": u, "cnt": cnt})

    body = render_template_string(
        """
        <div class="card">
          <h2 style="margin-bottom:12px;">Cấu hình tổng điểm, tỷ lệ & cầu sắp xếp</h2>
          <form method="POST">
            <input type="hidden" name="action" value="save_config">

            <div style="margin-bottom:14px;padding-bottom:14px;border-bottom:1px solid #334155;">
              <label style="display:flex;align-items:center;gap:8px;cursor:pointer;margin-bottom:8px;">
                <input type="checkbox" name="target_total_enabled" value="1" {% if cfg.target_total_enabled %}checked{% endif %} style="width:auto;margin:0;">
                <span><b>Đặt tổng điểm cho lượt tung tiếp theo</b> (tự tắt sau 1 lượt ra đúng tổng)</span>
              </label>
              <label>Tổng điểm mong muốn (từ 3 đến 18)</label>
              <input type="number" name="target_total_value" min="3" max="18" value="{{ cfg.target_total_value }}" style="max-width:200px;">
            </div>

            <p style="color:#94a3b8;font-size:13px;margin-bottom:10px;">
              <b>Tỷ lệ trọng số từng mặt (1 – 6):</b> Mặc định mỗi mặt là 10 (đều nhau). Số càng lớn thì mặt đó càng dễ ra.
            </p>
            <div class="grid-6">
              <div><label>Mặt 1</label><input type="number" name="w1" min="0" value="{{ cfg.w1 }}"></div>
              <div><label>Mặt 2</label><input type="number" name="w2" min="0" value="{{ cfg.w2 }}"></div>
              <div><label>Mặt 3</label><input type="number" name="w3" min="0" value="{{ cfg.w3 }}"></div>
              <div><label>Mặt 4</label><input type="number" name="w4" min="0" value="{{ cfg.w4 }}"></div>
              <div><label>Mặt 5</label><input type="number" name="w5" min="0" value="{{ cfg.w5 }}"></div>
              <div><label>Mặt 6</label><input type="number" name="w6" min="0" value="{{ cfg.w6 }}"></div>
            </div>

            <div style="margin-top:10px;padding-top:14px;border-top:1px solid #334155;">
              <label style="display:flex;align-items:center;gap:8px;cursor:pointer;margin-bottom:8px;">
                <input type="checkbox" name="queue_enabled" value="1" {% if cfg.queue_enabled %}checked{% endif %} style="width:auto;margin:0;">
                <span>Bật cầu sắp xếp theo từng bộ 3 số (đã chạy {{ cfg.queue_index }} / {{ seq|length }} lượt cầu)</span>
              </label>
              <label>Danh sách bộ 3 số theo thứ tự (ví dụ: 1-2-3, 6-6-6, 4-5-6 hoặc 123, 666)</label>
              <textarea name="queue_raw" rows="3" placeholder="1-2-3, 6-6-6, 3-4-5">{{ cfg.queue_raw or '' }}</textarea>
            </div>

            <div style="display:flex;gap:12px;flex-wrap:wrap;">
              <button type="submit">Lưu cấu hình</button>
              <button type="submit" name="action" value="reset_queue" class="btn-sound">Chạy lại cầu từ đầu</button>
            </div>
          </form>
        </div>

        <div class="card">
          <h2 style="margin-bottom:12px;">Danh sách tài khoản đã lưu ({{ users|length }})</h2>
          <table>
            <thead><tr><th>ID</th><th>Tài khoản (Gmail)</th><th>Xác thực</th><th>Số lần tung</th><th>Ngày tạo</th></tr></thead>
            <tbody>
              {% for item in user_rows %}
                <tr>
                  <td>{{ item.u.id }}</td>
                  <td><b>{{ item.u.email }}</b></td>
                  <td>{{ 'Đã xác thực' if item.u.is_verified else 'Chưa OTP' }}</td>
                  <td>{{ item.cnt }}</td>
                  <td>{{ item.u.created_at }}</td>
                </tr>
              {% endfor %}
            </tbody>
          </table>
        </div>

        <div class="card">
          <h2 style="margin-bottom:12px;">Lịch sử tung xúc xắc toàn hệ thống (50 lượt gần nhất)</h2>
          <table>
            <thead><tr><th>Phiên</th><th>Tài khoản</th><th>3 quân</th><th>Tổng</th><th>Thời gian</th></tr></thead>
            <tbody>
              {% for r in rolls %}
                <tr>
                  <td>#{{ r.id }}</td>
                  <td>{{ r.user.email }}</td>
                  <td><b>{{ r.d1 }} - {{ r.d2 }} - {{ r.d3 }}</b></td>
                  <td><b style="color:#fbbf24;">{{ r.total }}</b></td>
                  <td>{{ r.created_at }}</td>
                </tr>
              {% endfor %}
            </tbody>
          </table>
        </div>
        """,
        cfg=cfg,
        seq=seq,
        users=users,
        user_rows=user_rows,
        rolls=rolls,
    )
    return render_template_string(BASE_HTML, content=body, user=current_user())


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
