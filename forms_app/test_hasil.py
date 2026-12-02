import csv
import io
from datetime import timedelta

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from .models import Answer, Question, Questionnaire, Response


class UjiHasilDanEksporCSV(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.pemilik = User.objects.create_user(username='pemilik_hasil', email='pemilik@example.com')
        cls.pengguna_lain = User.objects.create_user(username='akun_lain', email='lain@example.com')
        cls.admin = User.objects.create_user(username='admin_hasil', email='admin@example.com', is_staff=True)
        cls.kuesioner = Questionnaire.objects.create(
            owner=cls.pemilik, title='Survei hasil belajar', status='published',
            expires_at=timezone.now() + timedelta(days=1), show_respondent_username=True,
        )
        cls.daftar_pertanyaan = []
        for nomor, tipe in enumerate(Question.QuestionType.values, start=1):
            cls.daftar_pertanyaan.append(Question.objects.create(
                questionnaire=cls.kuesioner, order=nomor, question_type=tipe,
                text=f'Pertanyaan {tipe}', options=['A', 'B'], is_required=False,
            ))
        cls.teks_unicode = 'Belajar, "bersama"\nKelas café 日本'
        cls.daftar_respons = []
        for nomor in range(4):
            pengguna = None
            if nomor < 3:
                pengguna = User.objects.create_user(
                    username=f'responden_rahasia_{nomor}', email=f'jawaban{nomor}@example.com',
                )
            respons = Response.objects.create(
                questionnaire=cls.kuesioner, respondent=pengguna,
                anonymous_key='kunci-rahasia-anonim' if pengguna is None else '',
                started_at=timezone.now() - timedelta(seconds=90),
                duration_seconds=5 if nomor == 3 else 90,
                is_too_fast=nomor == 3, points_awarded=0 if nomor == 3 else 5,
            )
            cls.daftar_respons.append(respons)
            nilai = {
                'short_text': f'Teks {nomor}',
                'long_text': cls.teks_unicode if nomor == 0 else '',
                'single_choice': 'A' if nomor < 3 else 'B',
                'multiple_choice': [['A', 'B'], ['A'], [], None][nomor],
                'dropdown': ['A', 'B', 'A', None][nomor],
                'rating': [5, 3, None, 1][nomor],
            }
            for pertanyaan in cls.daftar_pertanyaan:
                Answer.objects.create(response=respons, question=pertanyaan, value=nilai[pertanyaan.question_type])

    def setUp(self):
        self.client.force_login(self.pemilik)
        self.url_hasil = reverse('forms_app:hasil_kuesioner', args=[self.kuesioner.pk])
        self.url_csv = reverse('forms_app:ekspor_hasil_csv', args=[self.kuesioner.pk])

    def baca_csv(self):
        respons = self.client.get(self.url_csv)
        self.assertEqual(respons.status_code, 200)
        self.assertTrue(respons.content.startswith(b'\xef\xbb\xbf'))
        self.assertEqual(respons['Content-Type'], 'text/csv; charset=utf-8')
        self.assertIn('attachment;', respons['Content-Disposition'])
        self.assertIn('no-store', respons['Cache-Control'])
        return list(csv.reader(io.StringIO(respons.content.decode('utf-8-sig'), newline='')))

    def test_tiga_dari_empat_responden_memilih_a_menghasilkan_75_persen(self):
        respons = self.client.get(self.url_hasil)
        self.assertEqual(respons.status_code, 200)
        self.assertEqual(respons.context['jumlah_respons'], 4)
        self.assertEqual(respons.context['jumlah_terlalu_cepat'], 1)
        ringkasan = respons.context['daftar_ringkasan'][2]
        self.assertEqual(ringkasan['distribusi'][0], {'opsi': 'A', 'jumlah': 3, 'persentase': 75})
        self.assertContains(respons, '75%')
        self.assertContains(respons, 'Dikirim terlalu cepat')
        self.assertIn('no-store', respons['Cache-Control'])

    def test_ringkasan_semua_tipe_dan_jawaban_opsional(self):
        ringkasan = self.client.get(self.url_hasil).context['daftar_ringkasan']
        self.assertEqual(ringkasan[0]['jumlah_terjawab'], 4)
        self.assertEqual(ringkasan[1]['jawaban_teks'], [self.teks_unicode])
        self.assertEqual(ringkasan[1]['jumlah_kosong'], 3)
        self.assertEqual(ringkasan[3]['jumlah_terjawab'], 2)
        self.assertEqual([item['persentase'] for item in ringkasan[3]['distribusi']], [100, 50])
        self.assertAlmostEqual(ringkasan[4]['distribusi'][0]['persentase'], 200 / 3)
        self.assertEqual(ringkasan[5]['rata_rata'], 3)
        self.assertEqual(ringkasan[5]['jumlah_kosong'], 1)

    def test_csv_cocok_dengan_seluruh_baris_tabel_dan_unicode(self):
        baris_tabel = self.client.get(self.url_hasil).context['daftar_baris']
        isi_csv = self.baca_csv()
        self.assertEqual(len(isi_csv), 5)
        self.assertEqual(len(isi_csv[0]), 12)
        for baris, ekspor in zip(baris_tabel, isi_csv[1:]):
            diharapkan = [
                str(baris['nomor']), baris['responden'], baris['waktu_kirim'],
                str(baris['durasi_detik']), baris['label_waktu'], str(baris['poin']),
                *baris['jawaban'],
            ]
            self.assertEqual(ekspor, diharapkan)
        self.assertEqual(isi_csv[1][1], 'Anonim')
        self.assertEqual(isi_csv[1][4:6], ['Dikirim terlalu cepat', '0'])
        self.assertEqual(isi_csv[4][7], self.teks_unicode)
        self.assertEqual(isi_csv[4][9], 'A; B')

    def test_privasi_username_berlaku_di_html_dan_csv(self):
        self.kuesioner.show_respondent_username = False
        self.kuesioner.save(update_fields=['show_respondent_username'])
        for url in (self.url_hasil, self.url_csv):
            respons = self.client.get(url)
            self.assertContains(respons, 'Disembunyikan')
            for nomor in range(3):
                self.assertNotContains(respons, f'responden_rahasia_{nomor}')
            self.assertNotContains(respons, 'kunci-rahasia-anonim')
            self.assertNotContains(respons, 'jawaban0@example.com')

    def test_username_tampil_hanya_saat_diizinkan(self):
        for url in (self.url_hasil, self.url_csv):
            respons = self.client.get(url)
            self.assertContains(respons, 'responden_rahasia_0')
            self.assertContains(respons, 'Anonim')

    def test_akun_lain_termasuk_admin_tidak_bisa_membaca_hasil(self):
        for pengguna in (self.pengguna_lain, self.admin):
            self.client.force_login(pengguna)
            for url in (self.url_hasil, self.url_csv):
                self.assertEqual(self.client.get(url).status_code, 404)

    @override_settings(DEV_AUTO_LOGIN=True)
    def test_pengunjung_tetap_wajib_login(self):
        self.client.logout()
        for url in (self.url_hasil, self.url_csv):
            self.assertRedirects(self.client.get(url), reverse('accounts:login'), fetch_redirect_response=False)

    def test_pemilik_diblokir_tidak_bisa_membaca_hasil(self):
        self.pemilik.is_blocked = True
        self.pemilik.save(update_fields=['is_blocked'])
        for url in (self.url_hasil, self.url_csv):
            self.client.force_login(self.pemilik)
            self.assertEqual(self.client.get(url).status_code, 403)

    def test_hasil_tetap_tersedia_setelah_kedaluwarsa(self):
        self.kuesioner.expires_at = timezone.now() - timedelta(days=1)
        self.kuesioner.save(update_fields=['expires_at'])
        self.assertContains(self.client.get(self.url_hasil), '75%')
        self.assertEqual(len(self.baca_csv()), 5)

    def test_hasil_kosong_dan_csv_tetap_memiliki_header(self):
        self.kuesioner.responses.all().delete()
        respons = self.client.get(self.url_hasil)
        self.assertContains(respons, 'Belum ada respons.')
        self.assertEqual(len(self.baca_csv()), 1)
        for ringkasan in respons.context['daftar_ringkasan']:
            self.assertEqual(ringkasan['jumlah_terjawab'], 0)
            self.assertIsNone(ringkasan['rata_rata'])

    def test_akun_dihapus_ditampilkan_anonim(self):
        self.daftar_respons[0].respondent.delete()
        baris = self.client.get(self.url_hasil).context['daftar_baris']
        self.assertEqual(baris[-1]['responden'], 'Anonim')
        self.assertEqual(self.baca_csv()[-1][1], 'Anonim')

    def test_csv_menetralkan_rumus_dan_html_mengescape_jawaban(self):
        jawaban = Answer.objects.get(response=self.daftar_respons[0], question=self.daftar_pertanyaan[0])
        for teks in ('=1+1', '+SUM(1,2)', '-1+2', '@SUM(1,2)', '  =1+1', '\t=1+1', '\r=1+1', '\n=1+1'):
            jawaban.value = teks
            jawaban.save(update_fields=['value'])
            self.assertEqual(self.baca_csv()[-1][6], "'" + teks)
        jawaban.value = '<script>alert(1)</script>'
        jawaban.save(update_fields=['value'])
        respons = self.client.get(self.url_hasil)
        self.assertNotContains(respons, jawaban.value)
        self.assertContains(respons, '&lt;script&gt;alert(1)&lt;/script&gt;')

    def test_tautan_hasil_tersedia_di_daftar_dan_preview_pemilik(self):
        for nama_rute, argumen in (('questionnaire_list', []), ('questionnaire_preview', [self.kuesioner.pk])):
            respons = self.client.get(reverse(f'forms_app:{nama_rute}', args=argumen))
            self.assertContains(respons, self.url_hasil)
        for url in (self.url_hasil, self.url_csv):
            self.assertEqual(self.client.post(url).status_code, 405)
