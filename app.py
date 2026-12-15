import logging
import math
import os
import secrets
import sqlite3
import sys

from datetime import datetime, timedelta
from functools import wraps
from zoneinfo import ZoneInfo

from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from werkzeug.security import (
    check_password_hash,
    generate_password_hash,
)


# ============================================================
# KONFIGURASI APLIKASI
# ============================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DB_PATH = os.environ.get(
    "DB_PATH",
    os.path.join(BASE_DIR, "database.db")
)

DENDA_PER_JAM = int(os.environ.get("DENDA_PER_JAM", "5000"))

try:
    TZ = ZoneInfo(os.environ.get("APP_TZ") or "Asia/Jakarta")
except Exception:
    print("[init] APP_TZ tidak valid, memakai Asia/Jakarta", flush=True)
    TZ = ZoneInfo("Asia/Jakarta")

FMT = "%Y-%m-%dT%H:%M"


# ============================================================
# AUDIT LOG (monitoring)
# Ditulis ke stdout, sehingga terbaca lewat `docker logs`.
# Tidak pernah mencatat password. Nilai dari pengguna dicatat
# dengan !r supaya karakter baris baru tidak bisa memalsukan log.
# ============================================================

audit = logging.getLogger("ps_rental.audit")
audit.setLevel(logging.INFO)
audit.propagate = False

if not audit.handlers:
    _audit_handler = logging.StreamHandler(sys.stdout)
    _audit_handler.setFormatter(
        logging.Formatter("%(asctime)s AUDIT %(levelname)s %(message)s")
    )
    audit.addHandler(_audit_handler)


def audit_ctx():
    return (
        f"user={session.get('username', '-')!r} "
        f"role={session.get('role', '-')} "
        f"ip={request.remote_addr} "
        f"method={request.method} path={request.path!r}"
    )

app = Flask(__name__)

app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=2),
)


# ============================================================
# DATABASE
# ============================================================

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")

    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)

    if db is not None:
        db.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('ADMIN', 'USER'))
);

CREATE TABLE IF NOT EXISTS playstations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nama_ps TEXT NOT NULL,
    tipe TEXT NOT NULL,
    tarif_per_jam INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'Tersedia'
        CHECK (status IN ('Tersedia', 'Disewa', 'Maintenance'))
);

CREATE TABLE IF NOT EXISTS ps_games (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ps_id INTEGER NOT NULL
        REFERENCES playstations(id) ON DELETE CASCADE,
    nama_game TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS pelanggan (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nama TEXT NOT NULL,
    no_telepon TEXT,
    alamat TEXT
);

CREATE TABLE IF NOT EXISTS transaksi (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pelanggan_id INTEGER NOT NULL REFERENCES pelanggan(id),
    ps_id INTEGER NOT NULL REFERENCES playstations(id),
    game TEXT,
    tanggal_sewa TEXT NOT NULL,
    durasi INTEGER NOT NULL,
    total_biaya INTEGER NOT NULL,
    denda INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'Aktif'
        CHECK (status IN ('Aktif', 'Selesai', 'Dibatalkan')),
    tanggal_kembali TEXT
);

CREATE TABLE IF NOT EXISTS login_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    waktu TEXT NOT NULL,
    username TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('BERHASIL', 'GAGAL', 'LOGOUT')),
    ip TEXT,
    user_agent TEXT
);

