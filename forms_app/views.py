import csv
import json
import uuid
from datetime import timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth import get_user_model, login, logout
from django.conf import settings
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_POST, require_safe, require_http_methods

from accounts.permissions import wajib_pengguna
from core.points import (
    catat_poin_ke_buku_besar,
    compute_score,
    hitung_rincian_skor,
    tentukan_daftar_alasan_nol_poin,
    tentukan_kelayakan_poin,
)

from .forms import (
    FORMAT_CADANGAN, VERSI_CADANGAN, FormulirImporKuesioner,
    FormulirLaporanKuesioner, QuestionnaireBuilderForm, PublishQuestionnaireForm,
)
from .models import Answer, Question, Questionnaire, Report, Response, SubmissionSession
from .hasil import ambil_data_hasil, amankan_sel_csv, susun_ringkasan
from .moderation import BATAS_PELAPOR_SEMBUNYIKAN, buat_laporan_kuesioner


MAX_DRAFTS = 6
MAX_ACTIVE_QUESTIONNAIRES = 3
DEV_BUILDER_USERNAME = 'demo_builder'


def dev_login_required(view_func):
    """Use a local dummy account only when explicitly enabled in development."""
    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated and getattr(settings, 'DEV_AUTO_LOGIN', False):
            user_model = get_user_model()
            user, _created = user_model.objects.get_or_create(
                username=DEV_BUILDER_USERNAME,
                defaults={
                    'email': 'demo_builder@example.com',
                    'email_verified': True,
                },
            )
            fields_to_update = []
            if not user.has_usable_password():
                user.set_password('DemoPass123!')
                fields_to_update.append('password')
            if not user.email_verified:
                user.email_verified = True
                fields_to_update.append('email_verified')
            if fields_to_update:
                user.save(update_fields=fields_to_update)
            login(request, user, backend='django.contrib.auth.backends.ModelBackend')
        if request.user.is_authenticated:
            # Tolak akses jika akun pengguna sudah diblokir admin saat sesi aktif
            if getattr(request.user, 'is_blocked', False):
                logout(request)
                raise PermissionDenied('Akun Anda telah diblokir oleh admin.')
            return view_func(request, *args, **kwargs)
        return login_required(view_func)(request, *args, **kwargs)

    return wrapped


def _question_payload(questionnaire):
    return [
        {
            'question_type': question.question_type,
            'text': question.text,
            'is_required': question.is_required,
            'options': question.options or [],
            'rating_max': question.rating_max,
        }
        for question in questionnaire.questions.all()
    ]


def _save_questions(questionnaire, payload):
    questionnaire.questions.all().delete()
    Question.objects.bulk_create([
        Question(
            questionnaire=questionnaire,
            order=order,
            question_type=item['question_type'],
            text=item['text'],
            is_required=item['is_required'],
            options=item['options'],
            rating_max=item['rating_max'],
        )
        for order, item in enumerate(payload, start=1)
    ])


def _owned_questionnaire(request, pk):
    return get_object_or_404(
        Questionnaire.objects.prefetch_related('questions'),
        pk=pk,
        owner=request.user,
    )


@dev_login_required
def questionnaire_list(request):
    questionnaires = list(
        Questionnaire.objects.filter(owner=request.user)
        .annotate(response_count=Count('responses'))
        .prefetch_related('questions')
    )
    drafts = [item for item in questionnaires if item.status == Questionnaire.Status.DRAFT]
    published = [
        item for item in questionnaires
        if item.status == Questionnaire.Status.PUBLISHED and not item.is_expired
    ]
    ended = [
        item for item in questionnaires
        if item.status != Questionnaire.Status.DRAFT and (item.is_expired or item.status != Questionnaire.Status.PUBLISHED)
    ]
    return render(request, 'forms_app/questionnaire_list.html', {
        'drafts': drafts,
        'published': published,
        'ended': ended,
        'draft_limit': MAX_DRAFTS,
        'active_limit': MAX_ACTIVE_QUESTIONNAIRES,
    })


@dev_login_required
@require_safe
def ekspor_kuesioner(request, pk):
    kuesioner = _owned_questionnaire(request, pk)
    # Hanya isi dan pengaturan yang boleh dipindahkan antar akun.
    isi = {
        'title': kuesioner.title,
        'description': kuesioner.description,
        'language': kuesioner.language,
        'seconds_per_question': kuesioner.seconds_per_question,
        'allow_anonymous': kuesioner.allow_anonymous,
        'show_respondent_username': kuesioner.show_respondent_username,
        'questions': _question_payload(kuesioner),
    }
    respons = JsonResponse(
        {'format': FORMAT_CADANGAN, 'version': VERSI_CADANGAN, 'questionnaire': isi},
        json_dumps_params={'ensure_ascii': False, 'indent': 2},
    )
    nama_berkas = slugify(kuesioner.title) or 'kuesioner'
    respons['Content-Disposition'] = f'attachment; filename="{nama_berkas}.json"'
    respons['Cache-Control'] = 'private, no-store'
    return respons


