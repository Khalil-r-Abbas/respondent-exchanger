from django.db import transaction

from core.models import AdminAuditLog
from forms_app.models import Questionnaire, Report, SubmissionSession

BATAS_PELAPOR_SEMBUNYIKAN = 3


def hitung_pelapor_berbeda(kuesioner):
    """Hitung jumlah akun pelapor unik yang melaporkan sebuah kuesioner."""
    return (
        Report.objects.filter(questionnaire=kuesioner)
        .values('reporter_id')
        .distinct()
        .count()
    )


def buat_laporan_kuesioner(kuesioner, pelapor, alasan, catatan=''):
    """Simpan laporan baru dan sembunyikan kuesioner otomatis jika mencapai batas pelapor."""
    with transaction.atomic():
        # Kunci baris kuesioner agar penghitungan batas laporan aman dari race condition
        kuesioner_terkunci = Questionnaire.objects.select_for_update().get(pk=kuesioner.pk)

        laporan_baru = Report.objects.create(
            questionnaire=kuesioner_terkunci,
            reporter=pelapor,
            reason=alasan,
            note=(catatan or '').strip(),
        )

        jumlah_pelapor = hitung_pelapor_berbeda(kuesioner_terkunci)
        disembunyikan_otomatis = False

        # Sembunyikan kuesioner secara otomatis jika mencapai minimal 3 pelapor berbeda
        if (
            jumlah_pelapor >= BATAS_PELAPOR_SEMBUNYIKAN
            and kuesioner_terkunci.status == Questionnaire.Status.PUBLISHED
        ):
            kuesioner_terkunci.status = Questionnaire.Status.HIDDEN
            kuesioner_terkunci.save(update_fields=['status'])
            disembunyikan_otomatis = True

            AdminAuditLog.objects.create(
                admin=None,
                action='sembunyikan_otomatis_kuesioner',
                target_object=f'Questionnaire#{kuesioner_terkunci.pk} ({kuesioner_terkunci.link_code})',
                details=(
                    f'Kuesioner "{kuesioner_terkunci.title}" disembunyikan otomatis '
                    f'setelah menerima laporan dari {jumlah_pelapor} pelapor berbeda.'
                ),
            )

    kuesioner.status = kuesioner_terkunci.status
    return laporan_baru, disembunyikan_otomatis, jumlah_pelapor


def pulihkan_kuesioner(kuesioner, admin_pelaksana, catatan_audit=''):
    """Pulihkan status kuesioner ke terbit dan catat tindakan ke log audit admin."""
    catatan_bersih = (catatan_audit or '').strip()
    if not catatan_bersih:
        catatan_bersih = f'Kuesioner "{kuesioner.title}" dipulihkan oleh admin.'

    with transaction.atomic():
        kuesioner.status = Questionnaire.Status.PUBLISHED
        kuesioner.save(update_fields=['status'])

        AdminAuditLog.objects.create(
            admin=admin_pelaksana,
            action='pulihkan_kuesioner',
            target_object=f'Questionnaire#{kuesioner.pk} ({kuesioner.link_code})',
            details=catatan_bersih,
        )


def hapus_kuesioner_oleh_admin(kuesioner, admin_pelaksana, catatan_audit=''):
    """Tandai kuesioner dihapus admin dan catat tindakan ke log audit admin."""
    catatan_bersih = (catatan_audit or '').strip()
    if not catatan_bersih:
        catatan_bersih = f'Kuesioner "{kuesioner.title}" dihapus oleh admin.'

    with transaction.atomic():
        kuesioner.status = Questionnaire.Status.REMOVED
        kuesioner.save(update_fields=['status'])

        AdminAuditLog.objects.create(
            admin=admin_pelaksana,
            action='hapus_kuesioner',
            target_object=f'Questionnaire#{kuesioner.pk} ({kuesioner.link_code})',
            details=catatan_bersih,
        )


def ubah_blokir_pengguna(target_pengguna, admin_pelaksana, status_blokir, catatan_audit=''):
    """Ubah status blokir pengguna, batalkan sesi pengisian aktif jika diblokir, dan catat log audit."""
    status_baru = bool(status_blokir)
    catatan_bersih = (catatan_audit or '').strip()

    if status_baru:
        nama_aksi = 'blokir_pengguna'
        detail_default = f'Akun "{target_pengguna.username}" diblokir oleh admin.'
    else:
        nama_aksi = 'buka_blokir_pengguna'
        detail_default = f'Blokir akun "{target_pengguna.username}" dibuka oleh admin.'

    with transaction.atomic():
        target_pengguna.is_blocked = status_baru
        target_pengguna.save(update_fields=['is_blocked'])

        # Hentikan sesi pengisian yang masih berjalan saat akun diblokir
        if status_baru:
            SubmissionSession.objects.filter(
                user=target_pengguna,
                status=SubmissionSession.SessionStatus.ACTIVE,
            ).update(status=SubmissionSession.SessionStatus.CANCELLED)

        AdminAuditLog.objects.create(
            admin=admin_pelaksana,
            action=nama_aksi,
            target_object=f'User#{target_pengguna.pk} ({target_pengguna.username})',
            details=catatan_bersih or detail_default,
        )