CREATE INDEX IF NOT EXISTS idx_login_log_waktu ON login_log (waktu);
"""


# ============================================================
# KATALOG GAME DEFAULT
# ============================================================

DEFAULT_GAMES = {
    "PS1": [
        "Tekken 3",
        "Crash Bandicoot 3: Warped",
        "Resident Evil 2",
    ],

    "PS2": [
        "Grand Theft Auto: San Andreas",
        "God of War II",
        "Pro Evolution Soccer 6",
    ],

    "PS3": [
        "Grand Theft Auto V",
        "The Last of Us",
        "God of War III",
    ],

    "PS4": [
        "Marvel's Spider-Man",
        "God of War (2018)",
        "Ghost of Tsushima",
    ],

    "PS5": [
        "Marvel's Spider-Man 2",
        "Astro Bot",
        "God of War Ragnarök",
    ],
}


# Seri PlayStation yang diizinkan (PS1 sampai PS5)
SERI = tuple(DEFAULT_GAMES)


def normalisasi_seri(tipe):
    return tipe.strip().upper().replace(" ", "")


def get_default_games(tipe):
    return DEFAULT_GAMES.get(normalisasi_seri(tipe), [])


def tambah_game_default(db, ps_id, tipe):
    games = get_default_games(tipe)

    for game in games:
        db.execute(
            """
            INSERT INTO ps_games (ps_id, nama_game)
            VALUES (?, ?)
            """,
            (ps_id, game)
        )


# ============================================================
# INISIALISASI DATABASE DAN MIGRASI
# ============================================================

def init_db():
    os.makedirs(
        os.path.dirname(DB_PATH) or ".",
        exist_ok=True
    )

    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row

    try:
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(SCHEMA)

        # Migrasi: tambah kolom game pada tabel transaksi (database lama)
        kolom_transaksi = [
            r["name"] for r in db.execute("PRAGMA table_info(transaksi)")
        ]

        if "game" not in kolom_transaksi:
            db.execute("ALTER TABLE transaksi ADD COLUMN game TEXT")

        # Akun default: password selalu disamakan dengan .env
        akun_default = (
            ("admin", "ADMIN", "ADMIN_PASSWORD"),
            ("user", "USER", "USER_PASSWORD"),
        )

        for username, role, env_name in akun_default:
            password = os.environ.get(env_name)
            row = db.execute(
                "SELECT id, password FROM users WHERE username = ?",
                (username,)
            ).fetchone()

            if row is None:
                if not password:
                    password = secrets.token_urlsafe(10)
                    print(
                        f"[init] {env_name} tidak diset. "
                        f"Password sementara '{username}': {password}",
                        flush=True
                    )
                db.execute(
                    "INSERT INTO users (username, password, role) VALUES (?, ?, ?)",
                    (username, generate_password_hash(password), role)
                )
            elif password and not check_password_hash(row["password"], password):
                db.execute(
                    "UPDATE users SET password = ? WHERE id = ?",
                    (generate_password_hash(password), row["id"])
                )

        # Migrasi katalog game untuk unit PlayStation lama
        existing_units = db.execute(
            "SELECT id, tipe FROM playstations"
        ).fetchall()

        for unit in existing_units:
            jumlah_game = db.execute(
                """
                SELECT COUNT(*)
                FROM ps_games
                WHERE ps_id = ?
                """,
                (unit["id"],)
            ).fetchone()[0]

            if jumlah_game == 0:
                tambah_game_default(
                    db,
                    unit["id"],
                    unit["tipe"]
                )

        db.commit()

    finally:
        db.close()


# ============================================================
# HELPER DAN FORMAT DATA
# ============================================================

def now():
    return datetime.now(TZ).replace(
        tzinfo=None,
        second=0,
        microsecond=0
    )


@app.template_filter("rupiah")
def rupiah(value):
    return "Rp" + f"{int(value or 0):,}".replace(",", ".")


def _int(value, minimum=0, maximum=10_000_000):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None

    return number if minimum <= number <= maximum else None


# ============================================================
# CSRF PROTECTION
# ============================================================

def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)

    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def check_csrf():
    if request.method == "POST":
        sent = request.form.get("csrf_token", "")

        if not sent or not secrets.compare_digest(
            sent,
            session.get("csrf", "")
        ):
            abort(400, "Token CSRF tidak valid.")


# ============================================================
# TEMA: gambar opsional dan notifikasi lonceng
# ============================================================

def ada_gambar(path):
    """True bila file ada di folder static/ (mis. img/login-bg.jpg)."""
    aman = os.path.normpath(path)

    if aman.startswith("..") or os.path.isabs(aman):
        return False

    return os.path.isfile(os.path.join(BASE_DIR, "static", aman))


def hitung_lewat_waktu():
    """Jumlah transaksi aktif yang sudah melewati batas sewa."""
    sekarang = datetime.now(TZ)
    jumlah = 0

    for t in get_db().execute(
        "SELECT tanggal_sewa, durasi FROM transaksi WHERE status = 'Aktif'"
    ):
        try:
            selesai = (
                datetime.strptime(t["tanggal_sewa"], FMT).replace(tzinfo=TZ)
                + timedelta(hours=t["durasi"])
            )
        except (ValueError, TypeError):
            continue

        if selesai < sekarang:
            jumlah += 1

    return jumlah


@app.context_processor
def tema():
    lewat = 0

    if session.get("role") == "ADMIN":
        try:
            lewat = hitung_lewat_waktu()
        except Exception:
            audit.exception("NOTIF_ERROR")

    return {"ada_gambar": ada_gambar, "lewat_waktu": lewat}


# ============================================================
# SECURITY HEADERS
# ============================================================

@app.after_request
def security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Content-Security-Policy"] = "default-src 'self'"
    resp.headers["Cache-Control"] = "no-store"

    return resp


# ============================================================
# AUTENTIKASI DAN HAK AKSES
# ============================================================

def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))

        return view(*args, **kwargs)

    return wrapped


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if session.get("role") != "ADMIN":
            abort(403)

        return view(*args, **kwargs)

    return wrapped


# ============================================================
# ERROR HANDLER
# ============================================================

@app.errorhandler(403)
def forbidden(_e):
    audit.warning("ACCESS_DENIED %s", audit_ctx())
    return render_template(
        "error.html",
        kode=403,
        pesan="Anda tidak punya hak akses ke halaman ini."
    ), 403


@app.errorhandler(404)
def not_found(_e):
    return render_template(
        "error.html",
        kode=404,
        pesan="Halaman tidak ditemukan."
    ), 404


@app.errorhandler(400)
def bad_request(e):
    audit.warning(
        "BAD_REQUEST %s detail=%r",
        audit_ctx(),
        getattr(e, "description", "")
    )
    return render_template(
        "error.html",
        kode=400,
        pesan=getattr(
            e,
            "description",
            "Permintaan tidak valid."
        )
    ), 400


# ============================================================
# AKTIVITAS LOGIN (hanya admin yang boleh melihat)
# ============================================================

def catat_login(username, status):
    """Simpan satu baris aktivitas login. Gagal mencatat tidak boleh
    menggagalkan login itu sendiri."""
    try:
        db = get_db()
        db.execute(
            """
            INSERT INTO login_log (waktu, username, status, ip, user_agent)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
                (username or "-")[:80],
                status,
                request.remote_addr,
                (request.headers.get("User-Agent") or "-")[:200],
            ),
        )
        db.commit()
    except Exception:
        audit.exception("LOGIN_LOG_ERROR")


