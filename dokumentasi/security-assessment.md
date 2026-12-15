# Security Assessment: PS Rental Management System

Dokumen ini berisi identifikasi aset, risiko, audit matrix, kontrol keamanan yang diterapkan, analisis Zero Trust, dan jawaban pertanyaan analisis. Semua kontrol yang disebut sebagai "diterapkan" benar-benar ada di kode (`app.py`, `Dockerfile`, `docker-compose.yml`). Bukti pengujian dibahas terpisah.

## 1. Gambaran sistem dan aset

Alur: `Source Code → Dockerfile → Docker Image → Docker Container → Web Application`

| No | Aset | Isi / fungsi | Mengapa penting |
|----|------|--------------|-----------------|
| 1 | Akun pengguna (tabel `users`) | Username, hash password, role | Kunci masuk ke seluruh fitur |
| 2 | Database SQLite (`database.db`) | Data PS, game, pelanggan, transaksi, denda | Data bisnis dan data pribadi pelanggan |
| 3 | Source code dan konfigurasi (`.env`) | `SECRET_KEY`, password awal | Kebocoran memberi akses penuh |
| 4 | Container dan image | Lingkungan yang menjalankan aplikasi | Kompromi container bisa meluas ke host |
| 5 | Sesi login (cookie) | Identitas pengguna yang sedang aktif | Pencurian sesi sama dengan mengambil alih akun |

Hak akses yang dirancang:

| Fitur | ADMIN | USER |
|-------|:-----:|:----:|
| Dashboard | Ya | Ya |
| Daftar PS | Semua status | Hanya Tersedia dan Maintenance |
| Katalog game | Lihat, tambah, hapus | Lihat |
| Transaksi dan riwayat | Lihat, buat, batalkan | Lihat |
| Pengembalian | Proses | Lihat |
| Data pelanggan | Kelola | Tidak ada akses |

## 2. Identifikasi risiko (kondisi sebelum hardening)

| No | Temuan | Risiko | Level |
|----|--------|--------|-------|
| 1 | Tidak ada authentication | User tidak teridentifikasi, siapa pun bisa mengubah data | High |
| 2 | Semua user memiliki akses yang sama | Excessive privilege | High |
| 3 | Password ditulis di source code | Credential leakage (mis. ikut ter-push ke GitHub) | High |
| 4 | Container berjalan sebagai root | Privilege escalation ke host jika container ditembus | Medium |
| 5 | Database dapat diakses langsung | Unauthorized access ke data pelanggan dan transaksi | High |
| 6 | Form tanpa token CSRF | Aksi admin dipicu dari situs lain tanpa sepengetahuan admin | Medium |
| 7 | Dependency lama: Flask 3.0.3 | Kerentanan yang diketahui (`PYSEC-2026-2151`, diperbaiki di Flask 3.1.3, terdeteksi `pip-audit`) | Medium |
| 8 | Tidak ada pencatatan aktivitas | Serangan dan penyalahgunaan tidak terdeteksi | Medium |

## 3. Security Audit Matrix