@dev_login_required
@require_http_methods(['GET', 'POST'])
def impor_kuesioner(request):
    formulir = FormulirImporKuesioner(
        request.POST if request.method == 'POST' else None,
        request.FILES if request.method == 'POST' else None,
        pengguna=request.user,
    )
    pratinjau = None
    token = ''
    if request.method == 'POST' and formulir.is_valid():
        if Questionnaire.objects.filter(owner=request.user, status=Questionnaire.Status.DRAFT).count() >= MAX_DRAFTS:
            formulir.add_error(None, f'Batas draf tercapai. Maksimal {MAX_DRAFTS} draf per pengguna.')
        elif formulir.cleaned_data['data_konfirmasi']:
            # Simpan seluruh kuesioner sekaligus agar tidak ada draf sebagian.
            with transaction.atomic():
                kuesioner = formulir.formulir_builder.save(commit=False)
                kuesioner.owner = request.user
                kuesioner.status = Questionnaire.Status.DRAFT
                kuesioner.save()
                _save_questions(kuesioner, formulir.formulir_builder.questions_payload)
            messages.success(request, 'Kuesioner berhasil diimpor sebagai draf baru.')
            return redirect('forms_app:questionnaire_edit', pk=kuesioner.pk)
        else:
            isi = formulir.cleaned_data['isi_cadangan']
            pratinjau = isi['questionnaire']
            token = signing.dumps(isi, salt=formulir.salt, compress=True)

    return render(request, 'forms_app/impor_kuesioner.html', {
        'formulir': formulir, 'pratinjau': pratinjau, 'token': token,
    })


@dev_login_required
def questionnaire_builder(request, pk=None):
    questionnaire = _owned_questionnaire(request, pk) if pk else None
    if questionnaire and questionnaire.status != Questionnaire.Status.DRAFT:
        messages.error(request, 'Kuesioner yang sudah terbit tidak dapat diubah.')
        return redirect('forms_app:questionnaire_preview', pk=questionnaire.pk)

    if questionnaire is None and request.method == 'GET':
        if Questionnaire.objects.filter(owner=request.user, status=Questionnaire.Status.DRAFT).count() >= MAX_DRAFTS:
            messages.error(request, f'Batas draf tercapai. Maksimal {MAX_DRAFTS} draf per pengguna.')
            return redirect('forms_app:questionnaire_list')

    if request.method == 'POST':
        if questionnaire is None and Questionnaire.objects.filter(
            owner=request.user,
            status=Questionnaire.Status.DRAFT,
        ).count() >= MAX_DRAFTS:
            messages.error(request, f'Batas draf tercapai. Maksimal {MAX_DRAFTS} draf per pengguna.')
            return redirect('forms_app:questionnaire_list')

        form = QuestionnaireBuilderForm(request.POST, instance=questionnaire)
        if form.is_valid():
            with transaction.atomic():
                saved = form.save(commit=False)
                if questionnaire is None:
                    saved.owner = request.user
                saved.status = Questionnaire.Status.DRAFT
                saved.save()
                _save_questions(saved, form.questions_payload)
            messages.success(request, 'Draf kuesioner berhasil disimpan.')
            if request.POST.get('save_and_preview'):
                return redirect('forms_app:questionnaire_preview', pk=saved.pk)
            return redirect('forms_app:questionnaire_edit', pk=saved.pk)
    else:
        initial = {}
        if questionnaire:
            initial['questions_json'] = json.dumps(_question_payload(questionnaire), ensure_ascii=False)
        else:
            initial['questions_json'] = '[]'
        form = QuestionnaireBuilderForm(instance=questionnaire, initial=initial)

    return render(request, 'forms_app/questionnaire_builder.html', {
        'form': form,
        'questionnaire': questionnaire,
        'max_questions': 20,
    })


@dev_login_required
def questionnaire_preview(request, pk):
    questionnaire = _owned_questionnaire(request, pk)
    return render(request, 'forms_app/questionnaire_preview.html', {
        'questionnaire': questionnaire,
        'preview': True,
        'minimum_seconds': questionnaire.questions.count() * questionnaire.seconds_per_question,
    })


@wajib_pengguna()
@require_safe
def hasil_kuesioner(request, pk):
    """Tampilkan hasil hanya kepada pemilik, termasuk saat kuesioner sudah ditutup."""
    kuesioner = _owned_questionnaire(request, pk)
    data_hasil = ambil_data_hasil(kuesioner)
    daftar_ringkasan = susun_ringkasan(
        data_hasil['daftar_pertanyaan'],
        data_hasil.pop('jawaban_per_pertanyaan'),
        data_hasil['jumlah_respons'],
    )
    respons = render(request, 'forms_app/hasil_kuesioner.html', {
        'kuesioner': kuesioner,
        'daftar_ringkasan': daftar_ringkasan,
        **data_hasil,
    })
    respons['Cache-Control'] = 'private, no-store'
    return respons


@wajib_pengguna()
@require_safe
def ekspor_hasil_csv(request, pk):
    """Unduh jawaban dengan urutan dan aturan privasi yang sama seperti tabel hasil."""
    kuesioner = _owned_questionnaire(request, pk)
    data_hasil = ambil_data_hasil(kuesioner)
    respons = HttpResponse(content_type='text/csv; charset=utf-8')
    nama_berkas = slugify(kuesioner.title) or 'kuesioner'
    respons['Content-Disposition'] = f'attachment; filename="hasil-{nama_berkas}.csv"'
    respons['Cache-Control'] = 'private, no-store'
    # BOM membantu Excel mengenali huruf Indonesia dan karakter Unicode sebagai UTF-8.
    respons.write('\ufeff')
    penulis = csv.writer(respons)
    kolom = ['No.', 'Responden', 'Waktu kirim', 'Durasi (detik)', 'Status waktu', 'Poin']
    for pertanyaan in data_hasil['daftar_pertanyaan']:
        kolom.append(f'{pertanyaan.order}. {pertanyaan.text}')
    penulis.writerow([amankan_sel_csv(nilai) for nilai in kolom])
    for baris in data_hasil['daftar_baris']:
        nilai_baris = [
            baris['nomor'], baris['responden'], baris['waktu_kirim'],
            baris['durasi_detik'], baris['label_waktu'], baris['poin'],
            *baris['jawaban'],
        ]
        penulis.writerow([amankan_sel_csv(nilai) for nilai in nilai_baris])
    return respons


