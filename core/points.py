from django.db.models import Sum

from core.models import PointLedger


def compute_score(pengguna):
    """Hitung total skor poin aktif milik pengguna dari buku besar poin."""
    # Pengguna anonim atau belum login tidak memiliki skor poin
    if pengguna is None or not getattr(pengguna, 'is_authenticated', False):
        return 0

    # Jumlahkan hanya entri poin yang belum dicabut oleh admin
    hasil_agregasi = PointLedger.objects.filter(
        user=pengguna,
        is_revoked=False,
    ).aggregate(total_poin=Sum('points'))

    total_poin = hasil_agregasi.get('total_poin')
    if total_poin is None:
        return 0
    return int(total_poin)


def tentukan_kelayakan_poin(
    kuesioner,
    responden,
    apakah_terlalu_cepat,
    jumlah_pertanyaan_terjawab=None,
    jumlah_pertanyaan=None,
):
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

    # Gunakan jumlah pertanyaan yang benar-benar dijawab; fallback jika pemanggil lama memakai jumlah_pertanyaan
    if jumlah_pertanyaan_terjawab is not None:
        jumlah_terhitung = jumlah_pertanyaan_terjawab
    elif jumlah_pertanyaan is not None:
        jumlah_terhitung = jumlah_pertanyaan
    else:
        jumlah_terhitung = 0

    # Jika tidak ada pertanyaan yang benar-benar dijawab, poin bernilai 0
    if jumlah_terhitung <= 0:
        return False, 0

    # Poin per isian valid dibatasi maksimal 20 poin sesuai SRS FR-45
    jumlah_poin = min(20, int(jumlah_terhitung))
    return True, jumlah_poin


def tentukan_daftar_alasan_nol_poin(
    kuesioner,
    responden,
    respons,
    batas_waktu_minimum,
    jumlah_pertanyaan_terjawab,
):
    """Susun daftar alasan yang jelas saat responden memperoleh 0 poin."""
    if respons is None or respons.points_awarded > 0:
        return []

    daftar_alasan = []

    # Periksa apakah pengiriman dilakukan sebelum waktu minimum terpenuhi
    if respons.is_too_fast:
        daftar_alasan.append(
            f'Pengisian dikirim terlalu cepat ({respons.duration_seconds} detik '
            f'dari batas minimum {batas_waktu_minimum} detik). Respons tetap tersimpan '
            f'dengan label dikirim terlalu cepat, tetapi tidak menghasilkan poin.'
        )

    # Periksa status akun responden saat mengirim respons
    apakah_anonim = (
        respons.respondent_id is None
        or responden is None
        or not getattr(responden, 'is_authenticated', False)
    )
    if apakah_anonim:
        daftar_alasan.append(
            'Anda mengisi kuesioner tanpa masuk ke akun (pengisi anonim). '
            'Hanya pengguna terdaftar dengan email terverifikasi yang memperoleh poin.'
        )
    else:
        if getattr(responden, 'is_blocked', False):
            daftar_alasan.append(
                'Akun Anda sedang diblokir oleh admin sehingga tidak dapat memperoleh poin.'
            )
        if not getattr(responden, 'email_verified', False):
            daftar_alasan.append(
                'Alamat email akun Anda belum terverifikasi. Verifikasi email terlebih dahulu '
                'agar pengisian kuesioner berikutnya menghasilkan poin.'
            )
        if responden.id == kuesioner.owner_id:
            daftar_alasan.append(
                'Pembuat kuesioner tidak dapat memperoleh poin dari kuesionernya sendiri.'
            )

    # Periksa apakah ada pertanyaan yang benar-benar diisi
    if jumlah_pertanyaan_terjawab <= 0:
        daftar_alasan.append(
            'Tidak ada pertanyaan yang benar-benar dijawab pada respons ini sehingga poin bernilai 0.'
        )

    if not daftar_alasan:
        daftar_alasan.append(
            'Respons ini tidak memenuhi seluruh syarat perolehan poin sehingga menghasilkan 0 poin.'
        )

    return daftar_alasan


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