# ============================================================
# LOGIN DAN LOGOUT
# ============================================================

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get(
            "username", ""
        ).strip()

        password = request.form.get("password", "")

        row = get_db().execute(
            "SELECT * FROM users WHERE username = ?",
            (username,)
        ).fetchone()

        if row and check_password_hash(
            row["password"],
            password
        ):
            session.clear()
            session.permanent = True

            session["user_id"] = row["id"]
            session["username"] = row["username"]
            session["role"] = row["role"]

            catat_login(row["username"], "BERHASIL")

            audit.info(
                "LOGIN_OK user=%r role=%s ip=%s",
                row["username"],
                row["role"],
                request.remote_addr
            )

            return redirect(url_for("dashboard"))

        catat_login(username, "GAGAL")

        audit.warning(
            "LOGIN_FAIL username=%r ip=%s",
            username,
            request.remote_addr
        )

        flash("Username atau password salah.", "error")

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    if "user_id" in session:
        catat_login(session.get("username"), "LOGOUT")
        audit.info("LOGOUT %s", audit_ctx())

    session.clear()
    return redirect(url_for("login"))


@app.route("/aktivitas-login")
@admin_required
def aktivitas_login():
    db = get_db()

    filter_status = request.args.get("status", "semua")

    if filter_status not in ("semua", "BERHASIL", "GAGAL", "LOGOUT"):
        filter_status = "semua"

    kondisi, param = "", ()

    if filter_status != "semua":
        kondisi, param = "WHERE status = ?", (filter_status,)

    log = db.execute(
        f"SELECT * FROM login_log {kondisi} ORDER BY id DESC LIMIT 200",
        param
    ).fetchall()

    batas = (
        datetime.now(TZ) - timedelta(hours=24)
    ).strftime("%Y-%m-%d %H:%M:%S")

    ringkas = {
        "berhasil": db.execute(
            "SELECT COUNT(*) FROM login_log WHERE status='BERHASIL' AND waktu >= ?",
            (batas,)
        ).fetchone()[0],
        "gagal": db.execute(
            "SELECT COUNT(*) FROM login_log WHERE status='GAGAL' AND waktu >= ?",
            (batas,)
        ).fetchone()[0],
    }

    # IP dengan 5 atau lebih percobaan gagal dalam 24 jam terakhir
    curiga = db.execute(
        """
        SELECT ip, COUNT(*) AS jumlah
        FROM login_log
        WHERE status = 'GAGAL' AND waktu >= ?
        GROUP BY ip
        HAVING COUNT(*) >= 5
        ORDER BY jumlah DESC
        """,
        (batas,)
    ).fetchall()

    return render_template(
        "aktivitas_login.html",
        log=log,
        ringkas=ringkas,
        curiga=curiga,
        filter_status=filter_status
    )


