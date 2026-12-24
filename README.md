# Celebes Hunian

Web CRUD dan prediksi harga rumah untuk tugas Database Technology. Satu sheet Excel data perumahan dinormalisasi dari UNF sampai 3NF menjadi 8 tabel.

Live: https://tugasdatbaseutomo.vercel.app (perlu daftar akun, dibatasi 20 pengguna)

## Isi

| Halaman | Fungsi |
|---|---|
| Home | Ringkasan jumlah data dan akurasi model |
| CRUD | Tambah, lihat, ubah, dan hapus data di 8 tabel |
| Anomali | Contoh update, insert, dan delete anomaly pada tabel datar dibanding 3NF |
| Prediksi harga | Estimasi harga rumah dari model XGBoost |

## Tabel

`Province → City → District → Village → Housing ← Developer ← Association`, lalu `Housing → UnitType` dengan primary key gabungan (`HousingID`, `TypeCode`).

Tabel `AppUser` hanya untuk login dan tidak termasuk 8 tabel hasil normalisasi.

## Teknologi

Python 3.12, Flask, PostgreSQL (Supabase), Vercel.

## Menjalankan di komputer sendiri

1. Siapkan database Postgres kosong, lalu jalankan `schema.sql` di sana.
2. Pasang library:

   ```
   pip install -r requirements.txt
   ```

3. Isi environment variable:

   | Nama | Isi |
   |---|---|
   | `DATABASE_URL` | `postgresql://user:password@host:port/database` |
   | `SECRET_KEY` | Teks acak untuk menandatangani cookie login. Wajib di Vercel |
   | `OWNER_CODE` | Kode untuk membuat akun pemilik. Boleh kosong |

4. Jalankan `python app.py`, lalu buka http://127.0.0.1:5000.

## Model harga

XGBoost dilatih dengan 62.166 listing dan diuji dengan 16.383 listing lain: R² 0,78, MAE Rp138,3 juta, galat median 8,8%. Pelatihannya dilakukan di luar repo ini. `model/trees.json` adalah hasil ekspornya, dihitung oleh `tree_model.py` tanpa library xgboost.

## Foto

Semua foto dari Wikimedia Commons. Pembuat dan lisensinya ada di `static/img/credits.json` dan di halaman Kredit foto.