@dev_login_required
def questionnaire_publish(request, pk):
    questionnaire = _owned_questionnaire(request, pk)
    if questionnaire.status != Questionnaire.Status.DRAFT:
        messages.error(request, 'Hanya draf yang dapat diterbitkan.')
        return redirect('forms_app:questionnaire_preview', pk=pk)

    form = PublishQuestionnaireForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        if not getattr(request.user, 'email_verified', False):
            form.add_error(None, 'Email harus terverifikasi sebelum menerbitkan kuesioner.')
        elif not questionnaire.questions.exists():
            form.add_error(None, 'Tambahkan minimal satu pertanyaan sebelum menerbitkan.')
        elif Questionnaire.objects.filter(
            owner=request.user,
            status=Questionnaire.Status.PUBLISHED,
            expires_at__gt=timezone.now(),
        ).exclude(pk=pk).count() >= MAX_ACTIVE_QUESTIONNAIRES:
            form.add_error(None, f'Batas {MAX_ACTIVE_QUESTIONNAIRES} kuesioner aktif tercapai.')
        else:
            now = timezone.now()
            questionnaire.status = Questionnaire.Status.PUBLISHED
            questionnaire.published_at = now
            questionnaire.expires_at = now + timedelta(days=form.cleaned_data['duration_days'])
            questionnaire.save(update_fields=['status', 'published_at', 'expires_at'])
            messages.success(request, 'Kuesioner berhasil diterbitkan dan sekarang terkunci.')
            return redirect('forms_app:questionnaire_preview', pk=pk)

    return render(request, 'forms_app/questionnaire_publish.html', {
        'questionnaire': questionnaire,
        'form': form,
        'minimum_seconds': questionnaire.questions.count() * questionnaire.seconds_per_question,
    })


@dev_login_required
@require_POST
def questionnaire_duplicate(request, pk):
    original = _owned_questionnaire(request, pk)
    if Questionnaire.objects.filter(owner=request.user, status=Questionnaire.Status.DRAFT).count() >= MAX_DRAFTS:
        messages.error(request, f'Batas draf tercapai. Maksimal {MAX_DRAFTS} draf per pengguna.')
        return redirect('forms_app:questionnaire_list')

    with transaction.atomic():
        duplicate = Questionnaire.objects.create(
            owner=request.user,
            title=f'Salinan: {original.title}'[:120],
            description=original.description,
            language=original.language,
            status=Questionnaire.Status.DRAFT,
            allow_anonymous=original.allow_anonymous,
            show_respondent_username=original.show_respondent_username,
            seconds_per_question=original.seconds_per_question,
        )
        _save_questions(duplicate, _question_payload(original))
    messages.success(request, 'Kuesioner berhasil diduplikasi sebagai draf.')
    return redirect('forms_app:questionnaire_edit', pk=duplicate.pk)


@dev_login_required
@require_POST
def questionnaire_delete(request, pk):
    questionnaire = _owned_questionnaire(request, pk)
    questionnaire.delete()
    messages.success(request, 'Kuesioner dan responsnya berhasil dihapus.')
    return redirect('forms_app:questionnaire_list')


def _status_pelaporan_pengguna(kuesioner, pengguna):
    """Periksa apakah pengguna adalah pemilik atau sudah pernah melaporkan kuesioner."""
    if pengguna is None or not getattr(pengguna, 'is_authenticated', False):
        return False, False
    adalah_pemilik = kuesioner.owner_id == pengguna.id
    sudah_melapor = Report.objects.filter(
        questionnaire=kuesioner,
        reporter=pengguna,
    ).exists()
    return adalah_pemilik, sudah_melapor


def public_questionnaire(request, link_code):
    questionnaire = get_object_or_404(
        Questionnaire.objects.prefetch_related('questions'),
        link_code=link_code,
    )
    if not questionnaire.is_open:
        return render(request, 'forms_app/questionnaire_closed.html', {'questionnaire': questionnaire})
    adalah_pemilik, sudah_melapor = _status_pelaporan_pengguna(questionnaire, request.user)
    return render(request, 'forms_app/questionnaire_preview.html', {
        'questionnaire': questionnaire,
        'preview': False,
        'minimum_seconds': questionnaire.questions.count() * questionnaire.seconds_per_question,
        'adalah_pemilik': adalah_pemilik,
        'sudah_melapor': sudah_melapor,
    })
NAMA_SESSION_ANONIM = 'kunci_anonim_responden'
TAMBAHAN_DETIK_TIDAK_AKTIF_SESI = 600
BATAS_KARAKTER_JAWABAN_SINGKAT = 200
BATAS_KARAKTER_JAWABAN_PANJANG = 1000


def _ambil_atau_buat_kunci_anonim(request):
    """Ambil kunci unik pengisi anonim dari session, atau buat baru jika belum ada."""
    kunci_anonim = request.session.get(NAMA_SESSION_ANONIM, '')
    if not kunci_anonim:
        kunci_anonim = uuid.uuid4().hex
        request.session[NAMA_SESSION_ANONIM] = kunci_anonim
    return kunci_anonim


def _cek_sudah_pernah_mengisi(kuesioner, pengguna, kunci_anonim):
    """Periksa apakah pengguna atau kunci anonim sudah pernah mengirim respons."""
    if pengguna.is_authenticated:
        return Response.objects.filter(
            questionnaire=kuesioner,
            respondent=pengguna,
        ).exists()

    if kunci_anonim:
        return Response.objects.filter(
            questionnaire=kuesioner,
            anonymous_key=kunci_anonim,
        ).exists()

    return False