# ============================================================
# DASHBOARD
# ============================================================

@app.route("/")
@login_required
def dashboard():
    db = get_db()

    def count(sql):
        return db.execute(sql).fetchone()[0]

    stat = {
        "total_unit": count(
            "SELECT COUNT(*) FROM playstations"
        ),

        "tersedia": count(
            "SELECT COUNT(*) FROM playstations WHERE status='Tersedia'"
        ),

        "disewa": count(
            "SELECT COUNT(*) FROM playstations WHERE status='Disewa'"
        ),

        "maintenance": count(
            "SELECT COUNT(*) FROM playstations WHERE status='Maintenance'"
        ),

        "total_transaksi": count(
            "SELECT COUNT(*) FROM transaksi"
        ),

        "aktif": count(
            "SELECT COUNT(*) FROM transaksi WHERE status='Aktif'"
        ),
    }

    # ---- Denah unit (tampilan petak dengan hitung mundur) ----
    baris = db.execute(
        """
        SELECT p.id, p.nama_ps, p.tipe, p.tarif_per_jam, p.status,
               t.tanggal_sewa, t.durasi, t.game, pel.nama AS pelanggan
        FROM playstations p
        LEFT JOIN transaksi t
               ON t.ps_id = p.id AND t.status = 'Aktif'
        LEFT JOIN pelanggan pel ON pel.id = t.pelanggan_id
        ORDER BY p.id
        """
    ).fetchall()

    def ke_ms(teks):
        return int(
            datetime.strptime(teks, FMT)
            .replace(tzinfo=TZ)
            .timestamp() * 1000
        )

    unit_denah = []

    for b in baris:
        if session["role"] != "ADMIN" and b["status"] == "Disewa":
            continue

        u = dict(b)
        u["mulai_ms"] = u["selesai_ms"] = None

        if u["status"] == "Disewa" and u["tanggal_sewa"]:
            u["mulai_ms"] = ke_ms(u["tanggal_sewa"])
            u["selesai_ms"] = u["mulai_ms"] + u["durasi"] * 3600000

        unit_denah.append(u)

    zona = []

    for judul, seri in (
        ("Zona Ultra", ("PS5",)),
        ("Zona Reguler", ("PS4",)),
        ("Zona Retro", ("PS3", "PS2", "PS1")),
    ):
        isi = [u for u in unit_denah if u["tipe"] in seri]
        if isi:
            zona.append({"judul": judul, "seri": " / ".join(seri), "unit": isi})

    pendapatan = None

    if session["role"] == "ADMIN":
        hari_ini = now().strftime("%Y-%m-%d")
        pendapatan = db.execute(
            """
            SELECT COALESCE(SUM(total_biaya + denda), 0)
            FROM transaksi
            WHERE status = 'Selesai' AND tanggal_kembali LIKE ?
            """,
            (hari_ini + "%",)
        ).fetchone()[0]

    return render_template(
        "dashboard.html",
        stat=stat,
        zona=zona,
        pendapatan=pendapatan,
        now_ms=int(datetime.now(TZ).timestamp() * 1000),
        denda_per_jam=DENDA_PER_JAM
    )