| No | Asset | Threat | Vulnerability | Risk | Security Control | Status |
|----|-------|--------|---------------|------|------------------|--------|
| 1 | User account | Credential theft | Password disimpan polos atau lemah | High | Password di-hash (`generate_password_hash`, Werkzeug); password awal dari environment variable; `session.clear()` saat login; cookie `HttpOnly` dan `SameSite=Lax`; sesi kedaluwarsa 2 jam | Mitigated (belum ada MFA dan kebijakan password) |
| 2 | Database | Unauthorized access | Tidak ada authorization | High | RBAC lewat decorator `admin_required` (USER mendapat 403); query SQL berparameter; database hanya dapat dijangkau lewat aplikasi (port yang dibuka hanya web), file berada di volume milik `appuser` | Fixed |
| 3 | Source code | Secret leakage | Password hard-code | High | Secret dibaca dari environment variable (`os.environ`); `.env` masuk `.dockerignore` dan `.gitignore`; disediakan `.env.example` tanpa nilai asli | Fixed |
| 4 | Container | Privilege escalation | Berjalan sebagai root | Medium | `USER appuser` (UID 10001, non-root); image `python:3.12-slim` (minimal) | Fixed |
| 5 | API / route | Unauthorized operation | Access control lemah | High | Setiap route dilindungi `login_required` atau `admin_required`; token CSRF wajib di setiap request POST; validasi input di server (angka, daftar nilai yang diizinkan) | Fixed |
| 6 | Dependency | Eksploitasi kerentanan yang diketahui | Flask 3.0.3 rentan | Medium | Upgrade ke Flask 3.1.3; verifikasi dengan `pip-audit` | Fixed |
| 7 | Audit trail | Serangan tidak terdeteksi | Tidak ada log | Medium | Audit log ke stdout (`docker logs`): `LOGIN_OK`, `LOGIN_FAIL`, `LOGOUT`, `ACCESS_DENIED`, `BAD_REQUEST` (termasuk CSRF gagal); password tidak pernah dicatat | Fixed (dasar) |
| 8 | Sesi dan data in transit | Penyadapan atau pencurian sesi | HTTP tanpa TLS, cookie belum `Secure` | Medium | Tidak diterapkan di lingkungan lokal; untuk produksi gunakan reverse proxy HTTPS dan `SESSION_COOKIE_SECURE=True` | Open (diterima untuk praktikum) |
| 9 | Login | Brute force | Tidak ada pembatasan percobaan | Medium | Belum ada; saat ini percobaan gagal hanya tercatat di audit log | Open (pengembangan lanjutan) |

## 4. Security hardening yang diterapkan

**Authentication.** Login memakai username dan password. Password dibandingkan dengan `check_password_hash`, dan hash disimpan di tabel `users`. Setelah login berhasil, sesi lama dibersihkan (`session.clear()`) sebelum identitas baru disimpan, untuk mengurangi risiko session fixation.

**Authorization / RBAC.** Ada dua role. `ADMIN` boleh membuat, membaca, mengubah, dan menghapus data. `USER` hanya membaca. Penegakannya di server, bukan hanya menyembunyikan tombol: route tulis dan halaman pelanggan memakai `admin_required`, sehingga USER yang mengaksesnya langsung lewat URL tetap mendapat 403.

**Least privilege.**
- USER hanya melihat unit PS berstatus Tersedia dan Maintenance, dan tidak dapat membuka daftar game unit yang sedang disewa.
- Proses di dalam container berjalan sebagai `appuser` tanpa hak root.
- Hanya satu port web yang dibuka. SQLite adalah file, bukan layanan jaringan.

**Secret management.** Tidak ada password atau secret di source code. `SECRET_KEY`, `ADMIN_PASSWORD`, dan `USER_PASSWORD` dibaca dari environment variable, yang diteruskan Docker Compose lewat `env_file`. File `.env` dikecualikan dari image (`.dockerignore`) dan dari repository (`.gitignore`).

**Container security.**
- Image dasar minimal: `python:3.12-slim`.
- Non-root user (`appuser`, UID 10001).
- `.dockerignore` menjaga secret, database, dan dokumentasi tidak masuk image.
- Tidak ada secret di dalam image.
- Dependency dipin dan diperiksa kerentanannya dengan `pip-audit`.
- Data database disimpan di volume terpisah (`ps-data`).