def _queryset_sesi_aktif_aktor(pengguna, kunci_anonim):
    """Ambil queryset semua sesi pengisian berstatus aktif milik pengguna atau anonim."""
    if pengguna.is_authenticated:
        return SubmissionSession.objects.select_related('questionnaire').filter(
            user=pengguna,
            status=SubmissionSession.SessionStatus.ACTIVE,
        )

    return SubmissionSession.objects.select_related('questionnaire').filter(
        user__isnull=True,
        anonymous_key=kunci_anonim,
        status=SubmissionSession.SessionStatus.ACTIVE,
    )


def _apakah_sesi_sudah_kedaluwarsa(sesi, waktu_sekarang):
    """Periksa apakah sesi melewati waktu minimum ditambah 10 menit tanpa aktivitas."""
    jumlah_soal = sesi.questionnaire.questions.count()
    waktu_minimum = jumlah_soal * sesi.questionnaire.seconds_per_question
    batas_tidak_aktif = timedelta(seconds=waktu_minimum + TAMBAHAN_DETIK_TIDAK_AKTIF_SESI)
    return (waktu_sekarang - sesi.last_activity_at) > batas_tidak_aktif


def _bersihkan_sesi_kedaluwarsa(pengguna, kunci_anonim, waktu_sekarang):
    """Tandai sesi aktif yang melewati batas tidak aktif menjadi berakhir (EXPIRED)."""
    daftar_sesi_aktif = list(_queryset_sesi_aktif_aktor(pengguna, kunci_anonim))
    for sesi in daftar_sesi_aktif:
        if _apakah_sesi_sudah_kedaluwarsa(sesi, waktu_sekarang):
            sesi.status = SubmissionSession.SessionStatus.EXPIRED
            sesi.save(update_fields=['status'])


def _cari_sesi_aktif_lain(kuesioner, pengguna, kunci_anonim):
    """Cari sesi aktif yang masih berjalan pada kuesioner berbeda milik responden yang sama."""
    return (
        _queryset_sesi_aktif_aktor(pengguna, kunci_anonim)
        .exclude(questionnaire=kuesioner)
        .first()
    )


def _batalkan_sesi_aktif_lain(kuesioner, pengguna, kunci_anonim, waktu_sekarang):
    """Batalkan semua sesi aktif pada kuesioner lain sebelum memulai sesi baru."""
    _queryset_sesi_aktif_aktor(pengguna, kunci_anonim).exclude(
        questionnaire=kuesioner,
    ).update(
        status=SubmissionSession.SessionStatus.CANCELLED,
        last_activity_at=waktu_sekarang,
    )


def _ambil_atau_buat_sesi(kuesioner, pengguna, kunci_anonim):
    """Ambil sesi pengisian aktif dari server, atau buat sesi baru dengan waktu mulai server."""
    waktu_sekarang = timezone.now()

    sesi = (
        _queryset_sesi_aktif_aktor(pengguna, kunci_anonim)
        .filter(questionnaire=kuesioner)
        .first()
    )

    # Jika belum ada sesi aktif, catat waktu mulai baru dari jam server
    if sesi is None:
        sesi = SubmissionSession.objects.create(
            questionnaire=kuesioner,
            user=pengguna if pengguna.is_authenticated else None,
            anonymous_key='' if pengguna.is_authenticated else kunci_anonim,
            started_at=waktu_sekarang,
            last_activity_at=waktu_sekarang,
            status=SubmissionSession.SessionStatus.ACTIVE,
        )
    else:
        sesi.last_activity_at = waktu_sekarang
        sesi.save(update_fields=['last_activity_at'])

    return sesi


def _hitung_sisa_detik_server(sesi, batas_waktu_minimum):
    """Hitung sisa waktu minimum (detik) berdasarkan waktu mulai di server."""
    durasi_berjalan = int((timezone.now() - sesi.started_at).total_seconds())
    sisa_detik = batas_waktu_minimum - durasi_berjalan
    if sisa_detik < 0:
        return 0
    return sisa_detik


def _apakah_jawaban_terisi(pertanyaan, nilai_jawaban):
    """Periksa apakah suatu jawaban benar-benar diisi oleh responden."""
    if nilai_jawaban is None:
        return False

    if pertanyaan.question_type == Question.QuestionType.MULTIPLE_CHOICE:
        return isinstance(nilai_jawaban, list) and len(nilai_jawaban) > 0

    if pertanyaan.question_type == Question.QuestionType.RATING:
        return isinstance(nilai_jawaban, int)

    return str(nilai_jawaban).strip() != ''


def _hitung_pertanyaan_terjawab(daftar_pertanyaan, jawaban_tervalidasi):
    """Hitung jumlah pertanyaan yang benar-benar dijawab untuk perhitungan poin."""
    jumlah_terjawab = 0
    for pertanyaan in daftar_pertanyaan:
        nilai_jawaban = jawaban_tervalidasi.get(pertanyaan.id)
        if _apakah_jawaban_terisi(pertanyaan, nilai_jawaban):
            jumlah_terjawab += 1
    return jumlah_terjawab


