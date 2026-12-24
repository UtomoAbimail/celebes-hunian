"""Aplikasi web CRUD + prediksi harga untuk database celebes_housing (versi web: Vercel + Supabase Postgres).

Lokal:  set DATABASE_URL=postgresql://...  lalu  python app.py   dan buka http://127.0.0.1:5000
"""
import json
import math
import os
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg2
import psycopg2.extras
from flask import Flask, abort, flash, redirect, render_template, request, session, url_for
from markupsafe import Markup
from werkzeug.security import check_password_hash, generate_password_hash

from features import CATEGORICAL, FEATURES, normalize_name
from tree_model import TreeModel

app = Flask(__name__)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 3600  # CSS dan foto boleh disimpan browser 1 jam
# Menandatangani cookie login. Di server live SECRET_KEY wajib ada; nilai cadangan hanya untuk komputer sendiri.
app.secret_key = os.environ["SECRET_KEY"] if os.getenv("VERCEL") else os.getenv("SECRET_KEY", "dbtech-celebes")

app.config.update(SESSION_COOKIE_SECURE=bool(os.getenv("VERCEL")),  # di server live cookie login hanya lewat HTTPS
                  SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  PERMANENT_SESSION_LIFETIME=timedelta(days=7))

DATABASE_URL = os.getenv("DATABASE_URL")  # postgresql://user:password@host:6543/postgres (pooler Supabase)


_local = threading.local()


def get_db():
    """Satu koneksi Postgres per thread, dipakai ulang; dibuat ulang kalau sudah tertutup."""
    conn = getattr(_local, "conn", None)
    if conn is None or conn.closed:
        conn = _local.conn = psycopg2.connect(DATABASE_URL, connect_timeout=10)
        conn.autocommit = True
    return conn


# Nomor versi untuk link CSS (?v=...), supaya browser mengambil CSS baru setelah deploy ulang.
ASSET_VERSION = (os.getenv("VERCEL_DEPLOYMENT_ID") or "dev")[-8:]


@app.url_defaults
def static_version(endpoint, values):
    if endpoint == "static" and values.get("filename", "").endswith(".css"):
        values.setdefault("v", ASSET_VERSION)


@app.before_request
def reject_nul():
    """Karakter NUL (%00) di URL atau form ditolak Postgres dengan error; tolak lebih awal dengan 400."""
    values = list(request.values.values()) + [str(v) for v in (request.view_args or {}).values()]
    if any("\x00" in v for v in values):
        abort(400)


@app.before_request
def require_login():
    """Semua halaman butuh login, kecuali halaman masuk, daftar, dan file CSS/foto."""
    if request.endpoint in ("login", "register", "static") or session.get("user"):
        return None
    if request.method != "GET":
        return redirect(url_for("login"))
    return redirect(url_for("login", next=request.full_path.rstrip("?")))


@app.after_request
def no_store(response):
    """Halaman tidak disimpan browser, supaya tombol Back setelah keluar tidak menampilkan isi lama."""
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(400)
@app.errorhandler(404)
def page_error(err):
    text = {400: ("Permintaan tidak lengkap", "Alamat yang dibuka kurang lengkap atau isinya tidak valid."),
            404: ("Halaman tidak ditemukan", "Data atau halaman ini tidak ada, atau sudah dihapus.")}[err.code]
    return render_template("error.html", code=err.code, title=text[0], message=text[1]), err.code


@app.errorhandler(psycopg2.OperationalError)
@app.errorhandler(psycopg2.InterfaceError)
def db_down(err):
    app.logger.error("Database tidak bisa dihubungi: %s", err)
    return render_template("error.html", code=503, title="Database sedang tidak aktif",
                           message="Database gratis ini berhenti sendiri kalau lama tidak dipakai. "
                                   "Coba muat ulang beberapa menit lagi, atau hubungi pemilik web."), 503


@app.errorhandler(500)
def server_error(err):
    return render_template("error.html", code=500, title="Terjadi kesalahan",
                           message="Halaman ini gagal dibuat. Coba kembali ke halaman sebelumnya."), 500


# Postgres mengubah nama kolom tanpa tanda kutip jadi huruf kecil (housingid). Kembalikan ke ejaan asli
# (HousingID) supaya template dan kode lain tetap sama seperti versi MySQL.
def canonical(row):
    names = {c.lower(): c for cfg in TABLES.values() for c, _, _ in cfg["fields"]}
    return {names.get(k, k): v for k, v in row.items()}


# Riwayat perubahan selama app berjalan (untuk tombol "Lihat perubahan" saat demo). Hilang kalau app dimatikan.
CHANGES = []


def log_change(op, cfg, pk_vals, before, after, sql, params):
    """Catat satu INSERT/UPDATE/DELETE: SQL yang dijalankan + isi baris sebelum dan sesudah."""
    with get_db().cursor() as cur:
        shown_sql = cur.mogrify(sql, params).decode()
    key = next(k for k, v in TABLES.items() if v is cfg)
    CHANGES.append(dict(id=len(CHANGES) + 1, time=datetime.now(timezone(timedelta(hours=7))).strftime("%H:%M:%S") + " WIB", op=op, key=key,
                        table=cfg["name"], pk=" / ".join(str(v) for v in pk_vals), sql=shown_sql,
                        cols=[c for c, _, _ in cfg["fields"]], before=before, after=after))


def query(sql, params=(), one=False):
    """Jalankan SELECT/INSERT/UPDATE/DELETE. Parameter selalu lewat %s (aman dari SQL injection)."""
    for attempt in (1, 2):
        had_conn = getattr(_local, "conn", None) is not None
        try:
            with get_db().cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, params)
                rows = [canonical(r) for r in cur.fetchall()] if cur.description else []
            break
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            # Koneksi lama terputus (server tidur / pooler menutupnya): sambung ulang sekali.
            _local.conn = None
            if attempt == 2 or not had_conn:  # koneksi baru saja gagal dibuat: mengulang hanya menambah waktu tunggu
                raise
    return rows[0] if one and rows else (None if one else rows)


# ---------------------------------------------------------------------------
# Akun login. Tabel AppUser punya kolom Slot (primary key, CHECK 0..20): slot 0 = akun pemilik (hanya bisa
# dibuat dengan OWNER_CODE), slot 1..20 = pendaftar lain. Jadi database sendiri yang menolak akun ke-22.
# ---------------------------------------------------------------------------
MAX_USERS = 20
HASH_METHOD = "pbkdf2:sha256"
DUMMY_HASH = generate_password_hash("bukan-password-siapa-pun", method=HASH_METHOD)


