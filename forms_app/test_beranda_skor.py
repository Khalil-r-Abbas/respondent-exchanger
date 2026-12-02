from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import PointLedger
from core.points import compute_score, hitung_rincian_skor
from forms_app.models import Question, Questionnaire, Response

User = get_user_model()


class UjiBerandaSkorDanPeringkat(TestCase):
    """Pengujian beranda publik, peluruhan skor 3 hari, bonus seumur hidup, dan peringkat."""

    def setUp(self):
        self.waktu_sekarang = timezone.now()

        self.pembuat_pertama = User.objects.create_user(
            username='pembuat_satu',
            email='satu@kampus.ac.id',
            password='SandiKuat123!',
            email_verified=True,
            date_joined=self.waktu_sekarang - timedelta(days=10),
        )
        self.pembuat_kedua = User.objects.create_user(
            username='pembuat_dua',
            email='dua@kampus.ac.id',
            password='SandiKuat123!',
            email_verified=True,
            date_joined=self.waktu_sekarang - timedelta(days=5),
        )
        self.responden = User.objects.create_user(
            username='responden_uji',
            email='responden@kampus.ac.id',
            password='SandiKuat123!',
            email_verified=True,
        )

    def _buat_kuesioner(self, pemilik, judul, bahasa, hari_kedaluwarsa=3, status=Questionnaire.Status.PUBLISHED):
        kuesioner = Questionnaire.objects.create(
            owner=pemilik,
            title=judul,
            language=bahasa,
            status=status,
            published_at=self.waktu_sekarang - timedelta(hours=2),
            expires_at=self.waktu_sekarang + timedelta(days=hari_kedaluwarsa),
        )
        Question.objects.create(
            questionnaire=kuesioner,
            order=1,
            question_type=Question.QuestionType.SHORT_TEXT,
            text='Pertanyaan contoh',
            is_required=True,
        )
        return kuesioner

    def test_peluruhan_tiga_hari_dan_bonus_seumur_hidup(self):
        # 20 poin berumur 6 hari -> meluruh 2 periode (0.25 * 20 = 5.0), bonus seumur hidup = 20 // 10 = 2
        PointLedger.objects.create(
            user=self.pembuat_pertama,
            points=20,
            created_at=self.waktu_sekarang - timedelta(days=6),
        )
        # Poin dicabut tidak boleh dihitung ke peluruhan maupun bonus
        PointLedger.objects.create(
            user=self.pembuat_pertama,
            points=10,
            created_at=self.waktu_sekarang,
            is_revoked=True,
        )

        rincian = hitung_rincian_skor(self.pembuat_pertama, waktu_sekarang=self.waktu_sekarang)
        self.assertEqual(rincian['poin_terluruh'], 5.0)
        self.assertEqual(rincian['total_poin_seumur_hidup'], 20)
        self.assertEqual(rincian['bonus_seumur_hidup'], 2)
        self.assertEqual(rincian['skor_akhir'], 7)
        self.assertEqual(compute_score(self.pembuat_pertama, waktu_sekarang=self.waktu_sekarang), 7)

    def test_beranda_menyembunyikan_kedaluwarsa_dan_urutkan_peringkat_pembuat(self):
        # Pembuat kedua punya poin baru lebih besar (12 poin = skor 13 termasuk bonus +1)
        PointLedger.objects.create(
            user=self.pembuat_kedua,
            points=12,
            created_at=self.waktu_sekarang,
        )
        # Pembuat pertama punya poin lama berumur 3 hari (10 poin -> meluruh jadi 5 + bonus 1 = 6)
        PointLedger.objects.create(
            user=self.pembuat_pertama,
            points=10,
            created_at=self.waktu_sekarang - timedelta(days=3),
        )

        k_aktif_1 = self._buat_kuesioner(self.pembuat_pertama, 'Survei Pembuat Satu', Questionnaire.Language.INDONESIAN)
        k_aktif_2 = self._buat_kuesioner(self.pembuat_kedua, 'Survei Pembuat Dua', Questionnaire.Language.INDONESIAN)
        self._buat_kuesioner(self.pembuat_pertama, 'Survei Kedaluwarsa', Questionnaire.Language.INDONESIAN, hari_kedaluwarsa=-1)
        self._buat_kuesioner(self.pembuat_pertama, 'Survei Draf', Questionnaire.Language.INDONESIAN, status=Questionnaire.Status.DRAFT)

        respons = self.client.get(reverse('forms_app:beranda'))
        self.assertEqual(respons.status_code, 200)

        daftar_kuesioner = respons.context['daftar_kuesioner']
        judul_tampil = [item['kuesioner'].title for item in daftar_kuesioner]
        self.assertEqual(judul_tampil, ['Survei Pembuat Dua', 'Survei Pembuat Satu'])
        self.assertNotIn('Survei Kedaluwarsa', judul_tampil)
        self.assertNotIn('Survei Draf', judul_tampil)

        peringkat = respons.context['daftar_peringkat_pembuat']
        urutan_pembuat = [baris['pembuat'].username for baris in peringkat]
        self.assertEqual(urutan_pembuat, ['pembuat_dua', 'pembuat_satu'])
        self.assertEqual(k_aktif_2.title, judul_tampil[0])
        self.assertEqual(k_aktif_1.title, judul_tampil[1])

    def test_filter_bahasa_tidak_mengubah_peringkat_pembuat(self):
        PointLedger.objects.create(user=self.pembuat_kedua, points=15, created_at=self.waktu_sekarang)
        PointLedger.objects.create(user=self.pembuat_pertama, points=4, created_at=self.waktu_sekarang)

        self._buat_kuesioner(self.pembuat_pertama, 'English Study', Questionnaire.Language.ENGLISH)
        self._buat_kuesioner(self.pembuat_kedua, 'Survei Bahasa Indonesia', Questionnaire.Language.INDONESIAN)

        respons_semua = self.client.get(reverse('forms_app:beranda'))
        peringkat_awal = [b['pembuat'].username for b in respons_semua.context['daftar_peringkat_pembuat']]

        respons_en = self.client.get(reverse('forms_app:beranda'), {'bahasa': 'en'})
        self.assertEqual(respons_en.status_code, 200)
        judul_en = [item['kuesioner'].title for item in respons_en.context['daftar_kuesioner']]
        self.assertEqual(judul_en, ['English Study'])

        peringkat_setelah_filter = [b['pembuat'].username for b in respons_en.context['daftar_peringkat_pembuat']]
        self.assertEqual(peringkat_awal, ['pembuat_dua', 'pembuat_satu'])
        self.assertEqual(peringkat_setelah_filter, peringkat_awal)

    def test_urutan_jawaban_paling_sedikit(self):
        k_banyak = self._buat_kuesioner(self.pembuat_kedua, 'Banyak Jawaban', Questionnaire.Language.INDONESIAN)
        k_sedikit = self._buat_kuesioner(self.pembuat_pertama, 'Sedikit Jawaban', Questionnaire.Language.INDONESIAN)

        Response.objects.create(
            questionnaire=k_banyak,
            respondent=self.responden,
            started_at=self.waktu_sekarang - timedelta(minutes=2),
            duration_seconds=60,
        )

        respons = self.client.get(reverse('forms_app:beranda'), {'urutan': 'jawaban_sedikit'})
        self.assertEqual(respons.status_code, 200)
        judul_urut = [item['kuesioner'].title for item in respons.context['daftar_kuesioner']]
        self.assertEqual(judul_urut, [k_sedikit.title, k_banyak.title])