# ============================================================
# MANAJEMEN PLAYSTATION
# ============================================================

@app.route("/playstation")
@login_required
def playstation():
    db = get_db()

    if session["role"] == "ADMIN":
        unit = db.execute(
            "SELECT * FROM playstations ORDER BY id"
        ).fetchall()
    else:
        # USER hanya melihat unit Tersedia dan Maintenance
        unit = db.execute(
            """
            SELECT * FROM playstations
            WHERE status IN ('Tersedia', 'Maintenance')
            ORDER BY id
            """
        ).fetchall()

    edit = None

    if session["role"] == "ADMIN" and request.args.get("edit"):
        edit = db.execute(
            "SELECT * FROM playstations WHERE id = ?",
            (request.args.get("edit"),)
        ).fetchone()

    return render_template(
        "playstation.html",
        unit=unit,
        edit=edit
    )


@app.route("/playstation/simpan", methods=["POST"])
@admin_required
def playstation_simpan():
    f = request.form

    nama = f.get("nama_ps", "").strip()
    tipe = normalisasi_seri(f.get("tipe", ""))

    tarif = _int(
        f.get("tarif_per_jam"),
        1000
    )

    status = f.get("status", "Tersedia")

    if (
        not nama
        or tipe not in SERI
        or tarif is None
        or status not in ("Tersedia", "Maintenance")
    ):
        flash(
            "Data PS tidak valid (tipe harus " + " / ".join(SERI) + ").",
            "error"
        )
        return redirect(url_for("playstation"))

    db = get_db()
    ps_id = f.get("id")

    if ps_id:
        row = db.execute(
            "SELECT status FROM playstations WHERE id = ?",
            (ps_id,)
        ).fetchone()

        if row is None:
            abort(404)

        if row["status"] == "Disewa":
            status = "Disewa"

        db.execute(
            """
            UPDATE playstations
            SET nama_ps = ?,
                tipe = ?,
                tarif_per_jam = ?,
                status = ?
            WHERE id = ?
            """,
            (nama, tipe, tarif, status, ps_id)
        )

        flash("Data PS diperbarui.", "ok")

    else:
        cur = db.execute(
            """
            INSERT INTO playstations
            (nama_ps, tipe, tarif_per_jam, status)
            VALUES (?, ?, ?, ?)
            """,
            (nama, tipe, tarif, status)
        )

        ps_id_baru = cur.lastrowid

        tambah_game_default(
            db,
            ps_id_baru,
            tipe
        )

        flash(
            "Unit PS dan katalog game berhasil ditambahkan.",
            "ok"
        )

    db.commit()

    return redirect(url_for("playstation"))


@app.route("/playstation/<int:ps_id>/hapus", methods=["POST"])
@admin_required
def playstation_hapus(ps_id):
    db = get_db()

    dipakai = db.execute(
        """
        SELECT COUNT(*)
        FROM transaksi
        WHERE ps_id = ?
        """,
        (ps_id,)
    ).fetchone()[0]

    if dipakai:
        flash(
            "Unit tidak bisa dihapus karena sudah punya riwayat transaksi.",
            "error"
        )
    else:
        db.execute(
            "DELETE FROM playstations WHERE id = ?",
            (ps_id,)
        )

        db.commit()

        flash("Unit PS dihapus.", "ok")

    return redirect(url_for("playstation"))


# ============================================================
# KATALOG GAME
# ============================================================

@app.route("/game")
@login_required
def game():
    db = get_db()

    unit = db.execute(
        "SELECT * FROM playstations ORDER BY tipe, id"
    ).fetchall()

    rows = db.execute(
        "SELECT * FROM ps_games ORDER BY nama_game"
    ).fetchall()

    per_unit = {}
    for r in rows:
        per_unit.setdefault(r["ps_id"], []).append(r)

    # Kelompokkan per seri (PS1..PS5); game unik per seri
    seri = {}
    for u in unit:
        grup = seri.setdefault(u["tipe"], {"unit": [], "games": {}})
        grup["unit"].append(u)
        for g in per_unit.get(u["id"], []):
            grup["games"].setdefault(g["nama_game"], []).append(u["nama_ps"])

    return render_template(
        "game_list.html",
        seri=seri,
        total_game=len(rows)
    )