def safe_next(target):
    """Tujuan setelah login hanya boleh halaman di web ini (mulai dengan satu garis miring)."""
    return target if re.fullmatch(r"/(?![/\\])[\x21-\x7e]*", target or "") else url_for("home")


def start_session(row):
    session.clear()
    session.permanent = True
    session["user"] = row["username"]
    session["owner"] = row["slot"] == 0


def seats_used():
    return query("SELECT COUNT(*) AS n FROM AppUser WHERE Slot > 0", one=True)["n"]


@app.route("/masuk", methods=["GET", "POST"])
def login():
    if session.get("user"):
        return redirect(url_for("home"))
    username = request.form.get("username", "").strip().lower()
    if request.method == "POST":
        row = query("SELECT Slot, Username, PasswordHash FROM AppUser WHERE Username = %s", (username[:20],), one=True)
        # Hash tetap dihitung walau username tidak ada, supaya lama respons tidak membocorkan username mana yang terdaftar.
        if check_password_hash(row["passwordhash"] if row else DUMMY_HASH, request.form.get("password", "")[:128]) and row:
            start_session(row)
            return redirect(safe_next(request.form.get("next")))
        flash("Username atau password salah.", "error")
    return render_template("login.html", username=username, next=request.values.get("next", ""))


@app.route("/daftar", methods=["GET", "POST"])
def register():
    if session.get("user"):
        return redirect(url_for("home"))
    username = request.form.get("username", "").strip().lower()
    if request.method == "POST":
        password = request.form.get("password", "")
        error = None
        if not re.fullmatch(r"[a-z0-9_]{3,20}", username):
            error = "Username 3 sampai 20 karakter: huruf kecil, angka, atau garis bawah."
        elif not 8 <= len(password) <= 128:
            error = "Password minimal 8 karakter."
        elif password != request.form.get("confirm", ""):
            error = "Ulangi password belum sama."
        code = request.form.get("owner_code", "").strip()
        owner_code = os.getenv("OWNER_CODE", "")
        is_owner = bool(code and owner_code) and secrets.compare_digest(code.encode(), owner_code.encode())
        if code and not is_owner:
            error = "Kode pemilik salah. Kosongkan kalau kamu pendaftar biasa."
        first, last = (0, 0) if is_owner else (1, MAX_USERS)
        for attempt in (1, 2) if not error else ():
            try:
                # Ambil slot kosong terkecil. Kalau dua orang mendaftar bersamaan, primary key Slot menolak salah satunya.
                row = query("""INSERT INTO AppUser (Slot, Username, PasswordHash)
                               SELECT s, %s, %s FROM generate_series(%s, %s) AS s
                               WHERE NOT EXISTS (SELECT 1 FROM AppUser u WHERE u.Slot = s)
                               ORDER BY s LIMIT 1 RETURNING Slot, Username""",
                            (username, generate_password_hash(password, method=HASH_METHOD), first, last), one=True)
            except psycopg2.errors.UniqueViolation as err:
                if err.diag.constraint_name == "appuser_username_key":
                    error = "Username itu sudah dipakai. Kalau ini akun yang baru kamu buat, coba masuk. Kalau bukan, pilih yang lain."
                    break
                if attempt == 2:
                    error = "Pendaftaran sedang ramai. Coba sekali lagi."
                continue
            if row is None:
                error = "Akun pemilik sudah dibuat." if is_owner else f"Kuota pendaftaran sudah penuh ({MAX_USERS} pengguna)."
                break
            start_session(row)
            flash(f"Akun {row['username']} berhasil dibuat.", "ok")
            return redirect(url_for("home"))
        flash(error, "error")
    return render_template("register.html", username=username, used=seats_used(), max_users=MAX_USERS)


@app.post("/keluar")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------------------
# Konfigurasi 8 tabel. Satu set route CRUD dipakai untuk semuanya.
#   pk     : kolom primary key (UnitType punya 2 = composite key)
#   fields : (kolom, label, jenis input). Jenis: text, int, decimal, subsidy
#   fk     : kolom -> (tabel induk, kolom ID induk, kolom nama induk) -> jadi dropdown
# ---------------------------------------------------------------------------
TABLES = {
    "province": dict(
        name="Province", pk=["ProvinceID"],
        fields=[("ProvinceID", "ID Provinsi", "text"), ("ProvinceName", "Nama Provinsi", "text")],
        fk={},
    ),
    "city": dict(
        name="City", pk=["CityID"],
        fields=[("CityID", "ID Kota", "text"), ("CityName", "Nama Kota/Kab.", "text"),
                ("ProvinceID", "Provinsi", "text")],
        fk={"ProvinceID": ("Province", "ProvinceID", "ProvinceName")},
    ),
    "district": dict(
        name="District", pk=["DistrictID"],
        fields=[("DistrictID", "ID Kecamatan", "text"), ("DistrictName", "Nama Kecamatan", "text"),
                ("CityID", "Kota/Kab.", "text")],
        fk={"CityID": ("City", "CityID", "CityName")},
    ),
    "village": dict(
        name="Village", pk=["VillageID"],
        fields=[("VillageID", "ID Kelurahan", "text"), ("VillageName", "Nama Kelurahan", "text"),
                ("DistrictID", "Kecamatan", "text")],
        fk={"DistrictID": ("District", "DistrictID", "DistrictName")},
    ),
    "association": dict(
        name="Association", pk=["AssociationID"],
        fields=[("AssociationID", "ID Asosiasi", "text"), ("AssociationCode", "Kode Asosiasi", "text")],
        fk={},
    ),
    "developer": dict(
        name="Developer", pk=["DeveloperID"],
        fields=[("DeveloperID", "ID Developer", "text"), ("DeveloperName", "Nama Developer", "text"),
                ("AssociationID", "Asosiasi", "text")],
        fk={"AssociationID": ("Association", "AssociationID", "AssociationCode")},
    ),
    "housing": dict(
        name="Housing", pk=["HousingID"],
        fields=[("HousingID", "ID Perumahan", "text"), ("HousingName", "Nama Perumahan", "text"),
                ("PropertyType", "Jenis Properti", "text"), ("Latitude", "Latitude", "decimal"),
                ("Longitude", "Longitude", "decimal"), ("TotalUnits", "Total Unit", "int"),
                ("DeveloperID", "Developer", "text"), ("VillageID", "Kelurahan", "text")],
        fk={"DeveloperID": ("Developer", "DeveloperID", "DeveloperName"),
            "VillageID": ("Village", "VillageID", "VillageName")},
    ),
    "unittype": dict(
        name="UnitType", pk=["HousingID", "TypeCode"],
        fields=[("HousingID", "Perumahan", "text"), ("TypeCode", "Kode Tipe", "text"),
                ("SubsidyStatus", "Status Subsidi", "subsidy"), ("LandArea", "Luas Tanah (m²)", "decimal"),
                ("BuildingArea", "Luas Bangunan (m²)", "decimal"), ("Price", "Harga (Rp)", "int"),
                ("Bedrooms", "Kamar Tidur", "int"), ("Bathrooms", "Kamar Mandi", "int"),
                ("Floors", "Lantai", "int"), ("RoofMaterial", "Atap", "text"),
                ("WallMaterial", "Dinding", "text"), ("FloorMaterial", "Lantai (material)", "text"),
                ("FoundationMaterial", "Pondasi", "text")],
        fk={"HousingID": ("Housing", "HousingID", "HousingName")},
    ),
}

