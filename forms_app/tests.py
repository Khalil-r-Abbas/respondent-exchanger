from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from core.models import PointLedger
from forms_app.models import Answer, Question, Questionnaire, Report, Response, SubmissionSession


User = get_user_model()


class DatabaseModelRulesTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username='pemilik_1',
            email='pemilik1@example.com',
            password='Password123!',
            email_verified=True,
        )
        self.respondent = User.objects.create_user(
            username='pengisi_1',
            email='pengisi1@example.com',
            password='Password123!',
            email_verified=True,
        )
        self.other_user = User.objects.create_user(
            username='pengisi_2',
            email='pengisi2@example.com',
            password='Password123!',
            email_verified=True,
        )
        self.questionnaire = Questionnaire.objects.create(
            owner=self.owner,
            title='Kuesioner Uji Relasi',
            description='Deskripsi uji',
            language=Questionnaire.Language.INDONESIAN,
            status=Questionnaire.Status.PUBLISHED,
            published_at=timezone.now(),
            expires_at=timezone.now() + timedelta(days=3),
        )
        self.question = Question.objects.create(
            questionnaire=self.questionnaire,
            order=1,
            question_type=Question.QuestionType.SHORT_TEXT,
            text='Bagaimana pendapat Anda?',
            is_required=True,
        )

    def test_delete_questionnaire_cascades_questions_and_preserves_point_ledger(self):
        now = timezone.now()
        resp = Response.objects.create(
            questionnaire=self.questionnaire,
            respondent=self.respondent,
            started_at=now - timedelta(seconds=25),
            submitted_at=now,
            duration_seconds=25,
            is_too_fast=False,
            is_counted=True,
            points_awarded=1,
        )
        Answer.objects.create(response=resp, question=self.question, value='Bagus')
        ledger = PointLedger.objects.create(
            user=self.respondent,
            questionnaire=self.questionnaire,
            response=resp,
            points=1,
        )

        self.questionnaire.delete()

        self.assertEqual(Question.objects.count(), 0)
        self.assertEqual(Response.objects.count(), 0)
        self.assertEqual(Answer.objects.count(), 0)

        ledger.refresh_from_db()
        self.assertEqual(ledger.points, 1)
        self.assertIsNone(ledger.questionnaire)
        self.assertIsNone(ledger.response)

    def test_delete_account_anonymizes_responses_and_removes_owned_questionnaires(self):
        now = timezone.now()
        resp = Response.objects.create(
            questionnaire=self.questionnaire,
            respondent=self.respondent,
            started_at=now - timedelta(seconds=30),
            submitted_at=now,
            duration_seconds=30,
            is_counted=True,
            points_awarded=1,
        )
        Answer.objects.create(response=resp, question=self.question, value='Mantap')
        PointLedger.objects.create(
            user=self.respondent,
            questionnaire=self.questionnaire,
            response=resp,
            points=1,
        )

        # Hapus akun pengisi: respons tetap ada dengan respondent=None (anonim)
        self.respondent.delete()

        resp.refresh_from_db()
        self.assertIsNone(resp.respondent)
        self.assertEqual(resp.answers.count(), 1)
        self.assertEqual(PointLedger.objects.count(), 0)

        # Hapus akun pemilik: kuesioner miliknya ikut terhapus
        self.owner.delete()
        self.assertEqual(Questionnaire.objects.count(), 0)

    def test_unique_one_report_per_reporter_per_questionnaire(self):
        Report.objects.create(
            questionnaire=self.questionnaire,
            reporter=self.respondent,
            reason=Report.Reason.SPAM,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Report.objects.create(
                    questionnaire=self.questionnaire,
                    reporter=self.respondent,
                    reason=Report.Reason.OTHER,
                )

    def test_unique_one_response_per_account_per_questionnaire_allows_multiple_anonymous(self):
        now = timezone.now()
        Response.objects.create(
            questionnaire=self.questionnaire,
            respondent=self.respondent,
            started_at=now - timedelta(seconds=20),
            submitted_at=now,
            duration_seconds=20,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Response.objects.create(
                    questionnaire=self.questionnaire,
                    respondent=self.respondent,
                    started_at=now - timedelta(seconds=20),
                    submitted_at=now,
                    duration_seconds=20,
                )

        # Dua respons anonim dengan anonymous_key berbeda atau kosong tetap diizinkan
        Response.objects.create(
            questionnaire=self.questionnaire,
            respondent=None,
            anonymous_key='browser-a',
            started_at=now - timedelta(seconds=20),
            submitted_at=now,
            duration_seconds=20,
        )
        Response.objects.create(
            questionnaire=self.questionnaire,
            respondent=None,
            anonymous_key='browser-b',
            started_at=now - timedelta(seconds=20),
            submitted_at=now,
            duration_seconds=20,
        )
        Response.objects.create(
            questionnaire=self.questionnaire,
            respondent=None,
            anonymous_key='',
            started_at=now - timedelta(seconds=20),
            submitted_at=now,
            duration_seconds=20,
        )
        Response.objects.create(
            questionnaire=self.questionnaire,
            respondent=None,
            anonymous_key='',
            started_at=now - timedelta(seconds=20),
            submitted_at=now,
            duration_seconds=20,
        )
        self.assertEqual(Response.objects.filter(questionnaire=self.questionnaire).count(), 5)

        # Anonymous key non-kosong yang sama pada kuesioner yang sama harus ditolak
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Response.objects.create(
                    questionnaire=self.questionnaire,
                    respondent=None,
                    anonymous_key='browser-a',
                    started_at=now - timedelta(seconds=20),
                    submitted_at=now,
                    duration_seconds=20,
                )

    def test_questionnaire_indexes_and_session_creation(self):
        index_fields = [tuple(idx.fields) for idx in Questionnaire._meta.indexes]
        self.assertIn(('link_code',), index_fields)
        self.assertIn(('expires_at',), index_fields)

        session = SubmissionSession.objects.create(
            questionnaire=self.questionnaire,
            user=self.other_user,
        )
        self.assertEqual(session.status, SubmissionSession.SessionStatus.ACTIVE)


class SeedDemoCommandTests(TestCase):
    def test_seed_demo_is_idempotent_and_populates_expected_counts(self):
        call_command('seed_demo')
        call_command('seed_demo')

        self.assertEqual(User.objects.count(), 5)
        self.assertEqual(Questionnaire.objects.count(), 8)
        self.assertGreaterEqual(Response.objects.count(), 6)
        self.assertGreaterEqual(PointLedger.objects.count(), 4)


class PengisianDanPoinTests(TestCase):
    def setUp(self):
        self.pemilik = User.objects.create_user(
            username='pemilik_uji',
            email='pemilik_uji@example.com',
            password='Password123!',
            email_verified=True,
        )
        self.responden = User.objects.create_user(
            username='responden_uji',
            email='responden_uji@example.com',
            password='Password123!',
            email_verified=True,
        )
        self.belum_verifikasi = User.objects.create_user(
            username='belum_verif',
            email='belum_verif@example.com',
            password='Password123!',
            email_verified=False,
        )
        self.kuesioner = Questionnaire.objects.create(
            owner=self.pemilik,
            link_code='uji_pengisian_01',
            title='Kuesioner Pengisian & Poin',
            description='Uji alur pengisian dan timer server',
            language=Questionnaire.Language.INDONESIAN,
            status=Questionnaire.Status.PUBLISHED,
            allow_anonymous=True,
            seconds_per_question=10,
            published_at=timezone.now(),
            expires_at=timezone.now() + timedelta(days=2),
        )
        self.q1 = Question.objects.create(
            questionnaire=self.kuesioner,
            order=1,
            question_type=Question.QuestionType.SINGLE_CHOICE,
            text='Pilih satu opsi',
            is_required=True,
            options=['A', 'B'],
        )
        self.q2 = Question.objects.create(
            questionnaire=self.kuesioner,
            order=2,
            question_type=Question.QuestionType.RATING,
            text='Beri rating',
            is_required=True,
            rating_max=5,
        )

    def test_sesi_pengisian_dibuat_dan_dilanjutkan_dari_server(self):
        self.client.force_login(self.responden)
        url = f'/q/{self.kuesioner.link_code}/'

        res1 = self.client.get(url)
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(SubmissionSession.objects.count(), 1)
        sesi_awal = SubmissionSession.objects.first()

        # Membuka ulang halaman harus melanjutkan sesi yang sama, bukan membuat baru
        res2 = self.client.get(url)
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(SubmissionSession.objects.count(), 1)
        self.assertEqual(res2.context['sesi_pengisian'].id, sesi_awal.id)
        self.assertEqual(res2.context['batas_waktu_minimum'], 20)

    def test_kirim_terlalu_cepat_tetap_simpan_tanpa_poin(self):
        from core.points import compute_score

        self.client.force_login(self.responden)
        url = f'/q/{self.kuesioner.link_code}/'

        self.client.get(url)
        res_post = self.client.post(
            url,
            {
                f'pertanyaan_{self.q1.id}': 'A',
                f'pertanyaan_{self.q2.id}': '4',
            },
        )
        url_selesai = f'/q/{self.kuesioner.link_code}/selesai/'
        self.assertRedirects(res_post, url_selesai)

        respons = Response.objects.get(questionnaire=self.kuesioner, respondent=self.responden)
        self.assertTrue(respons.is_too_fast)
        self.assertFalse(respons.is_counted)
        self.assertEqual(respons.points_awarded, 0)
        self.assertEqual(Answer.objects.filter(response=respons).count(), 2)
        self.assertEqual(PointLedger.objects.count(), 0)
        self.assertEqual(compute_score(self.responden), 0)

        # Halaman selesai harus menampilkan label dikirim terlalu cepat dan alasan 0 poin
        res_selesai = self.client.get(url_selesai)
        self.assertEqual(res_selesai.status_code, 200)
        self.assertContains(res_selesai, 'Dikirim terlalu cepat')
        self.assertContains(res_selesai, '0 poin')
        self.assertTrue(res_selesai.context['daftar_alasan_nol_poin'])

    def test_kirim_sesuai_waktu_mendapat_poin_dan_update_compute_score(self):
        from core.points import compute_score

        self.client.force_login(self.responden)
        url = f'/q/{self.kuesioner.link_code}/'
        self.client.get(url)

        # Simulasikan waktu mulai di server sudah melewati batas minimum (20 detik)
        sesi = SubmissionSession.objects.get(questionnaire=self.kuesioner, user=self.responden)
        sesi.started_at = timezone.now() - timedelta(seconds=25)
        sesi.save(update_fields=['started_at'])

        res_post = self.client.post(
            url,
            {
                f'pertanyaan_{self.q1.id}': 'B',
                f'pertanyaan_{self.q2.id}': '5',
            },
        )
        self.assertRedirects(res_post, f'/q/{self.kuesioner.link_code}/selesai/')

        respons = Response.objects.get(questionnaire=self.kuesioner, respondent=self.responden)
        self.assertFalse(respons.is_too_fast)
        self.assertTrue(respons.is_counted)
        self.assertEqual(respons.points_awarded, 2)
        self.assertEqual(PointLedger.objects.filter(user=self.responden).count(), 1)
        self.assertEqual(compute_score(self.responden), 2)

        sesi.refresh_from_db()
        self.assertEqual(sesi.status, SubmissionSession.SessionStatus.SUBMITTED)

        # Pengisian ulang oleh pengguna yang sama harus ditolak
        res_ulang = self.client.get(url)
        self.assertEqual(res_ulang.context['status_akses'], 'sudah_mengisi')

    def test_pemilik_dilarang_mengisi_kuesioner_sendiri(self):
        from core.points import compute_score

        self.client.force_login(self.pemilik)
        url = f'/q/{self.kuesioner.link_code}/'

        res_get = self.client.get(url)
        self.assertEqual(res_get.status_code, 403)
        self.assertEqual(res_get.context['status_akses'], 'milik_sendiri')
        self.assertEqual(SubmissionSession.objects.filter(user=self.pemilik).count(), 0)

        res_post = self.client.post(
            url,
            {
                f'pertanyaan_{self.q1.id}': 'A',
                f'pertanyaan_{self.q2.id}': '3',
            },
        )
        self.assertEqual(res_post.status_code, 403)
        self.assertEqual(Response.objects.filter(respondent=self.pemilik).count(), 0)
        self.assertEqual(PointLedger.objects.count(), 0)
        self.assertEqual(compute_score(self.pemilik), 0)

    def test_belum_verifikasi_tidak_mendapat_poin_dan_tampil_alasan(self):
        from core.points import compute_score

        self.client.force_login(self.belum_verifikasi)
        url = f'/q/{self.kuesioner.link_code}/'
        self.client.get(url)

        sesi = SubmissionSession.objects.get(questionnaire=self.kuesioner, user=self.belum_verifikasi)
        sesi.started_at = timezone.now() - timedelta(seconds=30)
        sesi.save(update_fields=['started_at'])

        res_post = self.client.post(
            url,
            {
                f'pertanyaan_{self.q1.id}': 'A',
                f'pertanyaan_{self.q2.id}': '3',
            },
        )
        url_selesai = f'/q/{self.kuesioner.link_code}/selesai/'
        self.assertRedirects(res_post, url_selesai)
        self.assertEqual(compute_score(self.belum_verifikasi), 0)
        self.assertEqual(PointLedger.objects.count(), 0)

        res_selesai = self.client.get(url_selesai)
        self.assertContains(res_selesai, 'belum terverifikasi')

    def test_pengisian_anonim_tersimpan_tanpa_poin_dan_compute_score_abaikan_revoked(self):
        from core.points import compute_score

        url = f'/q/{self.kuesioner.link_code}/'
        self.client.get(url)
        sesi = SubmissionSession.objects.get(questionnaire=self.kuesioner, user__isnull=True)
        sesi.started_at = timezone.now() - timedelta(seconds=30)
        sesi.save(update_fields=['started_at'])

        res_post = self.client.post(
            url,
            {
                f'pertanyaan_{self.q1.id}': 'A',
                f'pertanyaan_{self.q2.id}': '5',
            },
        )
        url_selesai = f'/q/{self.kuesioner.link_code}/selesai/'
        self.assertRedirects(res_post, url_selesai)

        respons_anonim = Response.objects.get(questionnaire=self.kuesioner, respondent__isnull=True)
        self.assertFalse(respons_anonim.is_too_fast)
        self.assertFalse(respons_anonim.is_counted)
        self.assertEqual(respons_anonim.points_awarded, 0)

        # Halaman selesai menjelaskan alasan 0 poin bagi pengisi anonim
        res_selesai = self.client.get(url_selesai)
        self.assertContains(res_selesai, 'pengisi anonim')

        # Uji compute_score mengabaikan entri poin yang dicabut
        PointLedger.objects.create(user=self.responden, points=3, is_revoked=False)
        PointLedger.objects.create(user=self.responden, points=5, is_revoked=True)
        self.assertEqual(compute_score(self.responden), 3)

    def test_lima_pertanyaan_dua_opsional_jawab_tiga_wajib_dapat_3_poin_dan_uji_terlalu_cepat(self):
        from core.points import compute_score

        responden_cepat = User.objects.create_user(
            username='responden_cepat',
            email='responden_cepat@example.com',
            password='Password123!',
            email_verified=True,
        )
        kuesioner_lima = Questionnaire.objects.create(
            owner=self.pemilik,
            link_code='uji_lima_soal_01',
            title='Kuesioner Lima Pertanyaan',
            description='Tiga wajib dan dua opsional',
            language=Questionnaire.Language.INDONESIAN,
            status=Questionnaire.Status.PUBLISHED,
            allow_anonymous=True,
            seconds_per_question=10,
            published_at=timezone.now(),
            expires_at=timezone.now() + timedelta(days=3),
        )
        p1 = Question.objects.create(
            questionnaire=kuesioner_lima,
            order=1,
            question_type=Question.QuestionType.SHORT_TEXT,
            text='Pertanyaan wajib 1',
            is_required=True,
        )
        p2 = Question.objects.create(
            questionnaire=kuesioner_lima,
            order=2,
            question_type=Question.QuestionType.SINGLE_CHOICE,
            text='Pertanyaan wajib 2',
            is_required=True,
            options=['Pilihan 1', 'Pilihan 2'],
        )
        p3 = Question.objects.create(
            questionnaire=kuesioner_lima,
            order=3,
            question_type=Question.QuestionType.RATING,
            text='Pertanyaan wajib 3',
            is_required=True,
            rating_max=5,
        )
        p4_opsional = Question.objects.create(
            questionnaire=kuesioner_lima,
            order=4,
            question_type=Question.QuestionType.LONG_TEXT,
            text='Pertanyaan opsional 1',
            is_required=False,
        )
        p5_opsional = Question.objects.create(
            questionnaire=kuesioner_lima,
            order=5,
            question_type=Question.QuestionType.MULTIPLE_CHOICE,
            text='Pertanyaan opsional 2',
            is_required=False,
            options=['Opsi X', 'Opsi Y'],
        )

        url = f'/q/{kuesioner_lima.link_code}/'
        url_selesai = f'/q/{kuesioner_lima.link_code}/selesai/'
        data_tiga_wajib = {
            f'pertanyaan_{p1.id}': 'Jawaban wajib satu',
            f'pertanyaan_{p2.id}': 'Pilihan 1',
            f'pertanyaan_{p3.id}': '4',
            f'pertanyaan_{p4_opsional.id}': '',
        }

        # Kasus 1: Responden terverifikasi menjawab 3 pertanyaan wajib dan memenuhi waktu minimum (50 detik)
        self.client.force_login(self.responden)
        self.client.get(url)
        sesi_valid = SubmissionSession.objects.get(questionnaire=kuesioner_lima, user=self.responden)
        sesi_valid.started_at = timezone.now() - timedelta(seconds=55)
        sesi_valid.save(update_fields=['started_at'])

        res_valid = self.client.post(url, data_tiga_wajib)
        self.assertRedirects(res_valid, url_selesai)

        respons_valid = Response.objects.get(questionnaire=kuesioner_lima, respondent=self.responden)
        self.assertFalse(respons_valid.is_too_fast)
        self.assertTrue(respons_valid.is_counted)
        self.assertEqual(respons_valid.points_awarded, 3)
        self.assertEqual(PointLedger.objects.get(response=respons_valid).points, 3)
        self.assertEqual(compute_score(self.responden), 3)

        halaman_selesai_valid = self.client.get(url_selesai)
        self.assertContains(halaman_selesai_valid, '+3 Poin')
        self.assertContains(halaman_selesai_valid, '3 dari 5 pertanyaan')

        # Kasus 2: Responden lain mengirim terlalu cepat (< 50 detik) -> tersimpan, berlabel, 0 poin
        self.client.force_login(responden_cepat)
        self.client.get(url)
        res_cepat = self.client.post(url, data_tiga_wajib)
        self.assertRedirects(res_cepat, url_selesai)

        respons_cepat = Response.objects.get(questionnaire=kuesioner_lima, respondent=responden_cepat)
        self.assertTrue(respons_cepat.is_too_fast)
        self.assertFalse(respons_cepat.is_counted)
        self.assertEqual(respons_cepat.points_awarded, 0)
        self.assertEqual(Answer.objects.filter(response=respons_cepat).count(), 5)
        self.assertEqual(
            Answer.objects.get(response=respons_cepat, question=p1).value,
            'Jawaban wajib satu',
        )
        self.assertEqual(
            Answer.objects.get(response=respons_cepat, question=p5_opsional).value,
            [],
        )
        self.assertEqual(PointLedger.objects.filter(user=responden_cepat).count(), 0)
        self.assertEqual(compute_score(responden_cepat), 0)

        halaman_selesai_cepat = self.client.get(url_selesai)
        self.assertContains(halaman_selesai_cepat, 'Dikirim terlalu cepat')
        self.assertContains(halaman_selesai_cepat, '0 poin')

    def test_satu_sesi_aktif_peringatan_ganti_sesi_dan_tombol_batal(self):
        kuesioner_kedua = Questionnaire.objects.create(
            owner=self.pemilik,
            link_code='uji_pengisian_02',
            title='Kuesioner Kedua',
            language=Questionnaire.Language.INDONESIAN,
            status=Questionnaire.Status.PUBLISHED,
            seconds_per_question=10,
            published_at=timezone.now(),
            expires_at=timezone.now() + timedelta(days=2),
        )
        q_kedua = Question.objects.create(
            questionnaire=kuesioner_kedua,
            order=1,
            question_type=Question.QuestionType.SHORT_TEXT,
            text='Pertanyaan kuesioner kedua',
            is_required=True,
        )

        self.client.force_login(self.responden)
        url_pertama = f'/q/{self.kuesioner.link_code}/'
        url_kedua = f'/q/{kuesioner_kedua.link_code}/'

        # Mulai sesi aktif di kuesioner pertama
        self.client.get(url_pertama)
        sesi_pertama = SubmissionSession.objects.get(
            questionnaire=self.kuesioner,
            user=self.responden,
            status=SubmissionSession.SessionStatus.ACTIVE,
        )

        # Membuka kuesioner kedua harus menampilkan peringatan konflik sesi
        res_konflik = self.client.get(url_kedua)
        self.assertEqual(res_konflik.status_code, 200)
        self.assertEqual(res_konflik.context['status_akses'], 'konflik_sesi')
        self.assertEqual(res_konflik.context['kuesioner_aktif_lain'].id, self.kuesioner.id)
        self.assertEqual(
            SubmissionSession.objects.filter(user=self.responden, status=SubmissionSession.SessionStatus.ACTIVE).count(),
            1,
        )

        # Mencoba langsung POST jawaban ke kuesioner kedua tanpa konfirmasi harus ditolak (409)
        res_post_paksa = self.client.post(url_kedua, {f'pertanyaan_{q_kedua.id}': 'Jawaban paksa'})
        self.assertEqual(res_post_paksa.status_code, 409)
        self.assertEqual(Response.objects.filter(questionnaire=kuesioner_kedua).count(), 0)

        # Konfirmasi ganti sesi harus membatalkan sesi pertama dan mengaktifkan sesi kedua
        res_ganti = self.client.post(url_kedua, {'aksi_sesi': 'ganti_sesi'})
        self.assertRedirects(res_ganti, url_kedua)

        sesi_pertama.refresh_from_db()
        self.assertEqual(sesi_pertama.status, SubmissionSession.SessionStatus.CANCELLED)

        sesi_kedua = SubmissionSession.objects.get(
            questionnaire=kuesioner_kedua,
            user=self.responden,
            status=SubmissionSession.SessionStatus.ACTIVE,
        )

        # Tombol Batal harus membatalkan sesi aktif saat ini tanpa menyimpan respons
        res_batal = self.client.post(url_kedua, {'aksi_sesi': 'batal_sesi'})
        self.assertEqual(res_batal.status_code, 200)
        self.assertEqual(res_batal.context['status_akses'], 'dibatalkan')
        sesi_kedua.refresh_from_db()
        self.assertEqual(sesi_kedua.status, SubmissionSession.SessionStatus.CANCELLED)
        self.assertEqual(Response.objects.filter(questionnaire=kuesioner_kedua).count(), 0)

    def test_sesi_kedaluwarsa_otomatis_tidak_menghalangi_kuesioner_lain(self):
        kuesioner_kedua = Questionnaire.objects.create(
            owner=self.pemilik,
            link_code='uji_pengisian_03',
            title='Kuesioner Setelah Sesi Kedaluwarsa',
            language=Questionnaire.Language.INDONESIAN,
            status=Questionnaire.Status.PUBLISHED,
            seconds_per_question=10,
            published_at=timezone.now(),
            expires_at=timezone.now() + timedelta(days=2),
        )
        Question.objects.create(
            questionnaire=kuesioner_kedua,
            order=1,
            question_type=Question.QuestionType.SHORT_TEXT,
            text='Pertanyaan uji',
            is_required=True,
        )

        self.client.force_login(self.responden)
        self.client.get(f'/q/{self.kuesioner.link_code}/')

        # Buat sesi pertama melampaui waktu minimum (20 detik) + 10 menit tidak aktif
        sesi_lama = SubmissionSession.objects.get(questionnaire=self.kuesioner, user=self.responden)
        sesi_lama.last_activity_at = timezone.now() - timedelta(minutes=15)
        sesi_lama.save(update_fields=['last_activity_at'])

        res_baru = self.client.get(f'/q/{kuesioner_kedua.link_code}/')
        self.assertEqual(res_baru.status_code, 200)
        self.assertEqual(res_baru.context['status_akses'], 'bisa_isi')

        sesi_lama.refresh_from_db()
        self.assertEqual(sesi_lama.status, SubmissionSession.SessionStatus.EXPIRED)

    def test_semua_opsional_kosong_menghasilkan_nol_poin_dengan_alasan(self):
        kuesioner_opsional = Questionnaire.objects.create(
            owner=self.pemilik,
            link_code='uji_opsional_semua',
            title='Kuesioner Serba Opsional',
            language=Questionnaire.Language.INDONESIAN,
            status=Questionnaire.Status.PUBLISHED,
            seconds_per_question=10,
            published_at=timezone.now(),
            expires_at=timezone.now() + timedelta(days=2),
        )
        p_opt1 = Question.objects.create(
            questionnaire=kuesioner_opsional,
            order=1,
            question_type=Question.QuestionType.SHORT_TEXT,
            text='Komentar tambahan',
            is_required=False,
        )

        self.client.force_login(self.responden)
        url = f'/q/{kuesioner_opsional.link_code}/'
        url_selesai = f'/q/{kuesioner_opsional.link_code}/selesai/'
        self.client.get(url)

        sesi = SubmissionSession.objects.get(questionnaire=kuesioner_opsional, user=self.responden)
        sesi.started_at = timezone.now() - timedelta(seconds=20)
        sesi.save(update_fields=['started_at'])

        res_post = self.client.post(url, {f'pertanyaan_{p_opt1.id}': '   '})
        self.assertRedirects(res_post, url_selesai)

        respons = Response.objects.get(questionnaire=kuesioner_opsional, respondent=self.responden)
        self.assertFalse(respons.is_too_fast)
        self.assertFalse(respons.is_counted)
        self.assertEqual(respons.points_awarded, 0)
        self.assertEqual(PointLedger.objects.filter(user=self.responden).count(), 0)

        res_selesai = self.client.get(url_selesai)
        self.assertContains(res_selesai, 'Tidak ada pertanyaan yang benar-benar dijawab')

    def test_akun_diblokir_ditolak_mengisi_kuesioner(self):
        self.responden.is_blocked = True
        self.responden.save(update_fields=['is_blocked'])

        self.client.force_login(self.responden)
        res = self.client.get(f'/q/{self.kuesioner.link_code}/')
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.context['status_akses'], 'diblokir')
        self.assertEqual(SubmissionSession.objects.filter(user=self.responden).count(), 0)