def _validasi_semua_jawaban(daftar_pertanyaan, data_post):
    """Validasi seluruh jawaban sesuai tipe pertanyaan, status wajib, dan batas panjang."""
    daftar_error = {}
    jawaban_tervalidasi = {}
    jawaban_tersimpan = {}

    for pertanyaan in daftar_pertanyaan:
        nama_field = f'pertanyaan_{pertanyaan.id}'
        tipe = pertanyaan.question_type

        if tipe == Question.QuestionType.MULTIPLE_CHOICE:
            nilai_mentah = data_post.getlist(nama_field)
            jawaban_tersimpan[pertanyaan.id] = nilai_mentah

            if pertanyaan.is_required and len(nilai_mentah) == 0:
                daftar_error[pertanyaan.id] = 'Pilih minimal satu jawaban.'
                continue

            # Pastikan semua opsi yang dipilih benar-benar ada di daftar opsi pertanyaan
            opsi_valid = set(pertanyaan.options or [])
            if any(item not in opsi_valid for item in nilai_mentah):
                daftar_error[pertanyaan.id] = 'Pilihan tidak valid.'
                continue

            jawaban_tervalidasi[pertanyaan.id] = nilai_mentah

        elif tipe in (Question.QuestionType.SINGLE_CHOICE, Question.QuestionType.DROPDOWN):
            nilai_mentah = data_post.get(nama_field, '').strip()
            jawaban_tersimpan[pertanyaan.id] = nilai_mentah

            if pertanyaan.is_required and not nilai_mentah:
                daftar_error[pertanyaan.id] = 'Pertanyaan ini wajib diisi.'
                continue

            if nilai_mentah and nilai_mentah not in (pertanyaan.options or []):
                daftar_error[pertanyaan.id] = 'Pilihan tidak valid.'
                continue

            jawaban_tervalidasi[pertanyaan.id] = nilai_mentah if nilai_mentah else None

        elif tipe == Question.QuestionType.RATING:
            nilai_mentah = data_post.get(nama_field, '').strip()
            jawaban_tersimpan[pertanyaan.id] = nilai_mentah

            if pertanyaan.is_required and not nilai_mentah:
                daftar_error[pertanyaan.id] = 'Pilih nilai rating.'
                continue

            if not nilai_mentah:
                jawaban_tervalidasi[pertanyaan.id] = None
                continue

            try:
                angka_rating = int(nilai_mentah)
            except ValueError:
                daftar_error[pertanyaan.id] = 'Rating harus berupa angka.'
                continue

            if angka_rating < 1 or angka_rating > pertanyaan.rating_max:
                daftar_error[pertanyaan.id] = f'Rating harus antara 1 sampai {pertanyaan.rating_max}.'
                continue

            jawaban_tervalidasi[pertanyaan.id] = angka_rating

        else:
            # Tipe short_text atau long_text
            nilai_mentah = data_post.get(nama_field, '').strip()
            jawaban_tersimpan[pertanyaan.id] = nilai_mentah

            if pertanyaan.is_required and not nilai_mentah:
                daftar_error[pertanyaan.id] = 'Pertanyaan ini wajib diisi.'
                continue

            if tipe == Question.QuestionType.SHORT_TEXT:
                batas_panjang = BATAS_KARAKTER_JAWABAN_SINGKAT
            else:
                batas_panjang = BATAS_KARAKTER_JAWABAN_PANJANG

            if len(nilai_mentah) > batas_panjang:
                daftar_error[pertanyaan.id] = f'Jawaban maksimal {batas_panjang} karakter.'
                continue

            jawaban_tervalidasi[pertanyaan.id] = nilai_mentah

    return jawaban_tervalidasi, jawaban_tersimpan, daftar_error


