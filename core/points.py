from django.utils import timezone

from core.models import PointLedger

HARI_PER_PERIODE_PELURUHAN = 3
FAKTOR_PELURUHAN = 0.5
POIN_PER_SATU_BONUS_SEUMUR_HIDUP = 10


def hitung_rincian_skor(pengguna, waktu_sekarang=None):
    """Hitung rincian skor pengguna: peluruhan tiap 3 hari dan bonus seumur hidup."""
    if pengguna is None or not getattr(pengguna, 'is_authenticated', False):
        return {
            'poin_terluruh': 0.0,
            'total_poin_seumur_hidup': 0,
            'bonus_seumur_hidup': 0,
            'skor_akhir': 0,
        }

    waktu_acuan = waktu_sekarang or timezone.now()

    # Baca seluruh entri buku besar poin yang tidak dicabut oleh admin
    daftar_entri = PointLedger.objects.filter(
        user=pengguna,
        is_revoked=False,
    ).only('points', 'created_at')

    poin_terluruh = 0.0
    total_poin_seumur_hidup = 0

    for entri in daftar_entri:
        total_poin_seumur_hidup += entri.points

        # Hitung jumlah periode 3 hari penuh sejak poin diperoleh
        selisih_detik = max(0, (waktu_acuan - entri.created_at).total_seconds())
        usia_hari = int(selisih_detik // 86400)
        jumlah_periode = usia_hari // HARI_PER_PERIODE_PELURUHAN

        bobot_peluruhan = FAKTOR_PELURUHAN ** jumlah_periode
        poin_terluruh += entri.points * bobot_peluruhan

    # Bonus seumur hidup: +1 skor permanen setiap kelipatan 10 poin sepanjang masa
    bonus_seumur_hidup = total_poin_seumur_hidup // POIN_PER_SATU_BONUS_SEUMUR_HIDUP
    skor_mentah = round(poin_terluruh + bonus_seumur_hidup, 2)

    # Kembalikan integer jika nilainya bulat agar tetap rapi dan kompatibel
    skor_akhir = int(skor_mentah) if skor_mentah.is_integer() else skor_mentah

    return {
        'poin_terluruh': round(poin_terluruh, 2),
        'total_poin_seumur_hidup': total_poin_seumur_hidup,
        'bonus_seumur_hidup': bonus_seumur_hidup,
        'skor_akhir': skor_akhir,
    }


def compute_score(pengguna, waktu_sekarang=None):
    """Hitung total skor poin aktif milik pengguna dari buku besar poin."""
    return hitung_rincian_skor(pengguna, waktu_sekarang=waktu_sekarang)['skor_akhir']


def tentukan_kelayakan_poin(kuesioner, responden, apakah_terlalu_cepat, jumlah_pertanyaan):
    """Tentukan apakah responden berhak mendapat poin beserta jumlah poinnya."""
    # Pengisian yang terlalu cepat tidak dihitung dan tidak mendapat poin
    if apakah_terlalu_cepat:
        return False, 0

    # Pengisi anonim tidak mendapat poin
    if responden is None or not getattr(responden, 'is_authenticated', False):
        return False, 0

    # Pengguna yang belum verifikasi email atau diblokir tidak mendapat poin
    if not responden.email_verified or responden.is_blocked:
        return False, 0

    # Pemilik kuesioner tidak mendapat poin dari kuesionernya sendiri
    if responden.id == kuesioner.owner_id:
        return False, 0

    # Jumlah poin mengikuti jumlah pertanyaan kuesioner (dibatasi 1 sampai 20)
    jumlah_poin = min(20, max(1, jumlah_pertanyaan))
    return True, jumlah_poin


def catat_poin_ke_buku_besar(pengguna, kuesioner, respons, jumlah_poin):
    """Catat perolehan poin responden ke tabel buku besar poin (append-only)."""
    if jumlah_poin <= 0:
        return None

    entri_poin = PointLedger.objects.create(
        user=pengguna,
        questionnaire=kuesioner,
        response=respons,
        points=jumlah_poin,
    )
    return entri_poin