**Perlindungan aplikasi web.**
- Token CSRF pada semua request POST.
- Header: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Content-Security-Policy: default-src 'self'`, `Cache-Control: no-store`.
- Auto-escape Jinja (anti XSS) dan query SQL berparameter (anti SQL injection).

**Monitoring / logging.** Aktivitas penting dicatat ke stdout dan dapat dilihat dengan `docker logs ps-rental`. Contoh baris log:

```
2026-12-10 19:25:39,019 AUDIT INFO LOGIN_OK user='admin' role=ADMIN ip=127.0.0.1
2026-12-10 19:25:39,173 AUDIT WARNING LOGIN_FAIL username='admin' ip=127.0.0.1
2026-12-10 19:25:39,241 AUDIT WARNING ACCESS_DENIED user='user' role=USER ip=127.0.0.1 method=GET path='/pelanggan'
2026-12-10 19:25:39,251 AUDIT WARNING BAD_REQUEST user='-' role=- ip=127.0.0.1 method=POST path='/login' detail='Token CSRF tidak valid.'
```

## 5. Zero Trust mini analysis

Prinsip Zero Trust: **jangan percaya otomatis, selalu verifikasi** setiap permintaan, walaupun berasal dari pengguna yang sudah login.

```
User → Authentication → Authorization → Least Privilege → Application → Database
        (siapa kamu?)   (boleh apa?)    (hanya yang perlu)  (proses)      (data)