def isi_kuesioner(request, link_code):
    """Menampilkan halaman pengisian kuesioner dan memproses pengiriman respons."""
    # Lapis pengaman tambahan bila pengguna diblokir saat sesi masih aktif
    if request.user.is_authenticated and getattr(request.user, 'is_blocked', False):
        logout(request)
        raise PermissionDenied('Akun Anda telah diblokir oleh admin.')

    kuesioner = get_object_or_404(Questionnaire, link_code=link_code)
    adalah_pemilik, sudah_melapor = _status_pelaporan_pengguna(kuesioner, request.user)

    # Pastikan kuesioner masih berstatus terbit dan belum kedaluwarsa
    if not kuesioner.is_open:
        return render(
            request,
            'forms_app/isi_kuesioner.html',
            {
                'kuesioner': kuesioner,
                'status_akses': 'tutup',
                'adalah_pemilik': adalah_pemilik,
                'sudah_melapor': sudah_melapor,
            },
        )

    # Tolak akun yang diblokir admin agar tidak dapat mengisi kuesioner
    if request.user.is_authenticated and getattr(request.user, 'is_blocked', False):
        return render(
            request,
            'forms_app/isi_kuesioner.html',
            {
                'kuesioner': kuesioner,
                'status_akses': 'diblokir',
            },
            status=403,
        )

    # Larang pembuat mengisi kuesionernya sendiri sesuai SRS FR-40
    if request.user.is_authenticated and request.user.id == kuesioner.owner_id:
        return render(
            request,
            'forms_app/isi_kuesioner.html',
            {
                'kuesioner': kuesioner,
                'status_akses': 'milik_sendiri',
            },
            status=403,
        )

    # Tolak pengisi anonim jika kuesioner mewajibkan login
    if not kuesioner.allow_anonymous and not request.user.is_authenticated:
        return render(
            request,
            'forms_app/isi_kuesioner.html',
            {
                'kuesioner': kuesioner,
                'status_akses': 'wajib_login',
                'adalah_pemilik': adalah_pemilik,
                'sudah_melapor': sudah_melapor,
            },
        )

    kunci_anonim = ''
    if not request.user.is_authenticated:
        kunci_anonim = _ambil_atau_buat_kunci_anonim(request)

    # Cegah pengisian ulang jika sudah pernah mengirim respons
    if _cek_sudah_pernah_mengisi(kuesioner, request.user, kunci_anonim):
        return render(
            request,
            'forms_app/isi_kuesioner.html',
            {
                'kuesioner': kuesioner,
                'status_akses': 'sudah_mengisi',
                'adalah_pemilik': adalah_pemilik,
                'sudah_melapor': sudah_melapor,
            },
        )

    waktu_sekarang = timezone.now()
    aksi_sesi = request.POST.get('aksi_sesi', '') if request.method == 'POST' else ''

    # Bersihkan sesi lama yang sudah melewati batas tidak aktif (waktu minimum + 10 menit)
    _bersihkan_sesi_kedaluwarsa(request.user, kunci_anonim, waktu_sekarang)

    # Tangani pembatalan sesi aktif pada kuesioner ini
    if request.method == 'POST' and aksi_sesi == 'batal_sesi':
        _queryset_sesi_aktif_aktor(request.user, kunci_anonim).filter(
            questionnaire=kuesioner,
        ).update(
            status=SubmissionSession.SessionStatus.CANCELLED,
            last_activity_at=waktu_sekarang,
        )
        return render(
            request,
            'forms_app/isi_kuesioner.html',
            {
                'kuesioner': kuesioner,
                'status_akses': 'dibatalkan',
            },
        )

    # Tegakkan aturan satu sesi pengisian aktif per responden sesuai SRS FR-33
    sesi_aktif_lain = _cari_sesi_aktif_lain(kuesioner, request.user, kunci_anonim)
    if sesi_aktif_lain is not None:
        if request.method == 'POST' and aksi_sesi == 'ganti_sesi':
            with transaction.atomic():
                _batalkan_sesi_aktif_lain(kuesioner, request.user, kunci_anonim, waktu_sekarang)
                _ambil_atau_buat_sesi(kuesioner, request.user, kunci_anonim)
            return redirect('forms_app:isi_kuesioner', link_code=kuesioner.link_code)

        status_http = 409 if request.method == 'POST' else 200
        return render(
            request,
            'forms_app/isi_kuesioner.html',
            {
                'kuesioner': kuesioner,
                'status_akses': 'konflik_sesi',
                'sesi_aktif_lain': sesi_aktif_lain,
                'kuesioner_aktif_lain': sesi_aktif_lain.questionnaire,
            },
            status=status_http,
        )

    daftar_pertanyaan = list(kuesioner.questions.order_by('order', 'id'))
    jumlah_pertanyaan = len(daftar_pertanyaan)
    batas_waktu_minimum = jumlah_pertanyaan * kuesioner.seconds_per_question
    sesi_pengisian = _ambil_atau_buat_sesi(kuesioner, request.user, kunci_anonim)

    daftar_error = {}
    jawaban_tersimpan = {}

    if request.method == 'POST':
        jawaban_tervalidasi, jawaban_tersimpan, daftar_error = _validasi_semua_jawaban(
            daftar_pertanyaan,
            request.POST,
        )

        if not daftar_error:
            waktu_kirim = timezone.now()
            durasi_detik = max(0, int((waktu_kirim - sesi_pengisian.started_at).total_seconds()))

            # Cek di server apakah pengisi mengirim lebih cepat dari waktu minimum
            apakah_terlalu_cepat = durasi_detik < batas_waktu_minimum

            # Hitung poin hanya dari pertanyaan yang benar-benar dijawab responden
            jumlah_pertanyaan_terjawab = _hitung_pertanyaan_terjawab(
                daftar_pertanyaan,
                jawaban_tervalidasi,
            )

            berhak_poin, poin_didapat = tentukan_kelayakan_poin(
                kuesioner=kuesioner,
                responden=request.user,
                apakah_terlalu_cepat=apakah_terlalu_cepat,
                jumlah_pertanyaan_terjawab=jumlah_pertanyaan_terjawab,
            )

            try:
                with transaction.atomic():
                    respons_baru = Response.objects.create(
                        questionnaire=kuesioner,
                        respondent=request.user if request.user.is_authenticated else None,
                        anonymous_key='' if request.user.is_authenticated else kunci_anonim,
                        started_at=sesi_pengisian.started_at,
                        submitted_at=waktu_kirim,
                        duration_seconds=durasi_detik,
                        is_too_fast=apakah_terlalu_cepat,
                        is_counted=berhak_poin,
                        points_awarded=poin_didapat,
                    )

                    # Simpan setiap jawaban ke tabel forms_answer
                    daftar_objek_jawaban = []
                    for pertanyaan in daftar_pertanyaan:
                        daftar_objek_jawaban.append(
                            Answer(
                                response=respons_baru,
                                question=pertanyaan,
                                value=jawaban_tervalidasi.get(pertanyaan.id),
                            )
                        )
                    Answer.objects.bulk_create(daftar_objek_jawaban)

                    # Tutup sesi pengisian agar tidak dapat dipakai ulang
                    sesi_pengisian.status = SubmissionSession.SessionStatus.SUBMITTED
                    sesi_pengisian.last_activity_at = waktu_kirim
                    sesi_pengisian.save(update_fields=['status', 'last_activity_at'])

                    # Catat ke buku besar poin jika memenuhi seluruh syarat validitas
                    if berhak_poin:
                        catat_poin_ke_buku_besar(
                            pengguna=request.user,
                            kuesioner=kuesioner,
                            respons=respons_baru,
                            jumlah_poin=poin_didapat,
                        )
            except IntegrityError:
                return render(
                    request,
                    'forms_app/isi_kuesioner.html',
                    {
                        'kuesioner': kuesioner,
                        'status_akses': 'sudah_mengisi',
                    },
                )

            request.session['id_respons_terakhir'] = respons_baru.id
            return redirect('forms_app:selesai_pengisian', link_code=kuesioner.link_code)

    sisa_detik = _hitung_sisa_detik_server(sesi_pengisian, batas_waktu_minimum)

    # Susun data per pertanyaan agar mudah dirender di template tanpa filter tambahan
    daftar_baris_pertanyaan = []
    for pertanyaan in daftar_pertanyaan:
        daftar_baris_pertanyaan.append({
            'pertanyaan': pertanyaan,
            'nilai': jawaban_tersimpan.get(pertanyaan.id, ''),
            'error': daftar_error.get(pertanyaan.id, ''),
            'daftar_rating': range(1, pertanyaan.rating_max + 1),
        })

    context = {
        'kuesioner': kuesioner,
        'status_akses': 'bisa_isi',
        'daftar_baris_pertanyaan': daftar_baris_pertanyaan,
        'jumlah_pertanyaan': jumlah_pertanyaan,
        'sesi_pengisian': sesi_pengisian,
        'batas_waktu_minimum': batas_waktu_minimum,
        'sisa_detik': sisa_detik,
        'ada_error': bool(daftar_error),
        'adalah_pemilik': adalah_pemilik,
        'sudah_melapor': sudah_melapor,
    }
    return render(request, 'forms_app/isi_kuesioner.html', context)


