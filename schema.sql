-- Skema Postgres untuk Celebes Hunian: 8 tabel 3NF + data contoh + tabel akun login.
-- Jalankan sekali di database kosong, misalnya:  psql "$DATABASE_URL" -f schema.sql

CREATE TABLE Province (
    ProvinceID   CHAR(5)     PRIMARY KEY,
    ProvinceName VARCHAR(50) NOT NULL
);

CREATE TABLE City (
    CityID     CHAR(5)     PRIMARY KEY,
    CityName   VARCHAR(50) NOT NULL,
    ProvinceID CHAR(5)     NOT NULL REFERENCES Province (ProvinceID)
);

CREATE TABLE District (
    DistrictID   CHAR(5)     PRIMARY KEY,
    DistrictName VARCHAR(50) NOT NULL,
    CityID       CHAR(5)     NOT NULL REFERENCES City (CityID)
);

CREATE TABLE Village (
    VillageID   CHAR(5)     PRIMARY KEY,
    VillageName VARCHAR(50) NOT NULL,
    DistrictID  CHAR(5)     NOT NULL REFERENCES District (DistrictID)
);

CREATE TABLE Association (
    AssociationID   CHAR(4)     PRIMARY KEY,
    AssociationCode VARCHAR(20) NOT NULL
);

CREATE TABLE Developer (
    DeveloperID   CHAR(5)      PRIMARY KEY,
    DeveloperName VARCHAR(100) NOT NULL,
    AssociationID CHAR(4)      NOT NULL REFERENCES Association (AssociationID)
);

CREATE TABLE Housing (
    HousingID    CHAR(5)      PRIMARY KEY,
    HousingName  VARCHAR(100) NOT NULL,
    PropertyType VARCHAR(30),
    Latitude     NUMERIC(9, 4),
    Longitude    NUMERIC(9, 4),
    TotalUnits   INTEGER,
    DeveloperID  CHAR(5)      NOT NULL REFERENCES Developer (DeveloperID),
    VillageID    CHAR(5)      NOT NULL REFERENCES Village (VillageID)
);

CREATE TABLE UnitType (
    HousingID          CHAR(5) NOT NULL REFERENCES Housing (HousingID),
    TypeCode           CHAR(1) NOT NULL,
    SubsidyStatus      VARCHAR(10),
    LandArea           NUMERIC(8, 2),
    BuildingArea       NUMERIC(8, 2),
    Price              BIGINT,
    Bedrooms           INTEGER,
    Bathrooms          INTEGER,
    Floors             INTEGER,
    RoofMaterial       VARCHAR(150),
    WallMaterial       VARCHAR(150),
    FloorMaterial      VARCHAR(150),
    FoundationMaterial VARCHAR(150),
    PRIMARY KEY (HousingID, TypeCode)
);

