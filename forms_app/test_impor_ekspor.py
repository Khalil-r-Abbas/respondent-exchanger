import json
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User
from .forms import BATAS_BERKAS_IMPOR
from .models import Question, Questionnaire, Response


@override_settings(DEV_AUTO_LOGIN=False)
class TesImporEksporKuesioner(TestCase):
    def setUp(self):
        self.pemilik = User.objects.create_user(username='pemilik_cadangan', email='pemilik@example.com')
        self.penerima = User.objects.create_user(username='penerima_template', email='penerima@example.com')
        self.kuesioner = Questionnaire.objects.create(
            owner=self.pemilik, title='Survei "belajar" & kebiasaan',
            description='Cadangan dengan teks Indonesia — 日本語',
            status=Questionnaire.Status.PUBLISHED, language='en',
            allow_anonymous=False, show_respondent_username=True,
            seconds_per_question=15,
        )
        for urutan, tipe in enumerate(Question.QuestionType.values, start=1):
            opsi = []
            if tipe in ('single_choice', 'multiple_choice', 'dropdown'):
                opsi = ['Opsi "A"', 'Opsi <B> & C']
            Question.objects.create(
                questionnaire=self.kuesioner, order=urutan, question_type=tipe,
                text=f'Pertanyaan {urutan} </script>', options=opsi,
                is_required=urutan % 2 == 0, rating_max=7 if tipe == 'rating' else 5,
            )
        self.url_ekspor = reverse('forms_app:ekspor_kuesioner', args=[self.kuesioner.pk])
        self.url_impor = reverse('forms_app:impor_kuesioner')
        self.client.force_login(self.pemilik)
        self.cadangan = self.client.get(self.url_ekspor).json()
        self.client.force_login(self.penerima)

    def unggah(self, isi=None, nama='cadangan.json'):
        if isi is None:
            isi = json.dumps(self.cadangan, ensure_ascii=False).encode('utf-8')
        berkas = SimpleUploadedFile(nama, isi, content_type='application/json')
        return self.client.post(self.url_impor, {'berkas': berkas})

    def test_ekspor_hanya_isi_kuesioner_dan_milik_sendiri(self):
        self.assertEqual(self.client.get(self.url_ekspor).status_code, 404)
        self.client.force_login(self.pemilik)
        hasil = self.client.get(self.url_ekspor)
        self.assertIn('attachment;', hasil['Content-Disposition'])
        self.assertTrue(hasil['Content-Disposition'].endswith('.json"'))
        self.assertEqual(set(hasil.json()), {'format', 'version', 'questionnaire'})
        self.assertEqual(set(hasil.json()['questionnaire']), {
            'title', 'description', 'language', 'seconds_per_question',
            'allow_anonymous', 'show_respondent_username', 'questions',
        })

    def test_impor_antar_akun_mempertahankan_semua_tipe_dan_membuat_draf_baru(self):
        hasil = self.unggah()
        self.assertEqual(hasil.status_code, 200)
        self.assertContains(hasil, 'Impor sebagai draf')
        self.assertContains(hasil, '&lt;/script&gt;')
        self.assertFalse(Questionnaire.objects.filter(owner=self.penerima).exists())
        hasil = self.client.post(self.url_impor, {'data_konfirmasi': hasil.context['token']})
        salinan = Questionnaire.objects.get(owner=self.penerima)
        self.assertRedirects(hasil, reverse('forms_app:questionnaire_edit', args=[salinan.pk]))
        self.assertEqual(salinan.status, Questionnaire.Status.DRAFT)
        self.assertNotEqual(salinan.link_code, self.kuesioner.link_code)
        self.assertIsNone(salinan.published_at)
        self.assertIsNone(salinan.expires_at)
        self.assertFalse(Response.objects.exists())
        ekspor_ulang = self.client.get(reverse('forms_app:ekspor_kuesioner', args=[salinan.pk]))
        self.assertEqual(ekspor_ulang.json(), self.cadangan)

    def test_file_rusak_dan_struktur_tidak_valid_tidak_membuat_draf(self):
        for isi in (b'{', b'\xff', b'[]', b'{}', b'{"format":"lain"}'):
            with self.subTest(isi=isi):
                hasil = self.unggah(isi)
                self.assertTrue(hasil.context['formulir'].errors)
        for nama, nilai in (
            ('title', ''), ('seconds_per_question', 3), ('allow_anonymous', 'false'),
            ('questions', [{'question_type': []}]),
        ):
            with self.subTest(nama=nama):
                data = json.loads(json.dumps(self.cadangan))
                data['questionnaire'][nama] = nilai
                hasil = self.unggah(json.dumps(data).encode())
                self.assertTrue(hasil.context['formulir'].errors)
        self.assertFalse(Questionnaire.objects.filter(owner=self.penerima).exists())

    def test_batas_pertanyaan_opsi_dan_versi_diperiksa(self):
        data = json.loads(json.dumps(self.cadangan))
        data['version'] = 2
        self.assertContains(self.unggah(json.dumps(data).encode()), 'Versi file cadangan belum didukung')
        data = json.loads(json.dumps(self.cadangan))
        data['questionnaire']['questions'] *= 4
        self.assertContains(self.unggah(json.dumps(data).encode()), 'Maksimal 20 pertanyaan')
        data = json.loads(json.dumps(self.cadangan))
        data['questionnaire']['questions'][2]['options'] = [str(angka) for angka in range(11)]
        self.assertContains(self.unggah(json.dumps(data).encode()), 'Maksimal 10 opsi')

    def test_batas_ukuran_ekstensi_dan_file_kosong(self):
        self.assertContains(self.unggah(b' ' * (BATAS_BERKAS_IMPOR + 1)), 'Ukuran file maksimal 1 MB')
        self.assertContains(self.unggah(nama='cadangan.txt'), 'ekstensi .json')
        self.assertContains(self.client.post(self.url_impor), 'Pilih file JSON')

    def test_token_tidak_bisa_diubah_atau_digunakan_akun_lain(self):
        token = self.unggah().context['token']
        self.assertContains(self.client.post(self.url_impor, {'data_konfirmasi': token + 'x'}), 'Pratinjau tidak valid')
        self.client.force_login(self.pemilik)
        self.assertContains(self.client.post(self.url_impor, {'data_konfirmasi': token}), 'Pratinjau tidak valid')
        self.assertEqual(Questionnaire.objects.count(), 1)

    def test_batas_draf_diperiksa_ulang_saat_konfirmasi(self):
        token = self.unggah().context['token']
        for urutan in range(6):
            Questionnaire.objects.create(owner=self.penerima, title=f'Draf {urutan}')
        self.assertContains(self.client.post(self.url_impor, {'data_konfirmasi': token}), 'Batas draf tercapai')
        self.assertContains(self.unggah(), 'Batas draf tercapai')
        self.assertEqual(Questionnaire.objects.filter(owner=self.penerima).count(), 6)

    def test_gagal_simpan_pertanyaan_membatalkan_seluruh_draf(self):
        token = self.unggah().context['token']
        with patch('forms_app.views._save_questions', side_effect=RuntimeError('gagal simpan')):
            with self.assertRaises(RuntimeError):
                self.client.post(self.url_impor, {'data_konfirmasi': token})
        self.assertFalse(Questionnaire.objects.filter(owner=self.penerima).exists())

    def test_akses_memerlukan_login(self):
        self.client.logout()
        for url in (self.url_ekspor, self.url_impor):
            hasil = self.client.get(url)
            self.assertEqual(hasil.status_code, 302)
            self.assertIn('/akun/login/', hasil['Location'])

    def test_cadangan_draf_kosong_bisa_diimpor(self):
        self.cadangan['questionnaire']['questions'] = []
        token = self.unggah().context['token']
        self.client.post(self.url_impor, {'data_konfirmasi': token})
        salinan = Questionnaire.objects.get(owner=self.penerima)
        self.assertEqual(salinan.questions.count(), 0)