@app.route("/game/tambah", methods=["POST"])
@admin_required
def game_tambah():
    tipe = request.form.get("tipe", "").strip()
    nama = request.form.get("nama_game", "").strip()[:100]

    if not tipe or not nama:
        flash("Seri dan nama game wajib diisi.", "error")
        return redirect(url_for("game"))

    db = get_db()

    unit = db.execute(
        "SELECT id FROM playstations WHERE tipe = ?", (tipe,)
    ).fetchall()

    if not unit:
        flash("Seri PS tidak ditemukan.", "error")
        return redirect(url_for("game"))

    baru = 0
    for u in unit:
        ada = db.execute(
            "SELECT 1 FROM ps_games WHERE ps_id = ? AND lower(nama_game) = lower(?)",
            (u["id"], nama)
        ).fetchone()

        if not ada:
            db.execute(
                "INSERT INTO ps_games (ps_id, nama_game) VALUES (?, ?)",
                (u["id"], nama)
            )
            baru += 1

    db.commit()

    if baru:
        flash(f"Game '{nama}' ditambahkan ke {tipe}.", "ok")
    else:
        flash(f"Game '{nama}' sudah ada di {tipe}.", "error")

    return redirect(url_for("game"))


@app.route("/game/hapus", methods=["POST"])
@admin_required
def game_hapus():
    tipe = request.form.get("tipe", "").strip()
    nama = request.form.get("nama_game", "").strip()

    db = get_db()

    db.execute(
        """
        DELETE FROM ps_games
        WHERE nama_game = ?
          AND ps_id IN (SELECT id FROM playstations WHERE tipe = ?)
        """,
        (nama, tipe)
    )

    db.commit()
    flash(f"Game '{nama}' dihapus dari {tipe}.", "ok")

    return redirect(url_for("game"))


@app.route("/playstation/<int:ps_id>/game")
@login_required
def playstation_game(ps_id):
    db = get_db()

    ps = db.execute(
        "SELECT * FROM playstations WHERE id = ?",
        (ps_id,)
    ).fetchone()

    if ps is None:
        abort(404)

    if session["role"] != "ADMIN" and ps["status"] == "Disewa":
        abort(404)

    games = db.execute(
        "SELECT * FROM ps_games WHERE ps_id = ? ORDER BY nama_game",
        (ps_id,)
    ).fetchall()

    return render_template("games.html", ps=ps, games=games)


# ============================================================
# MANAJEMEN PELANGGAN
# ============================================================

@app.route("/pelanggan")
@admin_required
def pelanggan():
    db = get_db()

    data = db.execute(
        "SELECT * FROM pelanggan ORDER BY id"
    ).fetchall()

    edit = None

    if request.args.get("edit"):
        edit = db.execute(
            "SELECT * FROM pelanggan WHERE id = ?",
            (request.args.get("edit"),)
        ).fetchone()

    return render_template(
        "pelanggan.html",
        data=data,
        edit=edit
    )


@app.route("/pelanggan/simpan", methods=["POST"])
@admin_required
def pelanggan_simpan():
    f = request.form

    nama = f.get("nama", "").strip()

    if not nama:
        flash("Nama pelanggan wajib diisi.", "error")
        return redirect(url_for("pelanggan"))

    db = get_db()

    if f.get("id"):
        db.execute(
            "UPDATE pelanggan SET nama = ? WHERE id = ?",
            (nama, f.get("id"))
        )

        flash("Data pelanggan diperbarui.", "ok")

    else:
        db.execute(
            "INSERT INTO pelanggan (nama) VALUES (?)",
            (nama,)
        )

        flash("Pelanggan ditambahkan.", "ok")

    db.commit()

    return redirect(url_for("pelanggan"))


