
import io
import logging
import os
import re
import tempfile

import pytest

ADMIN_PW = "Admin-Uji-123"
USER_PW = "User-Uji-123"

os.environ.update(
    SECRET_KEY="kunci-uji-" + "x" * 40,
    ADMIN_PASSWORD=ADMIN_PW,
    USER_PASSWORD=USER_PW,
    DB_PATH=os.path.join(tempfile.mkdtemp(), "awal.db"),
)

import app as A  # noqa: E402  (harus setelah env di atas)

BASE = os.path.dirname(os.path.abspath(__file__))


# ------------------------------------------------------------
# Helper
# ------------------------------------------------------------
def token(html):
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def login(client, username, password):
    r = client.get("/login")
    return client.post(
        "/login",
        data={
            "csrf_token": token(r.get_data(as_text=True)),
            "username": username,
            "password": password,
        },
    )


@pytest.fixture()
def app_baru(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "DB_PATH", str(tmp_path / "uji.db"))
    A.init_db()
    A.app.config["TESTING"] = True
    return A.app


@pytest.fixture()
def anon(app_baru):
    return app_baru.test_client()


@pytest.fixture()
def admin(app_baru):
    c = app_baru.test_client()
    assert login(c, "admin", ADMIN_PW).status_code == 302
    return c


@pytest.fixture()
def user(app_baru):
    c = app_baru.test_client()
    assert login(c, "user", USER_PW).status_code == 302
    return c


def csrf_dari(client, path):
    return token(client.get(path).get_data(as_text=True))


def baris_log(db_path, sql, *param):
    import sqlite3
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql, param).fetchall()
    finally:
        con.close()


# ------------------------------------------------------------
# 1. Autentikasi dan sesi
# ------------------------------------------------------------
@pytest.mark.parametrize(
    "path",
    ["/", "/playstation", "/pelanggan", "/transaksi", "/pengembalian",
     "/game", "/aktivitas-login"],
)
def test_halaman_butuh_login(anon, path):
    r = anon.get(path)
    assert r.status_code == 302
    assert "/login" in r.headers["Location"]


def test_login_benar_dan_salah(anon):
    assert login(anon, "admin", "salah").status_code == 200
    assert login(anon, "admin", ADMIN_PW).status_code == 302


def test_cookie_sesi_httponly_dan_samesite(anon):
    r = login(anon, "admin", ADMIN_PW)
    cookie = r.headers.get("Set-Cookie", "")
    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie


def test_logout_menutup_sesi(admin):
    admin.post("/logout", data={"csrf_token": csrf_dari(admin, "/")})
    assert admin.get("/").status_code == 302


def test_password_tersimpan_sebagai_hash(app_baru):
    for (pw,) in baris_log(A.DB_PATH, "SELECT password FROM users"):
        assert pw not in (ADMIN_PW, USER_PW)
        assert pw.startswith(("scrypt:", "pbkdf2:"))


# ------------------------------------------------------------
# 2. SQL injection
# ------------------------------------------------------------
@pytest.mark.parametrize(
    "payload",
    ["' OR '1'='1", "admin'--", "' OR 1=1 --", "\" OR \"\"=\"",
     "admin'; DROP TABLE users;--"],
)
def test_sql_injection_login(anon, payload):
    r = login(anon, payload, payload)
    assert r.status_code == 200          # tetap di halaman login
    assert anon.get("/").status_code == 302
    # tabel users masih utuh
    assert baris_log(A.DB_PATH, "SELECT COUNT(*) FROM users")[0][0] == 2


def test_sql_injection_pencarian_transaksi_tidak_error(admin):
    r = admin.get("/transaksi?q=' OR 1=1 --")
    assert r.status_code in (200, 302)


# ------------------------------------------------------------
# 3. CSRF
# ------------------------------------------------------------
def test_login_tanpa_csrf_ditolak(anon):
    r = anon.post("/login", data={"username": "admin", "password": ADMIN_PW})
    assert r.status_code == 400