```

| Prinsip | Penerapan pada aplikasi |
|---------|-------------------------|
| Authentication | Setiap halaman memerlukan login. Tanpa sesi, pengguna dialihkan ke `/login`. |
| Authorization | Setiap request diperiksa ulang di server (`login_required`, `admin_required`), bukan hanya saat login. |
| Least privilege | USER hanya melihat data. Container berjalan non-root. Data yang dikirim ke USER difilter di server. |
| Verification | Token CSRF diverifikasi pada setiap POST. Input divalidasi di server (rentang angka, daftar nilai yang diizinkan, seri PS1 sampai PS5). Sesi dibatasi 2 jam. |
| Monitoring / logging | Login berhasil dan gagal, logout, akses ditolak, serta request tidak valid dicatat di audit log. |

Batasan: Zero Trust penuh juga memerlukan MFA, enkripsi TLS, dan pemantauan terpusat. Ini di luar lingkup praktikum dan dicatat sebagai pengembangan lanjutan.

## 6. Jawaban pertanyaan analisis

**1. Apa perbedaan authentication dan authorization pada aplikasi Anda?**
Authentication memastikan *siapa* pengguna itu, yaitu proses login dengan username dan password. Authorization menentukan *apa yang boleh dilakukan* pengguna yang sudah terautentikasi. Contoh: `user` dan `admin` sama-sama berhasil login, tetapi hanya `admin` yang boleh menambah unit PS atau membuka data pelanggan.

**2. Mengapa aplikasi Anda membutuhkan RBAC?**
Aplikasi memiliki dua jenis pengguna dengan kebutuhan berbeda: pengelola yang mengatur seluruh data dan transaksi, dan pengguna biasa yang hanya perlu melihat informasi. RBAC memetakan hak akses berdasarkan role, sehingga aturan ditulis sekali (`admin_required`) dan konsisten di semua route.

**3. Apa risiko jika seluruh user diberikan hak akses administrator?**
Siapa pun dengan akun bisa menghapus data, membatalkan transaksi, mengubah tarif, dan membaca data pelanggan. Satu akun yang bocor atau satu kesalahan klik berdampak ke seluruh sistem, dan sulit menelusuri siapa yang bertanggung jawab. Ini melanggar prinsip least privilege.

**4. Apa risiko jika password database ditulis langsung dalam source code?**
Siapa pun yang dapat membaca kode (misalnya lewat repository GitHub publik, salinan project, atau image Docker) memperoleh kredensial. Password juga tertinggal di riwayat git walaupun kemudian dihapus, dan mengubahnya memerlukan perubahan kode serta build ulang. Karena itu secret dipindah ke environment variable.

**5. Apa risiko menjalankan container menggunakan user root?**
Jika aplikasi berhasil dieksploitasi, penyerang mendapat hak root di dalam container. Ini mempermudah mengubah file sistem, memasang alat serangan, dan, bila ada celah konfigurasi container, melompat ke host (privilege escalation). Dengan `appuser`, dampak kompromi jauh lebih terbatas.

**6. Apa saja asset paling penting pada aplikasi Anda?**
Akun pengguna (hash password), database transaksi dan data pelanggan, `SECRET_KEY` dan konfigurasi di `.env`, serta container yang menjalankan aplikasi. Secara bisnis, data transaksi dan pelanggan paling bernilai.

**7. Sebutkan minimal tiga threat yang mungkin menyerang aplikasi Anda.**
(a) Credential theft atau brute force terhadap halaman login. (b) Unauthorized access, yaitu USER mencoba membuka atau mengubah data yang hanya boleh untuk ADMIN. (c) Secret leakage, yaitu `.env` atau password ter-push ke repository. (d) CSRF, yaitu admin dipancing mengirim aksi tanpa disadari. (e) Privilege escalation lewat container root.

**8. Sebutkan minimal tiga vulnerability yang ditemukan.**
(a) Tidak ada authentication dan authorization pada versi awal. (b) Password dan secret berpotensi ditulis di source code. (c) Container berjalan sebagai root secara default. (d) Dependency Flask 3.0.3 memiliki kerentanan yang diketahui (`PYSEC-2026-2151`, terdeteksi `pip-audit`). (e) Form tanpa token CSRF. Setelah hardening, yang masih terbuka: tidak ada pembatasan percobaan login dan belum ada TLS.

**9. Bagaimana security control yang Anda terapkan mengurangi risiko tersebut?**

| Risiko | Kontrol | Efek |
|--------|---------|------|
| Pengguna tak dikenal | Login, sesi bertanda tangan, kedaluwarsa 2 jam | Hanya akun terdaftar yang masuk |
| Hak akses berlebih | RBAC `admin_required`, data USER difilter | USER tidak bisa mengelola data |
| Kebocoran secret | Environment variable, `.dockerignore`, `.gitignore` | Tidak ada password di kode atau image |
| Privilege escalation | Non-root `appuser`, image slim | Dampak kompromi terbatas |
| Aksi palsu antar situs | Token CSRF | Request tanpa token ditolak (400) |
| Kerentanan dependency | Flask 3.1.3, `pip-audit` | Celah yang diketahui ditutup |
| Serangan tak terlihat | Audit log | Percobaan login gagal dan akses ditolak terdeteksi |

**10. Bagaimana prinsip Zero Trust dapat diterapkan pada aplikasi Anda?**
Lihat bagian 5: setiap request diverifikasi ulang (sesi, role, token CSRF, validasi input), hak akses dibatasi seminimal mungkin, dan aktivitas dicatat di audit log, tanpa mengandalkan kepercayaan pada pengguna yang sudah login sebelumnya.

## 7. Risiko sisa dan pengembangan lanjutan

- Tambahkan pembatasan percobaan login (rate limiting atau penguncian sementara) dan kebijakan password minimum.
- Terapkan HTTPS lewat reverse proxy dan aktifkan `SESSION_COOKIE_SECURE=True`.
- Tambahkan MFA untuk akun admin.
- Kirim audit log ke penyimpanan terpusat dan tambahkan notifikasi untuk pola mencurigakan.
- Jalankan pemindaian image secara berkala (mis. `docker scout quickview`) dan perbarui image dasar.

## Tambahan: aktivitas login dan pengujian otomatis

- **Aktivitas login:** tabel `login_log` mencatat setiap login berhasil, gagal, dan logout. Halaman `/aktivitas-login` hanya untuk ADMIN (USER mendapat 403). Username dan perangkat di-escape oleh Jinja, dan password tidak pernah disimpan. Ini memberi deteksi awal untuk percobaan brute-force, walaupun penguncian akun belum ada (tetap Open).
- **Pembatasan fitur USER:** halaman Transaksi dan Pengembalian & Riwayat kini hanya untuk ADMIN (prinsip least privilege).
- **Pengujian:** `test_security.py` (52 lulus, 1 xfail yang sengaja) mencakup autentikasi, SQL injection, CSRF, RBAC, XSS, header keamanan, CSP tanpa inline script, log tanpa password, dan konfigurasi Docker.
