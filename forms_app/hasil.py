"""Penyajian hasil yang dipakai bersama oleh tabel pemilik dan unduhan CSV."""

from collections import Counter

from django.utils import timezone

from .models import Question


def format_jawaban(nilai):
    if nilai is None or nilai == '' or nilai == []:
        return ''
    if isinstance(nilai, list):
        return '; '.join(str(pilihan) for pilihan in nilai)
    return str(nilai)


def ambil_data_hasil(kuesioner):
    """Susun kolom dan baris yang sama untuk halaman hasil dan CSV."""
    daftar_pertanyaan = list(kuesioner.questions.all())
    daftar_respons = kuesioner.responses.select_related('respondent').prefetch_related('answers')
    daftar_baris = []
    jawaban_per_pertanyaan = {pertanyaan.pk: [] for pertanyaan in daftar_pertanyaan}
    jumlah_terlalu_cepat = 0

    for nomor, respons in enumerate(daftar_respons, start=1):
        peta_jawaban = {jawaban.question_id: jawaban.value for jawaban in respons.answers.all()}
        daftar_jawaban = []
        for pertanyaan in daftar_pertanyaan:
            nilai = peta_jawaban.get(pertanyaan.pk)
            daftar_jawaban.append(format_jawaban(nilai))
            if format_jawaban(nilai).strip():
                jawaban_per_pertanyaan[pertanyaan.pk].append(nilai)

        # Jangan sertakan identitas akun dalam data tampilan saat privasi dinonaktifkan.
        nama_responden = 'Disembunyikan'
        if kuesioner.show_respondent_username:
            nama_responden = 'Anonim'
            if respons.respondent is not None:
                nama_responden = respons.respondent.username

        label_waktu = 'Memenuhi waktu minimum'
        if respons.is_too_fast:
            label_waktu = 'Dikirim terlalu cepat'
            jumlah_terlalu_cepat += 1

        daftar_baris.append({
            'nomor': nomor,
            'responden': nama_responden,
            'waktu_kirim': timezone.localtime(respons.submitted_at).strftime('%Y-%m-%d %H:%M:%S %z'),
            'durasi_detik': respons.duration_seconds,
            'label_waktu': label_waktu,
            'terlalu_cepat': respons.is_too_fast,
            'poin': respons.points_awarded,
            'jawaban': daftar_jawaban,
        })

    return {
        'daftar_pertanyaan': daftar_pertanyaan,
        'daftar_baris': daftar_baris,
        'jawaban_per_pertanyaan': jawaban_per_pertanyaan,
        'jumlah_respons': len(daftar_baris),
        'jumlah_terlalu_cepat': jumlah_terlalu_cepat,
    }


def susun_ringkasan(daftar_pertanyaan, jawaban_per_pertanyaan, jumlah_respons):
    """Hitung distribusi pilihan, rata-rata rating, dan daftar jawaban teks."""
    daftar_ringkasan = []
    for pertanyaan in daftar_pertanyaan:
        daftar_nilai = jawaban_per_pertanyaan[pertanyaan.pk]
        jumlah_terjawab = len(daftar_nilai)
        ringkasan = {
            'pertanyaan': pertanyaan,
            'jumlah_terjawab': jumlah_terjawab,
            'jumlah_kosong': jumlah_respons - jumlah_terjawab,
            'distribusi': [],
            'rata_rata': None,
            'jawaban_teks': [],
        }
        tipe = pertanyaan.question_type
        if tipe in (Question.QuestionType.SHORT_TEXT, Question.QuestionType.LONG_TEXT):
            ringkasan['jawaban_teks'] = daftar_nilai
        else:
            if tipe == Question.QuestionType.MULTIPLE_CHOICE:
                hitungan = Counter()
                for pilihan in daftar_nilai:
                    # Satu responden hanya dihitung sekali untuk masing-masing opsi.
                    hitungan.update(set(pilihan))
                daftar_opsi = pertanyaan.options
            elif tipe == Question.QuestionType.RATING:
                hitungan = Counter(daftar_nilai)
                daftar_opsi = range(1, pertanyaan.rating_max + 1)
                if jumlah_terjawab:
                    ringkasan['rata_rata'] = sum(daftar_nilai) / jumlah_terjawab
            else:
                hitungan = Counter(daftar_nilai)
                daftar_opsi = pertanyaan.options

            for opsi in daftar_opsi:
                persentase = 0
                if jumlah_terjawab:
                    persentase = hitungan[opsi] * 100 / jumlah_terjawab
                ringkasan['distribusi'].append({
                    'opsi': opsi,
                    'jumlah': hitungan[opsi],
                    'persentase': persentase,
                })
        daftar_ringkasan.append(ringkasan)
    return daftar_ringkasan


def amankan_sel_csv(nilai):
    """Simpan masukan pengguna sebagai teks agar Excel tidak menjalankan rumus."""
    teks = str(nilai)
    if teks.startswith(('\t', '\r', '\n')) or teks.lstrip().startswith(('=', '+', '-', '@')):
        return "'" + teks
    return teks