@wajib_pengguna(perlu_verifikasi_email=True)
@require_http_methods(['GET', 'POST'])
def laporkan_kuesioner(request, link_code):
    """Menampilkan dan memproses formulir pelaporan kuesioner oleh akun terverifikasi."""
    kuesioner = get_object_or_404(Questionnaire, link_code=link_code)

    # Tolak akses pelaporan untuk draf pribadi agar judul/tautan draf tidak bocor
    if kuesioner.status == Questionnaire.Status.DRAFT:
        raise Http404('Kuesioner tidak ditemukan.')

    adalah_pemilik = kuesioner.owner_id == request.user.id
    sudah_melapor = Report.objects.filter(
        questionnaire=kuesioner,
        reporter=request.user,
    ).exists()
    kuesioner_tersedia_dilaporkan = kuesioner.status == Questionnaire.Status.PUBLISHED

    if request.method == 'POST':
        if adalah_pemilik:
            messages.error(request, 'Anda tidak dapat melaporkan kuesioner milik sendiri.')
            return redirect('forms_app:laporkan_kuesioner', link_code=kuesioner.link_code)

        if sudah_melapor:
            messages.warning(
                request,
                'Anda sudah pernah melaporkan kuesioner ini. Setiap akun terverifikasi hanya dapat mengirim satu laporan per kuesioner.',
            )
            return redirect('forms_app:laporkan_kuesioner', link_code=kuesioner.link_code)

        if not kuesioner_tersedia_dilaporkan:
            messages.info(
                request,
                'Kuesioner ini sudah disembunyikan atau tidak lagi aktif untuk dilaporkan.',
            )
            return redirect('forms_app:laporkan_kuesioner', link_code=kuesioner.link_code)

        formulir_laporan = FormulirLaporanKuesioner(request.POST)
        if formulir_laporan.is_valid():
            try:
                _laporan_baru, disembunyikan_otomatis, _jumlah_pelapor = buat_laporan_kuesioner(
                    kuesioner=kuesioner,
                    pelapor=request.user,
                    alasan=formulir_laporan.cleaned_data['reason'],
                    catatan=formulir_laporan.cleaned_data['note'],
                )
            except IntegrityError:
                messages.warning(
                    request,
                    'Anda sudah pernah melaporkan kuesioner ini. Setiap akun terverifikasi hanya dapat mengirim satu laporan per kuesioner.',
                )
                return redirect('forms_app:laporkan_kuesioner', link_code=kuesioner.link_code)

            if disembunyikan_otomatis:
                messages.success(
                    request,
                    'Laporan Anda telah dikirim. Kuesioner ini otomatis disembunyikan sementara menunggu peninjauan admin.',
                )
            else:
                messages.success(
                    request,
                    'Laporan Anda berhasil dikirim dan akan ditinjau oleh admin.',
                )
            return redirect('forms_app:laporkan_kuesioner', link_code=kuesioner.link_code)
    else:
        formulir_laporan = FormulirLaporanKuesioner()

    context = {
        'kuesioner': kuesioner,
        'formulir_laporan': formulir_laporan,
        'adalah_pemilik': adalah_pemilik,
        'sudah_melapor': sudah_melapor,
        'kuesioner_tersedia_dilaporkan': kuesioner_tersedia_dilaporkan,
        'batas_pelapor': BATAS_PELAPOR_SEMBUNYIKAN,
    }
    return render(request, 'forms_app/laporkan_kuesioner.html', context)


def selesai_pengisian(request, link_code):
    """Menampilkan ringkasan setelah respons disimpan, label terlalu cepat, dan alasan jika 0 poin."""
    kuesioner = get_object_or_404(Questionnaire, link_code=link_code)
    id_respons = request.session.get('id_respons_terakhir')
    respons_terakhir = None

    if id_respons is not None:
        respons_terakhir = Response.objects.filter(
            id=id_respons,
            questionnaire=kuesioner,
        ).first()

    # Fallback cari respons milik pengguna/anonim jika session id tidak tersedia
    if respons_terakhir is None:
        if request.user.is_authenticated:
            respons_terakhir = Response.objects.filter(
                questionnaire=kuesioner,
                respondent=request.user,
            ).first()
        else:
            kunci_anonim = request.session.get(NAMA_SESSION_ANONIM, '')
            if kunci_anonim:
                respons_terakhir = Response.objects.filter(
                    questionnaire=kuesioner,
                    anonymous_key=kunci_anonim,
                ).first()

    jumlah_pertanyaan = kuesioner.questions.count()
    batas_waktu_minimum = jumlah_pertanyaan * kuesioner.seconds_per_question
    total_skor_pengguna = compute_score(request.user)

    # Hitung ulang jumlah pertanyaan yang dijawab dari tabel forms_answer
    jumlah_pertanyaan_terjawab = 0
    if respons_terakhir is not None:
        daftar_jawaban_tersimpan = respons_terakhir.answers.select_related('question')
        for item_jawaban in daftar_jawaban_tersimpan:
            if _apakah_jawaban_terisi(item_jawaban.question, item_jawaban.value):
                jumlah_pertanyaan_terjawab += 1

    # Susun alasan yang jelas apabila responden mendapat 0 poin
    daftar_alasan_nol_poin = tentukan_daftar_alasan_nol_poin(
        kuesioner=kuesioner,
        responden=request.user,
        respons=respons_terakhir,
        batas_waktu_minimum=batas_waktu_minimum,
        jumlah_pertanyaan_terjawab=jumlah_pertanyaan_terjawab,
    )
    alasan_nol_poin = ' '.join(daftar_alasan_nol_poin)

    context = {
        'kuesioner': kuesioner,
        'respons_terakhir': respons_terakhir,
        'jumlah_pertanyaan': jumlah_pertanyaan,
        'jumlah_pertanyaan_terjawab': jumlah_pertanyaan_terjawab,
        'batas_waktu_minimum': batas_waktu_minimum,
        'total_skor_pengguna': total_skor_pengguna,
        'daftar_alasan_nol_poin': daftar_alasan_nol_poin,
        'alasan_nol_poin': alasan_nol_poin,
    }
    return render(request, 'forms_app/selesai_pengisian.html', context)


