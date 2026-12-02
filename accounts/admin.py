from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from forms_app.moderation import ubah_blokir_pengguna

from .models import User


@admin.action(description='Blokir akun pengguna terpilih (catat log audit)')
def blokir_pengguna_terpilih(modeladmin, request, queryset):
    jumlah_diblokir = 0
    for target_pengguna in queryset:
        if target_pengguna.pk == request.user.pk or target_pengguna.is_superuser:
            continue
        if not target_pengguna.is_blocked:
            ubah_blokir_pengguna(
                target_pengguna,
                request.user,
                True,
                'Diblokir melalui aksi massal Django Admin.',
            )
            jumlah_diblokir += 1
    modeladmin.message_user(request, f'{jumlah_diblokir} akun pengguna berhasil diblokir.')


@admin.action(description='Buka blokir akun pengguna terpilih (catat log audit)')
def buka_blokir_pengguna_terpilih(modeladmin, request, queryset):
    jumlah_dibuka = 0
    for target_pengguna in queryset:
        if target_pengguna.is_blocked:
            ubah_blokir_pengguna(
                target_pengguna,
                request.user,
                False,
                'Blokir dibuka melalui aksi massal Django Admin.',
            )
            jumlah_dibuka += 1
    modeladmin.message_user(request, f'{jumlah_dibuka} akun pengguna dibuka blokirnya.')


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = (
        'username',
        'email',
        'email_verified',
        'is_blocked',
        'is_staff',
        'registration_ip',
        'date_joined',
    )
    list_filter = ('email_verified', 'is_blocked', 'is_staff', 'is_superuser')
    search_fields = ('username', 'email', 'registration_ip', 'last_ip')
    actions = [blokir_pengguna_terpilih, buka_blokir_pengguna_terpilih]
    fieldsets = BaseUserAdmin.fieldsets + (
        (
            'Status Verifikasi & Moderasi',
            {'fields': ('email_verified', 'is_blocked', 'registration_ip', 'last_ip')},
        ),
    )