# Jalur dari UnitType/Housing ke Province, dipakai untuk filter provinsi.
GEO_JOIN = """
    JOIN Village v   ON h.VillageID = v.VillageID
    JOIN District ds ON v.DistrictID = ds.DistrictID
    JOIN City c      ON ds.CityID = c.CityID
    JOIN Province p  ON c.ProvinceID = p.ProvinceID
"""


# Kolom NOT NULL di skema (selain PK dan FK) -> wajib diisi di form.
REQUIRED = {"ProvinceName", "CityName", "DistrictName", "VillageName", "AssociationCode",
            "DeveloperName", "HousingName"}
# Panjang CHAR(n) untuk kolom ID, supaya form menolak isian kepanjangan sebelum ke database.
MAXLEN = {"AssociationID": 4, "TypeCode": 1}


@app.context_processor
def template_helpers():
    """Variabel/fungsi yang otomatis tersedia di semua template."""
    view_args = request.view_args or {}
    active = view_args.get("key") or {"predict": "predict", "unit_detail": "unittype", "home": "home",
                                       "index": "crud", "changes": "crud", "anomalies": "anomalies"}.get(request.endpoint)
    return dict(
        tables=TABLES,
        active=active,
        user=session.get("user"),
        changes_count=len(CHANGES),
        pk_args=lambda cfg, row: {c: row[c] for c in cfg["pk"]},
        is_required=lambda cfg, col: col in cfg["pk"] or col in cfg["fk"] or col in REQUIRED,
        maxlen=lambda col: MAXLEN.get(col, 5 if col.endswith("ID") else None),
        price_axis=price_axis,
        photo=lambda k: PHOTOS.get(k),
        chip=title_chip,
        axis_x=lambda axis, v: (float(v) - axis["lo"]) / (axis["hi"] - axis["lo"]) * 100,
        # Filter aktif sebagai argumen URL, dengan beberapa nilai diganti (mis. tab status).
        filter_args=lambda filters, **changes: {k: v for k, v in {**filters, **changes}.items() if v},
    )


# Foto berlisensi terbuka (Wikimedia Commons) di static/img; kreditnya di static/img/credits.json -> halaman /kredit.
# Foto menggambarkan suasana provinsinya, bukan foto unit atau perumahan di database.
PHOTOS = {
    "housing": ("perumahan-villa-karangsari-kebumen.jpg", "Jalan di sebuah perumahan rumah tapak, Kebumen"),
    "landscape": ("indonesian-landscape-of-celebes.jpg", "Sawah dan batu vulkanik di Sulawesi Selatan"),
    "PRV01": ("clock-monument-in-mandonga-kendari-south-east.jpg", "Tugu Jam di Mandonga, Kendari"),
    "PRV02": ("rammang-rammang-in-der-nahe-von-maros.jpg", "Karst Rammang-Rammang, Maros"),
    "PRV03": ("teluk-palu-sulawesi-tengah.jpg", "Teluk Palu, Sulawesi Tengah"),
    "PRV04": ("governor-office-of-gorontalo-province.jpg", "Kantor Gubernur Gorontalo"),
    "PRV05": ("unnamed-road-laliko-campalagian-kabupaten-polewali-mandar.jpg", "Pantai Campalagian, Polewali Mandar"),
}


def title_chip(key):
    """Gambar kecil membulat di dalam judul besar (gaya creedz). Dekoratif, jadi alt kosong."""
    if key not in PHOTOS:
        return ""
    src = url_for("static", filename="img/" + PHOTOS[key][0])
    return Markup(f'<img class="title-chip" src="{src}" alt="" aria-hidden="true" width="120" height="58">')


@app.route("/kredit")
def credits():
    path = Path(app.static_folder) / "img" / "credits.json"
    items = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    used = {f for f, _ in PHOTOS.values()} | {f for f, _, _ in LANDING_PHOTOS}
    items = [i for i in items if Path(i["file"]).name in used]  # hanya foto yang benar-benar dipakai
    return render_template("credits.html", items=items)


def price_axis(units):
    """Sumbu harga untuk grafik titik, dihitung dari data: dibulatkan ke Rp100 jt di bawah dan di atas,
    dengan 4-5 label. Grafik titik tidak perlu mulai dari 0, jadi unit tidak berdesakan di kiri."""
    values = [float(v) for u in units for v in (u.get("Price"), u.get("Estimate")) if v] or [100e6, 700e6]
    lo_v, hi_v = min(values), max(values)
    # Langkah label "bulat" (Rp10 jt, 20 jt, 50 jt, 100 jt, ...) sehingga sumbu punya 3-5 label.
    steps = [s * 1e6 for s in (10, 20, 25, 50, 100, 200, 250, 500, 1000)]
    for tick in steps:  # langkah terkecil yang menghasilkan paling banyak 4 selang (5 label)
        lo = math.floor(lo_v / tick) * tick
        hi = max(math.ceil(hi_v / tick) * tick, lo + 2 * tick)  # ujung sumbu jatuh tepat di label terakhir
        if (hi - lo) / tick <= 4:
            break
    if (hi - lo) / tick > 4:  # rentang sangat lebar (mis. harga salah ketik): langkah dibesarkan supaya tetap 3-5 label
        tick = max(math.ceil((hi_v - lo_v) / 4 / 1e9), 1) * 1e9
        lo = math.floor(lo_v / tick) * tick
        hi = max(math.ceil(hi_v / tick) * tick, lo + 2 * tick)
    ticks = [lo + i * tick for i in range(int(round((hi - lo) / tick)) + 1)]
    return dict(lo=lo, hi=hi, ticks=ticks)