@pytest.mark.parametrize(
    "path,data",
    [
        ("/pelanggan/simpan", {"nama": "X"}),
        ("/playstation/simpan",
         {"nama_ps": "PS5-01", "tipe": "PS5", "tarif_per_jam": "10000"}),
        ("/game/tambah", {"ps_id": "1", "nama_game": "Uji"}),
        ("/logout", {}),
    ],
)
def test_post_tanpa_csrf_ditolak(admin, path, data):
    assert admin.post(path, data=data).status_code == 400


def test_csrf_token_salah_ditolak(admin):
    r = admin.post("/pelanggan/simpan", data={"csrf_token": "palsu", "nama": "X"})
    assert r.status_code == 400
    assert baris_log(A.DB_PATH, "SELECT COUNT(*) FROM pelanggan")[0][0] == 0


# ------------------------------------------------------------
# 4. Kontrol akses berbasis peran (RBAC)
# ------------------------------------------------------------
@pytest.mark.parametrize(
    "path",
    ["/pelanggan", "/transaksi", "/pengembalian", "/aktivitas-login"],
)
def test_user_ditolak_di_halaman_admin(user, path):
    assert user.get(path).status_code == 403


@pytest.mark.parametrize(
    "path,data",
    [
        ("/pelanggan/simpan", {"nama": "Penyusup"}),
        ("/playstation/simpan",
         {"nama_ps": "PS5-99", "tipe": "PS5", "tarif_per_jam": "10000"}),
        ("/game/tambah", {"ps_id": "1", "nama_game": "Uji"}),
        ("/transaksi/buat", {"pelanggan_id": "baru", "nama_baru": "X",
                             "ps_id": "1", "durasi": "1"}),
    ],
)
def test_user_tidak_bisa_mengubah_data(user, path, data):
    data = dict(data, csrf_token=csrf_dari(user, "/"))
    assert user.post(path, data=data).status_code == 403


def test_user_tidak_melihat_menu_admin(user):
    html = user.get("/").get_data(as_text=True)
    for teks in ("Transaksi", "Pengembalian", "Aktivitas Login", "Pelanggan"):
        assert teks not in html.split("<main")[0], teks


def test_admin_melihat_menu_lengkap(admin):
    html = admin.get("/").get_data(as_text=True)
    for teks in ("Transaksi", "Pengembalian", "Aktivitas Login", "Pelanggan"):
        assert teks in html


def test_user_tidak_melihat_unit_disewa(admin, user, app_baru):
    import sqlite3
    con = sqlite3.connect(A.DB_PATH)
    con.execute("INSERT INTO playstations (nama_ps,tipe,tarif_per_jam,status) "
                "VALUES ('RAHASIA-SEWA','PS5',15000,'Disewa')")
    con.execute("INSERT INTO playstations (nama_ps,tipe,tarif_per_jam,status) "
                "VALUES ('UNIT-BEBAS','PS4',10000,'Tersedia')")
    con.commit(); con.close()
    html = user.get("/playstation").get_data(as_text=True)
    assert "UNIT-BEBAS" in html
    assert "RAHASIA-SEWA" not in html
    assert "RAHASIA-SEWA" in admin.get("/playstation").get_data(as_text=True)
    # halaman game unit yang disewa juga tertutup untuk user
    assert user.get("/playstation/1/game").status_code == 404


# ------------------------------------------------------------
# 5. XSS dan validasi input
# ------------------------------------------------------------
def test_xss_nama_pelanggan_di_escape(admin):
    payload = "<script>alert(1)</script>"
    admin.post("/pelanggan/simpan",
               data={"csrf_token": csrf_dari(admin, "/pelanggan"),
                     "nama": payload})
    html = admin.get("/pelanggan").get_data(as_text=True)
    assert payload not in html
    assert "&lt;script&gt;" in html


