from django.contrib.auth import logout
from django.shortcuts import render


class MiddlewareBlokirPenggunaAktif:
    """Memblokir akses sesi aktif jika status akun pengguna berubah menjadi diblokir."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        pengguna = getattr(request, 'user', None)

        # Jika akun diblokir saat sesi masih aktif, akhiri sesi dan tolak permintaan
        if pengguna is not None and pengguna.is_authenticated and getattr(pengguna, 'is_blocked', False):
            logout(request)
            return render(request, 'accounts/akun_diblokir.html', status=403)

        return self.get_response(request)
