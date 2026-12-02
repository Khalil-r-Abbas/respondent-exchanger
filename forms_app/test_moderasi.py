from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import AdminAuditLog
from forms_app.models import Question, Questionnaire, Report, Response, SubmissionSession

User = get_user_model()


class UjiPelaporanModerasiDanPemblokiran(TestCase):
    """Pengujian fitur Orang 5: pelaporan, batas 3 pelapor, pemulihan audit, dan blokir sesi aktif."""

    def setUp(self):
        self.pembuat = User.objects.create_user(
            username='pembuat_kuesioner',
            email='pembuat@kampus.ac.id',
            password='SandiKuat123!',
            email_verified=True,
        )
        self.pelapor_1 = User.objects.create_user(
            username='pelapor_satu',
            email='pelapor1@kampus.ac.id',
            password='SandiKuat123!',
            email_verified=True,
        )
        self.pelapor_2 = User.objects.create_user(
            username='pelapor_dua',
            email='pelapor2@kampus.ac.id',
            password='SandiKuat123!',
            email_verified=True,
        )
        self.pelapor_3 = User.objects.create_user(
            username='pelapor_tiga',
            email='pelapor3@kampus.ac.id',
            password='SandiKuat123!',
            email_verified=True,
        )
        self.belum_verifikasi = User.objects.create_user(
            username='belum_verif',
            email='belum@kampus.ac.id',
            password='SandiKuat123!',
            email_verified=False,
        )
        self.admin = User.objects.create_user(
            username='admin_moderasi',
            email='admin_mod@kampus.ac.id',
            password='SandiAdmin123!',
            email_verified=True,
            is_staff=True,
        )

        sekarang = timezone.now()
        self.kuesioner = Questionnaire.objects.create(
            owner=self.pembuat,
            title='Survei Kebiasaan Belajar',
            description='Survei untuk pengujian moderasi.',
            language=Questionnaire.Language.INDONESIAN,
            status=Questionnaire.Status.PUBLISHED,
            allow_anonymous=True,
            seconds_per_question=10,
            published_at=sekarang,
            expires_at=sekarang + timedelta(days=5),
        )
        self.pertanyaan = Question.objects.create(
            questionnaire=self.kuesioner,
            order=1,
            question_type=Question.QuestionType.SHORT_TEXT,
            text='Berapa jam Anda belajar per hari?',
            is_required=True,
        )

    def _kuesioner_terbuka_beranda(self):
        """Query standar beranda Orang 3 untuk kuesioner aktif."""
        return Questionnaire.objects.filter(
            status=Questionnaire.Status.PUBLISHED,
            expires_at__gt=timezone.now(),
        )

    def test_hak_akses_halaman_laporkan(self):
        url_lapor = reverse('forms_app:laporkan_kuesioner', args=[self.kuesioner.link_code])

        # Pengunjung belum login diarahkan ke login
        respons_pengunjung = self.client.get(url_lapor)
        self.assertRedirects(respons_pengunjung, reverse('accounts:login'))

        # Pengguna belum verifikasi email diarahkan ke dasbor
        self.client.force_login(self.belum_verifikasi)
        respons_belum_verif = self.client.get(url_lapor)
        self.assertRedirects(respons_belum_verif, reverse('accounts:dasbor'))

        # Pemilik kuesioner tidak dapat mengirim laporan terhadap kuesionernya sendiri
        self.client.force_login(self.pembuat)
        self.client.post(
            url_lapor,
            {'reason': Report.Reason.SPAM, 'note': 'Tes milik sendiri'},
        )
        self.assertEqual(Report.objects.filter(questionnaire=self.kuesioner).count(), 0)

    def test_tombol_laporkan_tampil_di_halaman_isi_dan_preview_publik(self):
        url_lapor = reverse('forms_app:laporkan_kuesioner', args=[self.kuesioner.link_code])

        self.client.force_login(self.pelapor_1)
        respons_isi = self.client.get(reverse('forms_app:isi_kuesioner', args=[self.kuesioner.link_code]))
        self.assertEqual(respons_isi.status_code, 200)
        self.assertContains(respons_isi, url_lapor)
        self.assertContains(respons_isi, 'Laporkan')

        respons_publik = self.client.get(reverse('forms_app:public_questionnaire', args=[self.kuesioner.link_code]))
        self.assertEqual(respons_publik.status_code, 200)
        self.assertContains(respons_publik, url_lapor)

    def test_satu_laporan_per_akun_dua_tampil_tiga_hilang_lalu_pulih_dengan_audit(self):
        url_lapor = reverse('forms_app:laporkan_kuesioner', args=[self.kuesioner.link_code])

        # Pelapor 1 mengirim laporan pertama dan mencoba mengirim ulang (harus tetap terhitung 1)
        self.client.force_login(self.pelapor_1)
        self.client.post(url_lapor, {'reason': Report.Reason.SPAM, 'note': 'Laporan ke-1'})
        self.client.post(url_lapor, {'reason': Report.Reason.ABUSIVE_CONTENT, 'note': 'Duplikat'})
        self.assertEqual(Report.objects.filter(questionnaire=self.kuesioner).count(), 1)

        # Pelapor 2 mengirim laporan kedua -> total 2 pelapor berbeda, kuesioner tetap tampil
        self.client.force_login(self.pelapor_2)
        self.client.post(url_lapor, {'reason': Report.Reason.SENSITIVE_DATA, 'note': 'Laporan ke-2'})
        self.kuesioner.refresh_from_db()
        self.assertEqual(self.kuesioner.status, Questionnaire.Status.PUBLISHED)
        self.assertIn(self.kuesioner, self._kuesioner_terbuka_beranda())

        respons_isi_dua = self.client.get(reverse('forms_app:isi_kuesioner', args=[self.kuesioner.link_code]))
        self.assertEqual(respons_isi_dua.context['status_akses'], 'bisa_isi')
        respons_publik_dua = self.client.get(
            reverse('forms_app:public_questionnaire', args=[self.kuesioner.link_code])
        )
        self.assertContains(respons_publik_dua, self.kuesioner.title)

        # Pelapor 3 mengirim laporan ketiga -> kuesioner otomatis disembunyikan dan hilang dari beranda Orang 3
        self.client.force_login(self.pelapor_3)
        self.client.post(url_lapor, {'reason': Report.Reason.ILLEGAL_CONTENT, 'note': 'Laporan ke-3'})
        self.kuesioner.refresh_from_db()
        self.assertEqual(self.kuesioner.status, Questionnaire.Status.HIDDEN)
        self.assertNotIn(self.kuesioner, self._kuesioner_terbuka_beranda())

        respons_isi_tiga = self.client.get(reverse('forms_app:isi_kuesioner', args=[self.kuesioner.link_code]))
        self.assertEqual(respons_isi_tiga.context['status_akses'], 'tutup')
        respons_publik_tiga = self.client.get(
            reverse('forms_app:public_questionnaire', args=[self.kuesioner.link_code])
        )
        self.assertContains(respons_publik_tiga, 'Kuesioner ditutup')

        log_otomatis = AdminAuditLog.objects.filter(action='sembunyikan_otomatis_kuesioner').first()
        self.assertIsNotNone(log_otomatis)

        # Pengguna biasa tidak boleh mengakses aksi pemulihan admin
        self.client.force_login(self.pelapor_1)
        respons_non_admin = self.client.post(
            reverse('accounts:admin_pulihkan_kuesioner', args=[self.kuesioner.pk]),
            {'catatan_audit': 'Coba pulihkan'},
        )
        self.assertEqual(respons_non_admin.status_code, 403)

        # Admin melihat antrean di panel admin lalu memulihkan kuesioner beserta catatan audit
        self.client.force_login(self.admin)
        respons_panel = self.client.get(reverse('accounts:panel_admin'))
        self.assertEqual(respons_panel.status_code, 200)
        self.assertContains(respons_panel, self.kuesioner.title)

        catatan_pemulihan = 'Sudah ditinjau ulang, tidak melanggar aturan.'
        respons_pulih = self.client.post(
            reverse('accounts:admin_pulihkan_kuesioner', args=[self.kuesioner.pk]),
            {'catatan_audit': catatan_pemulihan},
        )
        self.assertRedirects(respons_pulih, reverse('accounts:panel_admin'))

        self.kuesioner.refresh_from_db()
        self.assertEqual(self.kuesioner.status, Questionnaire.Status.PUBLISHED)
        self.assertIn(self.kuesioner, self._kuesioner_terbuka_beranda())

        respons_isi_pulih = self.client.get(reverse('forms_app:isi_kuesioner', args=[self.kuesioner.link_code]))
        self.assertEqual(respons_isi_pulih.context['status_akses'], 'bisa_isi')

        log_pemulihan = AdminAuditLog.objects.filter(action='pulihkan_kuesioner').first()
        self.assertIsNotNone(log_pemulihan)
        self.assertEqual(log_pemulihan.admin_id, self.admin.id)
        self.assertIn(catatan_pemulihan, log_pemulihan.details)

        respons_panel_akhir = self.client.get(reverse('accounts:panel_admin'))
        self.assertContains(respons_panel_akhir, catatan_pemulihan)

    def test_akun_diblokir_saat_sesi_aktif_tidak_dapat_menerbitkan_atau_mengisi(self):
        # Siapkan draf milik pembuat untuk diuji penerbitannya setelah diblokir
        draf_milik_pembuat = Questionnaire.objects.create(
            owner=self.pembuat,
            title='Draf Sebelum Diblokir',
            status=Questionnaire.Status.DRAFT,
            seconds_per_question=10,
        )
        Question.objects.create(
            questionnaire=draf_milik_pembuat,
            order=1,
            question_type=Question.QuestionType.SHORT_TEXT,
            text='Pertanyaan uji draf',
            is_required=True,
        )

        # Skenario 1: pengguna sudah login dengan sesi aktif sebelum diblokir
        klien_pembuat = self.client_class()
        klien_pembuat.force_login(self.pembuat)

        klien_responden = self.client_class()
        klien_responden.force_login(self.pelapor_1)

        # Responden sempat membuka kuesioner dan memiliki SubmissionSession ACTIVE
        respons_buka = klien_responden.get(reverse('forms_app:isi_kuesioner', args=[self.kuesioner.link_code]))
        self.assertEqual(respons_buka.status_code, 200)
        self.assertTrue(
            SubmissionSession.objects.filter(
                questionnaire=self.kuesioner,
                user=self.pelapor_1,
                status=SubmissionSession.SessionStatus.ACTIVE,
            ).exists()
        )

        # Admin memblokir kedua akun lewat panel admin
        klien_admin = self.client_class()
        klien_admin.force_login(self.admin)
        klien_admin.post(
            reverse('accounts:admin_ubah_blokir_pengguna', args=[self.pembuat.pk]),
            {'tindakan': 'blokir', 'catatan_audit': 'Spam berulang'},
        )
        klien_admin.post(
            reverse('accounts:admin_ubah_blokir_pengguna', args=[self.pelapor_1.pk]),
            {'tindakan': 'blokir', 'catatan_audit': 'Penyalahgunaan pengisian'},
        )

        self.pembuat.refresh_from_db()
        self.pelapor_1.refresh_from_db()
        self.assertTrue(self.pembuat.is_blocked)
        self.assertTrue(self.pelapor_1.is_blocked)

        # Sesi pengisian aktif milik pelapor_1 ikut dibatalkan
        self.assertFalse(
            SubmissionSession.objects.filter(
                questionnaire=self.kuesioner,
                user=self.pelapor_1,
                status=SubmissionSession.SessionStatus.ACTIVE,
            ).exists()
        )

        # Pembuat yang diblokir dengan sesi masih aktif tidak dapat menerbitkan kuesioner
        respons_terbit = klien_pembuat.post(
            reverse('forms_app:questionnaire_publish', args=[draf_milik_pembuat.pk]),
            {'duration_days': 7, 'content_ack': True, 'lock_ack': True},
        )
        self.assertEqual(respons_terbit.status_code, 403)
        draf_milik_pembuat.refresh_from_db()
        self.assertEqual(draf_milik_pembuat.status, Questionnaire.Status.DRAFT)
        self.assertIsNone(klien_pembuat.session.get('_auth_user_id'))

        # Responden yang diblokir dengan sesi masih aktif tidak dapat membuka maupun mengirim isi kuesioner
        url_isi = reverse('forms_app:isi_kuesioner', args=[self.kuesioner.link_code])
        respons_kirim_diblokir = klien_responden.post(
            url_isi,
            {f'pertanyaan_{self.pertanyaan.id}': '2 jam'},
        )
        self.assertEqual(respons_kirim_diblokir.status_code, 403)
        self.assertFalse(Response.objects.filter(questionnaire=self.kuesioner, respondent=self.pelapor_1).exists())
        self.assertIsNone(klien_responden.session.get('_auth_user_id'))

        # Uji juga kuesioner non-anonim dengan sesi aktif pengguna terblokir baru
        kuesioner_wajib_akun = Questionnaire.objects.create(
            owner=self.admin,
            title='Kuesioner Khusus Akun',
            status=Questionnaire.Status.PUBLISHED,
            allow_anonymous=False,
            seconds_per_question=10,
            published_at=timezone.now(),
            expires_at=timezone.now() + timedelta(days=3),
        )
        pertanyaan_akun = Question.objects.create(
            questionnaire=kuesioner_wajib_akun,
            order=1,
            question_type=Question.QuestionType.SHORT_TEXT,
            text='Bagaimana pendapat Anda?',
            is_required=True,
        )
        klien_pelapor_2 = self.client_class()
        klien_pelapor_2.force_login(self.pelapor_2)
        klien_admin.post(
            reverse('accounts:admin_ubah_blokir_pengguna', args=[self.pelapor_2.pk]),
            {'tindakan': 'blokir'},
        )
        respons_non_anon = klien_pelapor_2.post(
            reverse('forms_app:isi_kuesioner', args=[kuesioner_wajib_akun.link_code]),
            {f'pertanyaan_{pertanyaan_akun.id}': 'Baik'},
        )
        self.assertEqual(respons_non_anon.status_code, 403)
        self.assertFalse(Response.objects.filter(questionnaire=kuesioner_wajib_akun).exists())
        self.assertTrue(AdminAuditLog.objects.filter(action='blokir_pengguna').exists())