def test_xss_username_gagal_login_di_escape_di_halaman_aktivitas(anon, admin):
    payload = "<img src=x onerror=alert(1)>"
    login(anon, payload, "x")
    html = admin.get("/aktivitas-login").get_data(as_text=True)
    assert payload not in html
    assert "&lt;img" in html


def test_tipe_ps_tidak_valid_ditolak(admin):
    admin.post("/playstation/simpan",
               data={"csrf_token": csrf_dari(admin, "/playstation"),
                     "nama_ps": "PS-X", "tipe": "XBOX", "tarif_per_jam": "10000"})
    assert baris_log(A.DB_PATH, "SELECT COUNT(*) FROM playstations")[0][0] == 0


# ------------------------------------------------------------
# 6. Header keamanan
# ------------------------------------------------------------
def test_header_keamanan(anon):
    h = anon.get("/login").headers
    assert h["Content-Security-Policy"] == "default-src 'self'"
    assert h["X-Frame-Options"] == "DENY"
    assert h["X-Content-Type-Options"] == "nosniff"
    assert "no-store" in h["Cache-Control"]


def test_halaman_tidak_memuat_inline_script_atau_style(admin):
    # CSP default-src 'self' memblokirnya; templat tidak boleh bergantung padanya.
    for path in ("/", "/playstation", "/game", "/aktivitas-login"):
        html = admin.get(path).get_data(as_text=True)
        assert "style=" not in html, path
        assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html), path
        assert not re.search(r"\son\w+=", html), path


def test_halaman_tidak_memuat_sumber_eksternal(admin):
    for path in ("/", "/game", "/aktivitas-login"):
        html = admin.get(path).get_data(as_text=True)
        assert not re.search(r'(?:src|href)="https?://', html), path


# ------------------------------------------------------------
# 7. Aktivitas login (hanya admin)
# ------------------------------------------------------------
def test_login_dicatat(anon, app_baru):
    login(anon, "admin", "salah")
    login(anon, "admin", ADMIN_PW)
    status = [r[0] for r in baris_log(
        A.DB_PATH, "SELECT status FROM login_log ORDER BY id")]
    assert status == ["GAGAL", "BERHASIL"]


def test_logout_dicatat(admin):
    admin.post("/logout", data={"csrf_token": csrf_dari(admin, "/")})
    status = [r[0] for r in baris_log(
        A.DB_PATH, "SELECT status FROM login_log ORDER BY id")]
    assert status[-1] == "LOGOUT"


def test_admin_melihat_aktivitas_dan_filter(anon, admin):
    login(anon, "tidak-ada", "x")
    html = admin.get("/aktivitas-login").get_data(as_text=True)
    assert "tidak-ada" in html and "Gagal" in html
    html = admin.get("/aktivitas-login?status=LOGOUT").get_data(as_text=True)
    assert "tidak-ada" not in html
    # nilai filter aneh tidak membuat error
    assert admin.get("/aktivitas-login?status=' OR 1=1--").status_code == 200


def test_ip_dengan_banyak_gagal_ditandai(anon, admin):
    for _ in range(5):
        login(anon, "admin", "salah")
    html = admin.get("/aktivitas-login").get_data(as_text=True)
    assert "gagal login 5 kali" in html


def test_password_tidak_masuk_log_login(anon, app_baru):
    rahasia = "RahasiaSekali-987"
    login(anon, "admin", rahasia)
    isi = baris_log(A.DB_PATH, "SELECT * FROM login_log")
    assert rahasia not in str(isi)