def get_table(key):
    if key not in TABLES:
        abort(404)
    return TABLES[key]


def fk_options(cfg):
    """Untuk tiap kolom FK: daftar (id, nama) dari tabel induk, untuk dropdown dan tampilan."""
    opts = {}
    for col, (parent, id_col, label_col) in cfg["fk"].items():
        rows = query(f"SELECT {id_col} AS id, {label_col} AS label FROM {parent} ORDER BY {id_col}")
        opts[col] = [(r["id"], r["label"]) for r in rows]
    return opts


def pk_from_request(cfg):
    """Ambil nilai primary key dari URL, mis. ?HousingID=HSG01&TypeCode=A."""
    values = [request.args.get(c) for c in cfg["pk"]]
    if not all(values):
        abort(400)
    return values


def friendly_db_error(err):
    """Ubah error Postgres (kode SQLSTATE) menjadi pesan yang bisa dimengerti pengguna."""
    code = getattr(err, "pgcode", None)
    if code == "23503":  # foreign key: dipakai tabel lain (DELETE) atau induk tidak ada (INSERT/UPDATE)
        if "update or delete" in (err.pgerror or ""):
            return ("Data ini tidak bisa dihapus karena masih dipakai oleh tabel lain "
                    "(misalnya Housing yang masih punya UnitType, atau City yang masih punya District). "
                    "Hapus atau pindahkan dulu data turunannya.")
        return "ID induk yang dipilih tidak ada. Pilih dari daftar yang tersedia."
    messages = {
        "23505": "ID ini sudah dipakai. Primary key harus unik.",
        "23502": "Ada kolom wajib yang masih kosong.",
        "22001": "Ada isian yang terlalu panjang untuk kolomnya.",
        "22003": "Ada angka yang di luar batas kolomnya.",
        "22P02": "Ada isian angka yang formatnya salah.",
    }
    if code not in messages:
        app.logger.error("Error database yang belum dipetakan (%s): %s", code, err)  # detail hanya ke log server
    return messages.get(code, "Gagal menyimpan ke database. Periksa lagi isiannya, lalu coba lagi.")


def form_values(cfg):
    """Ambil isian form. Isian kosong disimpan sebagai NULL."""
    return {col: (request.form.get(col, "").strip() or None) for col, _, _ in cfg["fields"]}


# Tabel anak yang menunjuk ke tiap tabel (dipakai untuk mengecek "masih dipakai" sebelum hapus).
CHILDREN = {
    "province": [("city", "ProvinceID")],
    "city": [("district", "CityID")],
    "district": [("village", "DistrictID")],
    "village": [("housing", "VillageID")],
    "association": [("developer", "AssociationID")],
    "developer": [("housing", "DeveloperID")],
    "housing": [("unittype", "HousingID")],
    "unittype": [],
}

# Satu UnitType lengkap dengan seluruh rantai 3NF-nya (kebalikan dari normalisasi).
UNITS_SQL = f"""
    SELECT u.*, h.HousingName, d.DeveloperName, a.AssociationCode,
           v.VillageName, ds.DistrictName, c.CityName, p.ProvinceID, p.ProvinceName
    FROM UnitType u
    JOIN Housing h     ON u.HousingID = h.HousingID
    JOIN Developer d   ON h.DeveloperID = d.DeveloperID
    JOIN Association a ON d.AssociationID = a.AssociationID
    {GEO_JOIN}
"""


def id_and_name(key):
    """Kolom yang menamai baris di tabel ini: primary key + kolom kedua (mis. ProvinceID, ProvinceName)."""
    cfg = TABLES[key]
    name_col = next(c for c, _, _ in cfg["fields"] if c not in cfg["pk"])
    return cfg["pk"], name_col


def related_rows(key, row=None, limit=12):
    """Untuk form: baris yang relevan untuk ditampilkan di bawahnya.
    Tambah -> ID yang sudah dipakai di tabel ini. Ubah -> baris anak yang menunjuk ke baris ini."""
    if row is None:
        pk, name = id_and_name(key)
        rows = query(f"SELECT {', '.join(pk)}, {name} AS label FROM {TABLES[key]['name']} ORDER BY {', '.join(pk)}")
        return [("Sudah dipakai di " + TABLES[key]["name"], key, rows[:limit], len(rows))]
    out = []
    for child, col in CHILDREN[key]:
        pk, name = id_and_name(child)
        rows = query(f"SELECT {', '.join(pk)}, {name} AS label FROM {TABLES[child]['name']} WHERE {col} = %s "
                     f"ORDER BY {', '.join(pk)}", (row[col],))
        out.append((f"{TABLES[child]['name']} yang menunjuk ke baris ini", child, rows[:limit], len(rows)))
    for _, child_key, rows, _ in out:
        for r in rows:
            r["rid"] = "-".join(str(r[c]) for c in TABLES[child_key]["pk"])  # mis. HSG01-A
    return out


def usage(key, row):
    """Berapa baris di tabel anak yang masih menunjuk ke baris ini: [(nama tabel, jumlah), ...]."""
    used = []
    for child, col in CHILDREN[key]:
        n = query(f"SELECT COUNT(*) AS n FROM {TABLES[child]['name']} WHERE {col} = %s", (row[col],), one=True)["n"]
        if n:
            used.append((TABLES[child]["name"], n))
    return used


# ---------------------------------------------------------------------------
# Halaman
# ---------------------------------------------------------------------------
DEMO_DEV = {"DeveloperID": "DEV09", "DeveloperName": "PT Demo Presentasi", "AssociationID": "AS01"}