@app.route("/pelanggan/<int:pid>/hapus", methods=["POST"])
@admin_required
def pelanggan_hapus(pid):
    db = get_db()

    dipakai = db.execute(
        """
        SELECT COUNT(*)
        FROM transaksi
        WHERE pelanggan_id = ?
        """,
        (pid,)
    ).fetchone()[0]

    if dipakai:
        flash(
            "Pelanggan tidak bisa dihapus karena sudah punya transaksi.",
            "error"
        )
    else:
        db.execute(
            "DELETE FROM pelanggan WHERE id = ?",
            (pid,)
        )

        db.commit()

        flash("Pelanggan dihapus.", "ok")

    return redirect(url_for("pelanggan"))


# ============================================================
# MANAJEMEN TRANSAKSI
# ============================================================

TRX_SQL = """
SELECT
    t.*,
    p.nama AS pelanggan,
    s.nama_ps
FROM transaksi t
JOIN pelanggan p ON p.id = t.pelanggan_id
JOIN playstations s ON s.id = t.ps_id
"""


@app.route("/transaksi")
@admin_required
def transaksi():
    db = get_db()

    data = db.execute(
        TRX_SQL + " ORDER BY t.id DESC"
    ).fetchall()

    pelanggan_list = []
    ps_list = []

    if session["role"] == "ADMIN":
        pelanggan_list = db.execute(
            """
            SELECT id, nama
            FROM pelanggan
            ORDER BY nama
            """
        ).fetchall()

        ps_list = db.execute(
            """
            SELECT *
            FROM playstations
            WHERE status = 'Tersedia'
            ORDER BY nama_ps
            """
        ).fetchall()

    game_list = []

    if session["role"] == "ADMIN":
        # Game dari unit yang Tersedia (difilter per unit di form)
        game_list = db.execute(
            """
            SELECT g.ps_id, g.nama_game
            FROM ps_games g
            JOIN playstations p ON p.id = g.ps_id
            WHERE p.status = 'Tersedia'
            ORDER BY g.nama_game
            """
        ).fetchall()

    return render_template(
        "transaksi.html",
        data=data,
        pelanggan_list=pelanggan_list,
        ps_list=ps_list,
        game_list=game_list
    )


@app.route("/transaksi/buat", methods=["POST"])
@admin_required
def transaksi_buat():
    f = request.form
    db = get_db()

    durasi = _int(
        f.get("durasi"),
        1,
        72
    )

    ps = db.execute(
        "SELECT * FROM playstations WHERE id = ?",
        (f.get("ps_id"),)
    ).fetchone()

    if durasi is None or ps is None:
        flash(
            "Data transaksi tidak valid (durasi 1-72 jam).",
            "error"
        )
        return redirect(url_for("transaksi"))

    if ps["status"] != "Tersedia":
        flash(
            f"Unit {ps['nama_ps']} tidak tersedia "
            f"(status: {ps['status']}).",
            "error"
        )
        return redirect(url_for("transaksi"))

    # Game opsional, tetapi harus ada di katalog unit yang dipilih
    game = f.get("game", "").strip() or None

    if game:
        game_ada = db.execute(
            """
            SELECT 1
            FROM ps_games
            WHERE ps_id = ? AND nama_game = ?
            """,
            (ps["id"], game)
        ).fetchone()

        if not game_ada:
            flash(
                f"Game '{game}' tidak ada di unit {ps['nama_ps']}.",
                "error"
            )
            return redirect(url_for("transaksi"))

    pelanggan_id = f.get("pelanggan_id")

    if pelanggan_id == "baru":
        nama = f.get("nama_baru", "").strip()

        if not nama:
            flash(
                "Nama pelanggan baru wajib diisi.",
                "error"
            )
            return redirect(url_for("transaksi"))

        cur = db.execute(
            "INSERT INTO pelanggan (nama) VALUES (?)",
            (nama,)
        )

        pelanggan_id = cur.lastrowid

    elif not db.execute(
        "SELECT 1 FROM pelanggan WHERE id = ?",
        (pelanggan_id,)
    ).fetchone():
        flash("Pelanggan tidak ditemukan.", "error")
        return redirect(url_for("transaksi"))

    total = durasi * ps["tarif_per_jam"]

    db.execute(
        """
        INSERT INTO transaksi
        (
            pelanggan_id,
            ps_id,
            game,
            tanggal_sewa,
            durasi,
            total_biaya,
            status
        )
        VALUES (?, ?, ?, ?, ?, ?, 'Aktif')
        """,
        (
            pelanggan_id,
            ps["id"],
            game,
            now().strftime(FMT),
            durasi,
            total
        )
    )

    db.execute(
        """
        UPDATE playstations
        SET status = 'Disewa'
        WHERE id = ?
        """,
        (ps["id"],)
    )

    db.commit()

    flash(
        f"Transaksi dibuat. Total biaya {rupiah(total)}.",
        "ok"
    )

    return redirect(url_for("transaksi"))