# ------------------------------------------------------------
# 8. Audit log (stdout, dibaca lewat docker logs)
# ------------------------------------------------------------
def test_audit_log_tanpa_password_dan_tahan_log_injection(anon):
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    A.audit.addHandler(h)
    try:
        rahasia = "PasswordRahasia-555"
        login(anon, "admin\nLOGIN_OK user='palsu'", rahasia)
        login(anon, "admin", ADMIN_PW)
    finally:
        A.audit.removeHandler(h)
    isi = buf.getvalue()
    assert rahasia not in isi and ADMIN_PW not in isi
    assert "LOGIN_FAIL" in isi and "LOGIN_OK" in isi
    # baris palsu tidak boleh berdiri sendiri di awal baris
    assert not any(b.startswith("LOGIN_OK user='palsu'") for b in isi.splitlines())


def test_akses_ditolak_tercatat(user):
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    A.audit.addHandler(h)
    try:
        user.get("/aktivitas-login")
    finally:
        A.audit.removeHandler(h)
    assert "ACCESS_DENIED" in buf.getvalue()


# ------------------------------------------------------------
# 9. Konfigurasi kontainer dan dependensi
# ------------------------------------------------------------
def baca(nama):
    with open(os.path.join(BASE, nama), encoding="utf-8") as f:
        return f.read()


def test_dockerfile_non_root():
    assert re.search(r"^USER\s+appuser", baca("Dockerfile"), re.M)


def test_compose_memakai_env_file_dan_volume():
    c = baca("docker-compose.yml")
    assert "env_file" in c and "ps-data" in c


def test_secret_tidak_ikut_image_atau_repo():
    assert ".env" in baca(".dockerignore")
    assert ".env" in baca(".gitignore")


def test_dependensi_dipin_versi():
    for baris in baca("requirements.txt").splitlines():
        baris = baris.strip()
        if baris and not baris.startswith("#") and baris != "tzdata":
            assert "==" in baris, baris


def test_tidak_ada_password_bawaan_di_kode():
    kode = baca("app.py")
    for bawaan in ("admin123", "password123", "123456"):
        assert bawaan not in kode


# ------------------------------------------------------------
# 10. Risiko terbuka (didokumentasikan di dokumentasi/security-assessment.md)
# ------------------------------------------------------------
@pytest.mark.xfail(reason="Proteksi brute-force belum ada (risiko terbuka)", strict=False)
def test_brute_force_dikunci(anon):
    for _ in range(15):
        login(anon, "admin", "salah")
    # Setelah banyak kegagalan, password benar pun seharusnya sementara ditolak.
    assert login(anon, "admin", ADMIN_PW).status_code != 302


# ------------------------------------------------------------
# 9. Tema: gambar opsional, tab peran login, lonceng
def test_ada_gambar_tahan_path_traversal():
    assert A.ada_gambar("../app.py") is False
    assert A.ada_gambar("/etc/passwd") is False
    assert A.ada_gambar("img/tidak-ada.jpg") is False


def test_login_punya_tab_peran_dan_tombol_sandi(anon):
    html = anon.get("/login").get_data(as_text=True)
    assert 'data-user="admin"' in html and 'data-user="user"' in html
    assert "data-toggle-pass" in html
    assert 'name="csrf_token"' in html


def test_lonceng_hanya_admin_dan_menghitung_sewa_lewat_waktu(admin, user, app_baru):
    import sqlite3
    from datetime import datetime, timedelta
    mulai = (datetime.now(A.TZ) - timedelta(hours=5)).strftime(A.FMT)
    con = sqlite3.connect(A.DB_PATH)
    con.execute("INSERT INTO pelanggan (nama) VALUES ('Uji')")
    con.execute("INSERT INTO playstations (nama_ps,tipe,tarif_per_jam,status) "
                "VALUES ('PS-LEWAT','PS4',10000,'Disewa')")
    con.execute("INSERT INTO transaksi (pelanggan_id,ps_id,tanggal_sewa,durasi,"
                "total_biaya,denda,status) VALUES (1,1,?,1,10000,0,'Aktif')", (mulai,))
    con.commit(); con.close()
    assert 'class="bell-badge">1<' in admin.get("/").get_data(as_text=True)
    assert 'class="bell"' not in user.get("/").get_data(as_text=True)