-- Akun login, di luar 8 tabel hasil normalisasi. Slot 0 = pemilik, slot 1 sampai 20 = pendaftar.
CREATE TABLE AppUser (
    Slot         SMALLINT     PRIMARY KEY CHECK (Slot BETWEEN 0 AND 20),
    Username     VARCHAR(20)  NOT NULL CONSTRAINT appuser_username_key UNIQUE CHECK (Username ~ '^[a-z0-9_]{3,20}$'),
    PasswordHash VARCHAR(255) NOT NULL,
    CreatedAt    TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- Supabase membuka schema public lewat Data API. RLS tanpa policy menutup jalur itu.
-- Kalau app memakai role selain pemilik tabel, beri role itu GRANT dan policy sendiri.
ALTER TABLE Province ENABLE ROW LEVEL SECURITY;
ALTER TABLE City ENABLE ROW LEVEL SECURITY;
ALTER TABLE District ENABLE ROW LEVEL SECURITY;
ALTER TABLE Village ENABLE ROW LEVEL SECURITY;
ALTER TABLE Association ENABLE ROW LEVEL SECURITY;
ALTER TABLE Developer ENABLE ROW LEVEL SECURITY;
ALTER TABLE Housing ENABLE ROW LEVEL SECURITY;
ALTER TABLE UnitType ENABLE ROW LEVEL SECURITY;
ALTER TABLE AppUser ENABLE ROW LEVEL SECURITY;

-- Data contoh
INSERT INTO Province VALUES
('PRV01', 'Sulawesi Tenggara'),
('PRV02', 'Sulawesi Selatan'),
('PRV03', 'Sulawesi Tengah'),
('PRV04', 'Gorontalo'),
('PRV05', 'Sulawesi Barat');

INSERT INTO City VALUES
('CTY01', 'Kota Kendari', 'PRV01'),
('CTY02', 'Kab. Maros', 'PRV02'),
('CTY03', 'Kab. Takalar', 'PRV02'),
('CTY04', 'Kota Palu', 'PRV03'),
('CTY05', 'Kab. Pahuwato', 'PRV04'),
('CTY06', 'Kab. Polewali Mandar', 'PRV05');

INSERT INTO District VALUES
('DST01', 'Wua-Wua', 'CTY01'),
('DST02', 'Baruga', 'CTY01'),
('DST03', 'Mandonga', 'CTY01'),
('DST04', 'Mandai', 'CTY02'),
('DST05', 'Pattallassang', 'CTY03'),
('DST06', 'Palu Utara', 'CTY04'),
('DST07', 'Marisa', 'CTY05'),
('DST08', 'Polewali', 'CTY06');

INSERT INTO Village VALUES
('VIL01', 'Anawai', 'DST01'),
('VIL02', 'Watubangga', 'DST02'),
('VIL03', 'Wawombalata', 'DST03'),
('VIL04', 'Bontoa', 'DST04'),
('VIL05', 'Kalabbirang', 'DST05'),
('VIL06', 'Mamboro', 'DST06'),
('VIL07', 'Batubilotahu', 'DST07'),
('VIL08', 'Darma', 'DST08');

INSERT INTO Association VALUES
('AS01', 'REI'),
('AS02', 'APERSI'),
('AS03', 'HIMPERRA'),
('AS04', 'PI'),
('AS05', 'APERNAS');

INSERT INTO Developer VALUES
('DEV01', 'IRFAN JAYA SULTRA', 'AS04'),
('DEV02', 'GETRACO TIMUR PERSADA', 'AS01'),
('DEV03', 'MERDEKA JAYA', 'AS04'),
('DEV04', 'AKNA MATUJUH SEJAHTERA', 'AS03'),
('DEV05', 'PT RAZETA JAYA PRATAMA', 'AS02'),
('DEV06', 'PT MATARAGA JAYA MANDIRI', 'AS01'),
('DEV07', 'INDAH CITRA YASA', 'AS05'),
('DEV08', 'PT RAHMAT PRATAMA NUSANTARA', 'AS01');

INSERT INTO Housing VALUES
('HSG01', 'Reskita Anawai', 'Rumah Tapak', -4.0068, 122.4886, 40, 'DEV01', 'VIL01'),
('HSG02', 'Reskita Hombis', 'Rumah Tapak', -4.0171, 122.4842, 37, 'DEV01', 'VIL02'),
('HSG03', 'Perumahan Baruga Regency', 'Rumah Tapak', -4.019, 122.4901, 50, 'DEV02', 'VIL02'),
('HSG04', 'Blue Hills Wawombalata', 'Rumah Tapak', -4.0229, 122.5532, 4, 'DEV03', 'VIL03'),
('HSG05', 'Nadila Modern Hills', 'Rumah Tapak', -5.0534, 119.555, 0, 'DEV04', 'VIL04'),
('HSG06', 'Arsha Residence 2 Tahap 2', 'Rumah Tapak', -5.4309, 119.4512, 16, 'DEV05', 'VIL05'),
('HSG07', 'Green Teratai Mamboro 3', 'Rumah Tapak', -0.7883, 119.8801, 52, 'DEV06', 'VIL06'),
('HSG08', 'Perumahan Anggrindo', 'Rumah Tapak', 0.4755, 121.9465, 0, 'DEV07', 'VIL07'),
('HSG09', 'Al-Ikhlas Townhouse', 'Rumah Tapak', -3.4051, 119.3226, 0, 'DEV08', 'VIL08');

INSERT INTO UnitType VALUES
('HSG01', 'A', 'Subsidi', 91, 36, 168000000, 2, 1, 1, 'RANGKA BAJA RINGAN DAN ATAP SPANDEK', 'BATAKO', 'KERAMIK', 'BATU MORAMO'),
('HSG01', 'B', 'Subsidi', 104, 36, 156500000, 2, 1, 1, 'RANGKA BAJA RINGAN DAN ATAP SPANDEK', 'DINDING BATU BATA', 'LANTAI KERAMIK', 'PONDASI BATU GUNUNG'),
('HSG02', 'A', 'Subsidi', 84, 36, 173000000, 2, 1, 1, 'rangka baja', 'batako plester aci dan cat luar dalam', 'keramik 40x40', 'batu kali atau batu moramo'),
('HSG03', 'A', 'Subsidi', 92, 36, 173000000, 2, 1, 1, 'Atap Spandek; Rangka Atap Kayu; Plafon Gypsum; Rangka Plafon Baja Ringan.', 'Bata Merah Onembute; Plesteran; Plamir; Cat', 'Keramik Lantai 40x40; Keramik Kamar Mandi 20x20', 'Batu Moramo; Tulangan dan Slof Besi 10 inc SNI; Besi Sengkang 8 inc SNI'),
('HSG03', 'B', 'Subsidi', 96, 36, 173000000, 2, 1, 1, 'Atap Spandek; Rangka Atap Kayu; Plafon Gypsum; Rangka Plafon Baja Ringan.', 'Bata Merah Onembute; Plesteran; Plamir; Cat', 'Keramik Lantai 40x40; Keramik Kamar Mandi 20x20', 'Batu Moramo; Tulangan dan Slof Besi 10 inc SNI; Besi Sengkang 8 inc SNI'),
('HSG04', 'A', 'Komersil', 120, 45, 300000000, 2, 1, 1, 'ATAP MINIMALIS PASIR', 'BATA MERAH', 'GRANIT 60X60', 'BATU MORAMO BETON'),
('HSG04', 'B', 'Subsidi', 104, 36, 156500000, 2, 1, 1, 'SAKURA ROOF', 'BATA MERAH', 'KERAMIK 40 X 40', 'BETON'),
('HSG05', 'A', 'Komersil', 72, 80, 695000000, 3, 2, 2, 'BAJA RINGAN', 'BATU BATA', 'GRANIT 60X60', 'BATU GUNUNG'),
('HSG05', 'B', 'Komersil', 72, 48, 395000000, 2, 1, 1, 'RANGKA ATAP BAJA RINGAN', 'BATA MERAH', 'GRANIT LANTAI 60 X 60', 'BATU GUNUNG'),
('HSG06', 'A', 'Komersil', 96, 45, 299000000, 2, 1, 1, 'RANGKA BAJA+SPANDEK', 'BETON BERTULANG', 'GRANIT', 'BATU GUNUNG'),
('HSG06', 'B', 'Subsidi', 72, 36, 173000000, 2, 1, 1, 'RANGKA BAJA+SPANDEK', 'BETON BERTULANG', 'KERAMIK', 'BATU GUNUNG'),
('HSG07', 'A', 'Komersil', 120, 45, 230000000, 2, 1, 1, 'multi roof', 'batako plester finishing aci dan cat', 'granit 60x60', 'fondasi batu kali besi bertulang'),
('HSG07', 'B', 'Subsidi', 104, 36, 156000000, 2, 1, 1, 'soka', 'batako finishing aci dan cat', 'keramik 40x40', 'batu kali bertulang'),
('HSG08', 'A', 'Komersil', 140, 60, 200000000, 3, 2, 1, 'seng gelombang merah', 'batu bata', 'lantai keramik 50x50 cm', 'Batu Kali/Batu Pica'),
('HSG08', 'B', 'Subsidi', 130, 36, 168000000, 2, 1, 1, 'seng gelombang merah', 'batu bata', 'keramik 50x50 cm', 'batu kali/batu pica'),
('HSG09', 'A', 'Komersil', 132, 90, 420000000, 3, 3, 2, 'BAJA RINGAN DAN SPANDEK', 'BATU BATA, PLASTER, ACI / PLAMIR, CAT', 'KERAMIK GRANIT 60 x 60', 'BATU GUNUNG'),
('HSG09', 'B', 'Komersil', 132, 50, 275000000, 2, 1, 1, 'BAJA RINGAN DAN SPANDEK', 'BATU BATA, PLASTER, ACI / PLAMIR, CAT', 'KERAMIK GRANIT 60 x 60', 'BATU GUNUNG'),
('HSG09', 'C', 'Komersil', 132, 36, 200000000, 2, 1, 1, 'BAJA RINGAN DAN SPANDEK', 'BATU BATA, PLASTER, ACI / PLAMIR, CAT', 'KERAMIK GRANIT 40 x 40', 'BATU GUNUNG');
