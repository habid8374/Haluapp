from django import forms


class SuperAdminLoginForm(forms.Form):
    username = forms.CharField(
        label="Usuario",
        widget=forms.TextInput(attrs={
            "class": "form-control form-control-lg",
            "placeholder": "Usuario administrador",
            "autofocus": True,
            "autocomplete": "username",
        }),
    )
    password = forms.CharField(
        label="Contraseña",
        widget=forms.PasswordInput(attrs={
            "class": "form-control form-control-lg",
            "placeholder": "Contraseña",
            "autocomplete": "current-password",
        }),
        strip=False,
    )
    clave_maestra = forms.CharField(
        label="Clave maestra",
        widget=forms.PasswordInput(attrs={
            "class": "form-control form-control-lg",
            "placeholder": "Clave maestra del panel",
            "autocomplete": "off",
        }),
        strip=False,
    )