# Foto rumah Indonesia untuk landing page (Wikimedia Commons, kredit di /kredit).
LANDING_PHOTOS = [
    ("tongkonan-somba-opu-makassar.jpg", "Tongkonan", "Benteng Somba Opu, Makassar"),
    ("rumah-panggung-toraja.jpg", "Rumah panggung", "Tana Toraja"),
    ("perumahan-rumah-tapak.jpg", "Perumahan rumah tapak", "Indonesia"),
    ("rumah-adat-siompu-buton.jpg", "Rumah adat Siompu", "Buton, Sulawesi Tenggara"),
    ("rumah-baghi-besemah.jpg", "Rumah Baghi", "Besemah, Sumatra Selatan"),
    ("rumah-lasukariamin-buton.jpg", "Rumah kampung", "Buton, Sulawesi Tenggara"),
    ("rumah-banjar-bubungan-tinggi.jpg", "Rumah Bubungan Tinggi", "Banjar, Kalimantan Selatan"),
    ("perumahan-citra-aerial.jpg", "Kompleks perumahan", "Indonesia"),
    ("rumah-bangkalan.jpg", "Rumah Bangkalan", "Madura"),
    ("rumah-atap-ijuk-sibanggor.jpg", "Rumah atap ijuk", "Sibanggor, Sumatra Utara"),
    ("rumah-tradisional-bali.jpg", "Rumah tradisional", "Bali"),
    ("rumah-waleno-wausaha-buton.jpg", "Rumah di perbukitan", "Buton, Sulawesi Tenggara"),
]


@app.route("/")
def home():
    counts = {key: query(f"SELECT COUNT(*) AS n FROM {cfg['name']}", one=True)["n"] for key, cfg in TABLES.items()}
    return render_template("home.html", photos=LANDING_PHOTOS, counts=counts, meta=load_meta())


@app.route("/crud")
def index():
    counts = {key: query(f"SELECT COUNT(*) AS n FROM {cfg['name']}", one=True)["n"]
              for key, cfg in TABLES.items()}
    demo_exists = query("SELECT 1 AS x FROM Developer WHERE DeveloperID = %s", (DEMO_DEV["DeveloperID"],), one=True) is not None
    return render_template("index.html", counts=counts, demo=DEMO_DEV, demo_exists=demo_exists, delete_target=delete_target())


def delete_target():
    """Baris yang aman dihapus untuk contoh Delete: (key, pk dict, label).
    Urutan: developer demo DEV09 → baris terakhir yang di-INSERT dan belum dipakai → baris pertama tanpa data turunan."""
    def free(key, pk):
        cfg = TABLES[key]
        row = query(f"SELECT * FROM {cfg['name']} WHERE " + " AND ".join(f"{c} = %s" for c in pk), list(pk.values()), one=True)
        return row is not None and not usage(key, row)

    candidates = [("developer", {"DeveloperID": DEMO_DEV["DeveloperID"]})]
    candidates += [(c["key"], {k: c["after"][k] for k in TABLES[c["key"]]["pk"]}) for c in reversed(CHANGES) if c["op"] == "INSERT"]
    for key, pk in candidates:
        if free(key, pk):
            return key, pk, f"{TABLES[key]['name']} {' / '.join(pk.values())}"
    for key in ["developer", "association", "village", "district", "city", "province", "housing", "unittype"]:
        cfg = TABLES[key]
        for row in query(f"SELECT * FROM {cfg['name']} ORDER BY " + ", ".join(cfg["pk"]) + " DESC"):
            if not usage(key, row):
                pk = {c: row[c] for c in cfg["pk"]}
                return key, pk, f"{cfg['name']} {' / '.join(map(str, pk.values()))}"
    return None


@app.route("/perubahan")
def changes():
    return render_template("changes.html", changes=list(reversed(CHANGES)))


# ---------------------------------------------------------------------------
# Anomali: kenapa dinormalisasi. Tabel datar (gabungan semua tabel, seperti sheet Excel awal)
# dibandingkan dengan 8 tabel 3NF. Halaman ini hanya membaca; database tidak diubah.
# ---------------------------------------------------------------------------
FLAT_SQL = f"""
    SELECT u.HousingID, u.TypeCode, h.HousingName, d.DeveloperID, d.DeveloperName, a.AssociationID,
           a.AssociationCode, v.VillageID, v.VillageName, ds.DistrictID, ds.DistrictName, c.CityID, c.CityName,
           p.ProvinceID, p.ProvinceName, u.Price
    FROM UnitType u
    JOIN Housing h     ON u.HousingID = h.HousingID
    JOIN Developer d   ON h.DeveloperID = d.DeveloperID
    JOIN Association a ON d.AssociationID = a.AssociationID
    {GEO_JOIN}
    ORDER BY u.HousingID, u.TypeCode
"""
FLAT_COLS = [("HousingID", "HousingID"), ("TypeCode", "Tipe"), ("HousingName", "Perumahan"),
             ("DeveloperName", "Developer"), ("AssociationCode", "Asosiasi"), ("VillageName", "Kelurahan"),
             ("DistrictName", "Kecamatan"), ("CityName", "Kota/Kab."), ("ProvinceName", "Provinsi"), ("Price", "Harga")]
ANOMALIES = [("update", "Update anomaly"), ("insert", "Insert anomaly"), ("delete", "Delete anomaly")]
# Fakta yang bisa ikut hilang saat baris tabel datar dihapus: (label, kolom ID, kolom nama, tabel 3NF)
LOSABLE = [("Perumahan", "HousingID", "HousingName", "housing"),
           ("Developer", "DeveloperID", "DeveloperName", "developer"),
           ("Asosiasi", "AssociationID", "AssociationCode", "association"),
           ("Kelurahan", "VillageID", "VillageName", "village"), ("Kecamatan", "DistrictID", "DistrictName", "district"),
           ("Kota/Kab.", "CityID", "CityName", "city"), ("Provinsi", "ProvinceID", "ProvinceName", "province")]