@require_safe
def beranda_publik(request):
    """Menampilkan beranda publik berisi kuesioner aktif, filter bahasa, urutan, dan peringkat pembuat."""
    waktu_sekarang = timezone.now()
    bahasa_aktif = request.GET.get('bahasa', '').strip()
    urutan_aktif = request.GET.get('urutan', 'peringkat').strip()

    if urutan_aktif not in ('peringkat', 'jawaban_sedikit', 'terbaru'):
        urutan_aktif = 'peringkat'

    # Ambil seluruh kuesioner terbit yang belum kedaluwarsa dari pemilik yang tidak diblokir
    kuesioner_aktif_qs = (
        Questionnaire.objects.filter(
            status=Questionnaire.Status.PUBLISHED,
            expires_at__gt=waktu_sekarang,
            owner__is_blocked=False,
        )
        .select_related('owner')
        .annotate(
            jumlah_jawaban=Count('responses', distinct=True),
            jumlah_pertanyaan=Count('questions', distinct=True),
        )
    )

    semua_kuesioner_aktif = list(kuesioner_aktif_qs)

    # Hitung skor tiap pembuat dari seluruh kuesioner aktif (tidak terpengaruh filter bahasa)
    peta_pembuat = {}
    for kuesioner in semua_kuesioner_aktif:
        pemilik = kuesioner.owner
        if pemilik.id not in peta_pembuat:
            rincian_skor = hitung_rincian_skor(pemilik, waktu_sekarang=waktu_sekarang)
            peta_pembuat[pemilik.id] = {
                'pembuat': pemilik,
                'skor': rincian_skor['skor_akhir'],
                'poin_terluruh': rincian_skor['poin_terluruh'],
                'total_poin_seumur_hidup': rincian_skor['total_poin_seumur_hidup'],
                'bonus_seumur_hidup': rincian_skor['bonus_seumur_hidup'],
                'jumlah_kuesioner_aktif': 0,
            }
        peta_pembuat[pemilik.id]['jumlah_kuesioner_aktif'] += 1

    daftar_peringkat_pembuat = sorted(
        peta_pembuat.values(),
        key=lambda item: (
            -item['skor'],
            -item['total_poin_seumur_hidup'],
            item['pembuat'].date_joined,
            item['pembuat'].id,
        ),
    )

    # Terapkan filter bahasa hanya pada daftar kuesioner yang tampil
    kode_bahasa_valid = {kode for kode, _ in Questionnaire.Language.choices}
    if bahasa_aktif in kode_bahasa_valid:
        kuesioner_tersaring = [
            kuesioner
            for kuesioner in semua_kuesioner_aktif
            if kuesioner.language == bahasa_aktif
        ]
    else:
        bahasa_aktif = ''
        kuesioner_tersaring = semua_kuesioner_aktif

    daftar_kuesioner = []
    for kuesioner in kuesioner_tersaring:
        info_pembuat = peta_pembuat[kuesioner.owner_id]
        daftar_kuesioner.append({
            'kuesioner': kuesioner,
            'skor_pembuat': info_pembuat['skor'],
            'jumlah_jawaban': kuesioner.jumlah_jawaban,
            'jumlah_pertanyaan': kuesioner.jumlah_pertanyaan,
            'estimasi_menit': max(
                1,
                round((kuesioner.jumlah_pertanyaan * kuesioner.seconds_per_question) / 60),
            ),
        })

    # Urutkan daftar kuesioner sesuai pilihan pengguna
    if urutan_aktif == 'jawaban_sedikit':
        daftar_kuesioner.sort(
            key=lambda item: (
                item['jumlah_jawaban'],
                -item['skor_pembuat'],
                item['kuesioner'].owner.date_joined,
                -item['kuesioner'].created_at.timestamp(),
            )
        )
    elif urutan_aktif == 'terbaru':
        daftar_kuesioner.sort(
            key=lambda item: -(
                item['kuesioner'].published_at or item['kuesioner'].created_at
            ).timestamp()
        )
    else:
        daftar_kuesioner.sort(
            key=lambda item: (
                -item['skor_pembuat'],
                item['kuesioner'].owner.date_joined,
                -item['kuesioner'].created_at.timestamp(),
            )
        )

    context = {
        'daftar_kuesioner': daftar_kuesioner,
        'daftar_peringkat_pembuat': daftar_peringkat_pembuat,
        'bahasa_aktif': bahasa_aktif,
        'urutan_aktif': urutan_aktif,
        'pilihan_bahasa': Questionnaire.Language.choices,
        'total_kuesioner_aktif': len(semua_kuesioner_aktif),
    }
    return render(request, 'forms_app/beranda.html', context)