@app.route("/transaksi/<int:tid>/batal", methods=["POST"])
@admin_required
def transaksi_batal(tid):
    db = get_db()

    transaksi_data = db.execute(
        """
        SELECT *
        FROM transaksi
        WHERE id = ? AND status = 'Aktif'
        """,
        (tid,)
    ).fetchone()

    if transaksi_data is None:
        abort(404)

    db.execute(
        """
        UPDATE transaksi
        SET status = 'Dibatalkan'
        WHERE id = ?
        """,
        (tid,)
    )

    db.execute(
        """
        UPDATE playstations
        SET status = 'Tersedia'
        WHERE id = ?
        """,
        (transaksi_data["ps_id"],)
    )

    db.commit()

    flash("Transaksi dibatalkan.", "ok")

    return redirect(url_for("transaksi"))


# ============================================================
# PENGEMBALIAN PLAYSTATION
# ============================================================

@app.route("/pengembalian")
@admin_required
def pengembalian():
    db = get_db()

    aktif = db.execute(
        TRX_SQL + """
        WHERE t.status = 'Aktif'
        ORDER BY t.id
        """
    ).fetchall()

    selesai = db.execute(
        TRX_SQL + """
        WHERE t.status = 'Selesai'
        ORDER BY t.id DESC
        """
    ).fetchall()

    return render_template(
        "pengembalian.html",
        aktif=aktif,
        selesai=selesai,
        sekarang=now().strftime(FMT),
        denda_per_jam=DENDA_PER_JAM
    )


@app.route("/pengembalian/<int:tid>", methods=["POST"])
@admin_required
def pengembalian_proses(tid):
    db = get_db()

    transaksi_data = db.execute(
        """
        SELECT *
        FROM transaksi
        WHERE id = ? AND status = 'Aktif'
        """,
        (tid,)
    ).fetchone()

    if transaksi_data is None:
        abort(404)

    try:
        kembali = datetime.strptime(
            request.form.get("waktu_kembali", ""),
            FMT
        )
    except ValueError:
        flash(
            "Format waktu pengembalian tidak valid.",
            "error"
        )
        return redirect(url_for("pengembalian"))

    sewa = datetime.strptime(
        transaksi_data["tanggal_sewa"],
        FMT
    )

    if kembali < sewa:
        flash(
            "Waktu pengembalian tidak boleh sebelum waktu sewa.",
            "error"
        )
        return redirect(url_for("pengembalian"))

    batas = sewa + timedelta(
        hours=transaksi_data["durasi"]
    )

    denda = 0

    if kembali > batas:
        jam_telat = math.ceil(
            (kembali - batas).total_seconds() / 3600
        )

        denda = jam_telat * DENDA_PER_JAM

    db.execute(
        """
        UPDATE transaksi
        SET status = 'Selesai',
            tanggal_kembali = ?,
            denda = ?
        WHERE id = ?
        """,
        (
            kembali.strftime(FMT),
            denda,
            tid
        )
    )

    db.execute(
        """
        UPDATE playstations
        SET status = 'Tersedia'
        WHERE id = ?
        """,
        (transaksi_data["ps_id"],)
    )

    db.commit()

    flash(
        "Pengembalian diproses. Denda: " + rupiah(denda),
        "ok"
    )

    return redirect(url_for("pengembalian"))


# ============================================================
# MENJALANKAN APLIKASI
# ============================================================

init_db()


if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=5000,
        debug=False
    )