@app.route("/anomali")
def anomalies():
    kind = request.args.get("jenis", "update")
    if kind not in dict(ANOMALIES):
        abort(404)
    flat = query(FLAT_SQL)
    ctx = dict(rows=[], flat_count=len(flat))
    if kind == "update" and flat:
        # Developer yang namanya paling sering ditulis ulang di tabel datar.
        counts = {}
        for r in flat:
            counts[r["DeveloperID"]] = counts.get(r["DeveloperID"], 0) + 1
        dev_id = max(sorted(counts), key=counts.get)
        rows = [dict(r) for r in flat if r["DeveloperID"] == dev_id]
        old = rows[0]["DeveloperName"]
        rows[0]["DeveloperName"] = new = old + " (nama baru)"  # simulasi: hanya baris pertama yang ikut diubah
        ctx.update(rows=rows, dev_id=dev_id, old=old, new=new)
    elif kind == "insert":
        assoc = query("SELECT AssociationCode FROM Association WHERE AssociationID = %s",
                      (DEMO_DEV["AssociationID"],), one=True)
        ctx.update(demo=DEMO_DEV, assoc=assoc["AssociationCode"] if assoc else DEMO_DEV["AssociationID"],
                   exists=query("SELECT 1 AS x FROM Developer WHERE DeveloperID = %s",
                                (DEMO_DEV["DeveloperID"],), one=True) is not None)
    elif kind == "delete" and flat:
        # Perumahan yang kalau semua unitnya dihapus, paling banyak fakta lain ikut hilang.
        best = None
        for hid in sorted({r["HousingID"] for r in flat}):
            gone = [r for r in flat if r["HousingID"] == hid]
            left = [r for r in flat if r["HousingID"] != hid]
            lost = [(label, gone[0][name], key) for label, id_col, name, key in LOSABLE
                    if gone[0][id_col] not in {r[id_col] for r in left}]
            if best is None or len(lost) > len(best[2]):
                best = (hid, gone, lost)
        ctx.update(hid=best[0], rows=best[1], lost=best[2])
    return render_template("anomalies.html", kind=kind, kinds=ANOMALIES, cols=FLAT_COLS, **ctx)


@app.route("/t/<key>")
def list_rows(key):
    cfg = get_table(key)
    f = {k: request.args.get(k, "").strip() for k in ("province", "min_price", "max_price", "subsidy", "q")}
    for k in ("min_price", "max_price"):
        if f[k] and not (f[k].isascii() and f[k].isdigit() and len(f[k]) <= 18):  # Price = BIGINT: hanya angka bulat yang muat
            flash("Filter harga harus angka bulat (rupiah), jadi diabaikan.", "error")
            f[k] = ""
    where, params = [], []
    tab_counts = None

    if key == "unittype":
        sql = UNITS_SQL
        if f["min_price"]:
            where.append("u.Price >= %s"); params.append(f["min_price"])
        if f["max_price"]:
            where.append("u.Price <= %s"); params.append(f["max_price"])
        if f["q"]:
            where.append("h.HousingName ILIKE %s"); params.append(f"%{f['q']}%")
    elif key == "housing":
        sql = f"SELECT h.*, p.ProvinceName FROM Housing h {GEO_JOIN}"
    else:
        sql = f"SELECT * FROM {cfg['name']}"

    if key in ("unittype", "housing") and f["province"]:
        where.append("p.ProvinceID = %s"); params.append(f["province"])

    if key == "unittype":
        # Jumlah per tab mengikuti filter lain yang sedang aktif.
        base = sql + (" WHERE " + " AND ".join(where) if where else "")
        counted = query(f"SELECT SubsidyStatus, COUNT(*) AS n FROM ({base}) t GROUP BY SubsidyStatus", params)
        tab_counts = {r["SubsidyStatus"]: r["n"] for r in counted}
        tab_counts[""] = sum(tab_counts.values())
        if f["subsidy"]:
            where.append("u.SubsidyStatus = %s"); params.append(f["subsidy"])

    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY " + ", ".join(("u." if key == "unittype" else "") + c for c in cfg["pk"])

    rows = query(sql, params)
    if key == "unittype":
        rows = with_estimates(rows)
    for r in rows if key == "housing" else []:
        r["PropertyTypeLabel"] = r["PropertyType"] or "Belum diisi"  # kunci pengelompokan tidak boleh None
    provinces = query("SELECT ProvinceID, ProvinceName FROM Province ORDER BY ProvinceName")
    return render_template("list.html", key=key, cfg=cfg, rows=rows, opts=fk_options(cfg),
                           filters=f, provinces=provinces, tab_counts=tab_counts, breakdown=breakdown(key))


def breakdown(key):
    """Rincian untuk rail di samping tabel kecil: jumlah baris per induk (City per Province),
    atau untuk tabel tanpa FK, jumlah anak per baris (City di tiap Province)."""
    cfg = TABLES[key]
    if key in ("unittype", "housing"):
        return None
    if cfg["fk"]:
        col, (parent, id_col, label_col) = next(iter(cfg["fk"].items()))
        rows = query(f"""SELECT p.{label_col} AS label, COUNT(t.{col}) AS n FROM {parent} p
                         LEFT JOIN {cfg['name']} t ON t.{col} = p.{id_col}
                         GROUP BY p.{id_col}, p.{label_col} ORDER BY n DESC, label""")
        title = f"{cfg['name']} per {parent}"
    else:
        child, col = CHILDREN[key][0]
        _, name_col = id_and_name(key)
        rows = query(f"""SELECT t.{name_col} AS label, COUNT(c.{col}) AS n FROM {cfg['name']} t
                         LEFT JOIN {TABLES[child]['name']} c ON c.{col} = t.{col}
                         GROUP BY t.{col}, t.{name_col} ORDER BY n DESC, label""")
        title = f"{TABLES[child]['name']} di tiap {cfg['name']}"
    top = max((r["n"] for r in rows), default=0)
    for r in rows:
        r["share"] = r["n"] / top * 100 if top else 0
    return dict(title=title, rows=rows, total=sum(r["n"] for r in rows))


@app.route("/t/<key>/new", methods=["GET", "POST"])
def create_row(key):
    cfg = get_table(key)
    # Isian awal dari link (?Kolom=nilai), dipakai tombol contoh "Create" di halaman CRUD.
    values = {col: request.args[col] for col, _, _ in cfg["fields"] if col in request.args}
    if request.method == "POST":
        values = form_values(cfg)
        bad_id = [label for col, label, _ in cfg["fields"]
                  if col in cfg["pk"] and values[col] and not re.fullmatch(r"[A-Za-z0-9_-]+", values[col])]
        if bad_id:
            flash(f"{bad_id[0]} hanya boleh berisi huruf, angka, tanda hubung, atau garis bawah.", "error")
            return render_template("form.html", key=key, cfg=cfg, row=values, opts=fk_options(cfg), editing=False,
                                   related=related_rows(key))
        cols = list(values)
        sql = (f"INSERT INTO {cfg['name']} ({', '.join(cols)}) "
               f"VALUES ({', '.join(['%s'] * len(cols))})")
        try:
            query(sql, list(values.values()))
            log_change("INSERT", cfg, [values[c] for c in cfg["pk"]], None, values, sql, list(values.values()))
            flash(f"{cfg['name']} berhasil ditambahkan.", "ok")
            return redirect(url_for("list_rows", key=key))
        except psycopg2.Error as e:
            flash(friendly_db_error(e), "error")
    return render_template("form.html", key=key, cfg=cfg, row=values, opts=fk_options(cfg), editing=False,
                           related=related_rows(key))


@app.route("/t/<key>/edit", methods=["GET", "POST"])
def edit_row(key):
    cfg = get_table(key)
    pk_vals = pk_from_request(cfg)
    pk_where = " AND ".join(f"{c} = %s" for c in cfg["pk"])
    row = query(f"SELECT * FROM {cfg['name']} WHERE {pk_where}", pk_vals, one=True)
    if row is None:
        abort(404)

    if request.method == "POST":
        values = form_values(cfg)
        # Primary key tidak diubah saat edit (dikunci di form), jadi hanya kolom lain yang di-UPDATE.
        cols = [c for c in values if c not in cfg["pk"]]
        sql = f"UPDATE {cfg['name']} SET {', '.join(f'{c} = %s' for c in cols)} WHERE {pk_where}"
        try:
            query(sql, [values[c] for c in cols] + pk_vals)
            log_change("UPDATE", cfg, pk_vals, dict(row), {**row, **{c: values[c] for c in cols}},
                       sql, [values[c] for c in cols] + pk_vals)
            flash(f"{cfg['name']} berhasil diperbarui.", "ok")
            return redirect(url_for("list_rows", key=key))
        except psycopg2.Error as e:
            flash(friendly_db_error(e), "error")
            row = {**values, **dict(zip(cfg["pk"], pk_vals))}
    return render_template("form.html", key=key, cfg=cfg, row=row, opts=fk_options(cfg), editing=True,
                           used_by=usage(key, row), related=related_rows(key, row))


@app.route("/t/<key>/delete", methods=["POST"])
def delete_row(key):
    cfg = get_table(key)
    pk_vals = pk_from_request(cfg)
    pk_where = " AND ".join(f"{c} = %s" for c in cfg["pk"])
    try:
        # Hanya baris ini yang dihapus. FK di skema tidak ON DELETE CASCADE,
        # jadi Developer/Village/Province induknya tetap aman.
        before = query(f"SELECT * FROM {cfg['name']} WHERE {pk_where}", pk_vals, one=True)
        if before is None:
            flash(f"{cfg['name']} {' / '.join(pk_vals)} tidak ditemukan (mungkin sudah dihapus).", "error")
            return redirect(url_for("list_rows", key=key))
        query(f"DELETE FROM {cfg['name']} WHERE {pk_where}", pk_vals)
        log_change("DELETE", cfg, pk_vals, dict(before), None, f"DELETE FROM {cfg['name']} WHERE {pk_where}", pk_vals)
        flash(f"{cfg['name']} {' / '.join(pk_vals)} berhasil dihapus.", "ok")
    except psycopg2.Error as e:
        flash(friendly_db_error(e), "error")
    return redirect(url_for("list_rows", key=key))


# ---------------------------------------------------------------------------
# Prediksi harga
# ---------------------------------------------------------------------------
MODEL_DIR = Path(__file__).parent / "model"
_model_cache = {}


def load_meta():
    """Keterangan model (akurasi, daftar kota). File kecil, jadi halaman yang hanya butuh ini tidak ikut memuat 800 pohon."""
    if "meta" not in _model_cache:
        if not (MODEL_DIR / "trees.json").exists() or not (MODEL_DIR / "meta.json").exists():
            return None
        meta = json.loads((MODEL_DIR / "meta.json").read_text(encoding="utf-8"))
        meta["_index"] = {col: {name: i for i, name in enumerate(meta["categories"][col])} for col in CATEGORICAL}
        _model_cache["meta"] = meta
    return _model_cache["meta"]


def load_model():
    """Muat model sekali saja. Kalau belum dilatih, kembalikan (None, None)."""
    meta = load_meta()
    if meta is None:
        return None, None
    if "model" not in _model_cache:
        _model_cache["model"] = TreeModel(MODEL_DIR / "trees.json")  # model XGBoost yang sama, dihitung tanpa library xgboost
    return _model_cache["model"], meta


def predict_many(items):
    """items: list of dict (land_area, building_area, bedrooms, bathrooms, floors, subsidy, city, province).
    Kembalikan list estimasi harga (Rp), atau None kalau model belum ada."""
    model, meta = load_model()
    if model is None or not items:
        return None
    rows = [{
        "land_area": float(i["land_area"]), "building_area": float(i["building_area"]),
        "bedrooms": int(i["bedrooms"]), "bathrooms": int(i["bathrooms"]), "floors": int(i["floors"]),
        "subsidy": 1 if str(i["subsidy"]).lower() == "subsidi" else 0,
        "city": normalize_name(i["city"]), "province": normalize_name(i["province"]),
    } for i in items]
    for row in rows:
        for col in CATEGORICAL:
            # Kategori = posisinya di daftar saat training. Nama yang tidak dikenal jadi None
            # (XGBoost tetap bisa memprediksi, hanya tanpa info lokasi itu).
            row[col] = meta["_index"][col].get(row[col])
    log_prices = [model.predict_one([row[f] for f in FEATURES]) for row in rows]
    return [math.exp(x) for x in log_prices]  # model memprediksi log(harga), dibalik ke rupiah


def predict_price(land_area, building_area, bedrooms, bathrooms, floors, subsidy, city, province):
    """Estimasi untuk satu rumah (Rp), atau None kalau model belum ada."""
    result = predict_many([dict(land_area=land_area, building_area=building_area, bedrooms=bedrooms,
                                bathrooms=bathrooms, floors=floors, subsidy=subsidy, city=city,
                                province=province)])
    return result[0] if result else None


def with_estimates(units):
    """Tambahkan 'Estimate' (Rp) dan 'Gap' (selisih listing terhadap estimasi, 0.1 = 10%) ke tiap unit."""
    needed = ("LandArea", "BuildingArea", "Bedrooms", "Bathrooms", "Floors")
    ok = [u for u in units if all(u[c] is not None for c in needed)]
    estimates = predict_many([dict(land_area=u["LandArea"], building_area=u["BuildingArea"],
                                   bedrooms=u["Bedrooms"], bathrooms=u["Bathrooms"], floors=u["Floors"],
                                   subsidy=u["SubsidyStatus"], city=u["CityName"], province=u["ProvinceName"])
                              for u in ok]) or []
    by_key = {(u["HousingID"], u["TypeCode"]): e for u, e in zip(ok, estimates)}
    for u in units:
        u["Estimate"] = by_key.get((u["HousingID"], u["TypeCode"]))
        u["Gap"] = (u["Price"] - u["Estimate"]) / u["Estimate"] if u["Estimate"] and u["Price"] else None
    return units


def price_flag(listed, estimated, meta):
    """Bandingkan harga listing dengan estimasi model. Kembalikan teks label atau None."""
    # TODO(human)
    return None


# Contoh uji untuk form prediksi: tiga mirip unit di database (harga listingnya bisa dibandingkan),
# satu rumah keluarga di Jakarta Selatan sebagai pembanding kota.
EXAMPLES = [
    ("Subsidi Kendari", dict(land_area=91, building_area=36, bedrooms=2, bathrooms=1, floors=1, subsidy="Subsidi",
                             province="SULAWESI TENGGARA", city="KOTA KENDARI")),
    ("Komersil Kendari", dict(land_area=120, building_area=45, bedrooms=2, bathrooms=1, floors=1, subsidy="Komersil",
                              province="SULAWESI TENGGARA", city="KOTA KENDARI")),
    ("Komersil Maros", dict(land_area=72, building_area=48, bedrooms=2, bathrooms=1, floors=1, subsidy="Komersil",
                            province="SULAWESI SELATAN", city="KAB MAROS")),
    ("Keluarga Jakarta Selatan", dict(land_area=120, building_area=90, bedrooms=3, bathrooms=2, floors=2, subsidy="Komersil",
                                      province="DKI JAKARTA", city="KOTA ADM JAKARTA SELATAN")),
]


@app.route("/predict", methods=["GET", "POST"])
def predict():
    model, meta = load_model()
    result, form, city_known = None, {}, None
    # Form dikirim lewat POST, atau lewat link contoh (GET dengan isian di URL).
    submitted = request.form if request.method == "POST" else (request.args if "land_area" in request.args else None)
    if submitted is not None and model is not None:
        form = submitted.to_dict()
        city_known = normalize_name(form.get("city", "")) in meta["categories"]["city"]
        # Batas yang sama dengan atribut min/max di form, supaya link yang diketik manual juga dicek.
        limits = {"land_area": (10, 2000), "building_area": (10, 2000), "bedrooms": (1, 10),
                  "bathrooms": (1, 10), "floors": (1, 5)}
        try:
            for name, (lo, hi) in limits.items():
                if not lo <= float(form[name]) <= hi:  # nan/inf juga gagal di sini
                    raise ValueError(name)
            result = predict_price(form["land_area"], form["building_area"], form["bedrooms"],
                                   form["bathrooms"], form["floors"], form["subsidy"],
                                   form["city"], form["province"])
        except (KeyError, ValueError):
            flash("Isian belum lengkap, bukan angka, atau di luar batas form.", "error")
    similar = []
    if result is not None:
        # Unit di database dengan status yang sama dan luas bangunan paling dekat.
        similar = query(UNITS_SQL + """ WHERE u.SubsidyStatus = %s AND u.Price IS NOT NULL
                        ORDER BY ABS(u.BuildingArea - %s), u.Price LIMIT 3""",
                        (form.get("subsidy"), float(form["building_area"])))
    return render_template("predict.html", meta=meta, result=result, form=form, city_known=city_known,
                           similar=similar, examples=EXAMPLES)


@app.route("/unit/<housing_id>/<type_code>")
def unit_detail(housing_id, type_code):
    unit = query(UNITS_SQL + " WHERE u.HousingID = %s AND u.TypeCode = %s", (housing_id, type_code), one=True)
    if unit is None:
        abort(404)
    unit = with_estimates([unit])[0]
    flag = None
    if unit["Gap"] is not None:
        flag = price_flag(unit["Price"], unit["Estimate"], load_meta())
    # Unit lain dengan status yang sama, untuk melihat posisi harga unit ini.
    peers = with_estimates(query(UNITS_SQL + " WHERE u.SubsidyStatus IS NOT DISTINCT FROM %s ORDER BY u.Price DESC",
                                 (unit["SubsidyStatus"],)))
    return render_template("unit_detail.html", u=unit, estimate=unit["Estimate"], flag=flag, peers=peers,
                           cfg=TABLES["unittype"])


@app.template_filter("rp")
def format_rupiah(value):
    """12345678 -> 'Rp12.345.678'"""
    if value is None or value == "":
        return "-"
    return "Rp" + f"{float(value):,.0f}".replace(",", ".")


@app.template_filter("jt")
def format_juta(value):
    """168000000 -> 'Rp168 jt', 156500000 -> 'Rp156,5 jt' (ringkas, untuk sumbu dan daftar)"""
    if value is None:
        return "-"
    if float(value) >= 1e9:  # 1.000.000.000 -> 'Rp1 M'
        return "Rp" + f"{round(float(value) / 1e9, 2):g}".replace(".", ",") + " M"
    juta = round(float(value) / 1e6, 1)
    return "Rp" + f"{juta:g}".replace(".", ",") + " jt"


@app.template_filter("pct")
def format_pct(value):
    """0.0512 -> '+5,1%' (selalu dengan tanda)"""
    if value is None:
        return "-"
    return f"{value * 100:+.1f}%".replace(".", ",").replace("-", "−")


@app.template_filter("dots")
def format_thousands(value):
    """78549 -> '78.549' (pemisah ribuan gaya Indonesia)"""
    return f"{int(value):,}".replace(",", ".")


@app.template_filter("num")
def format_number(value):
    """Decimal('91.00') -> '91', Decimal('45.50') -> '45,5'"""
    if value is None:
        return "-"
    return f"{float(value):g}".replace(".", ",")


if __name__ == "__main__":
    app.run(debug=True)
