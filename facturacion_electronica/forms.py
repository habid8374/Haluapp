from django import forms

from .models import ConfiguracionFactus


class ConfiguracionFactusForm(forms.ModelForm):
    """Formulario de credenciales Factus para el admin de la institución.

    El campo ``activo`` NO está aquí: lo controla el propietario de la
    plataforma (tras el pago del adicional).
    """

    class Meta:
        model = ConfiguracionFactus
        fields = [
            "ambiente",
            "client_id",
            "client_secret",
            "username",
            "password",
            "numbering_range_id",
            "numbering_range_id_nota_credito",
            "numbering_range_id_nota_debito",
            "emision_automatica",
        ]
        widgets = {
            "ambiente": forms.Select(attrs={"class": "form-select"}),
            "numbering_range_id_nota_credito": forms.NumberInput(attrs={"class": "form-control"}),
            "numbering_range_id_nota_debito": forms.NumberInput(attrs={"class": "form-control"}),
            "emision_automatica": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            # Password/texto plano SIN render_value: evita que el secreto real
            # quede en claro en el atributo value= del HTML en cada carga.
            "client_id": forms.PasswordInput(attrs={"class": "form-control", "autocomplete": "off"}, render_value=False),
            "client_secret": forms.PasswordInput(attrs={"class": "form-control", "autocomplete": "off"}, render_value=False),
            "username": forms.TextInput(attrs={"class": "form-control", "autocomplete": "off"}),
            "password": forms.PasswordInput(attrs={"class": "form-control", "autocomplete": "new-password"}, render_value=False),
            "numbering_range_id": forms.NumberInput(attrs={"class": "form-control"}),
        }
        help_texts = {
            "ambiente": "Usa Pruebas (Sandbox) mientras validas la integración.",
            "numbering_range_id": "ID del rango de numeración autorizado por la DIAN (lo obtienes del panel/endpoint de Factus).",
        }

    _CAMPOS_SECRETOS = ("client_id", "client_secret", "password")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # No mostramos el secreto real en el HTML. Si ya hay uno guardado,
        # lo indicamos sin revelarlo.
        for campo in self._CAMPOS_SECRETOS:
            if getattr(self.instance, campo, None):
                texto = "Ya hay uno configurado: déjalo en blanco para mantenerlo, o escribe uno nuevo para reemplazarlo."
                actual = self.fields[campo].help_text
                self.fields[campo].help_text = f"{actual} {texto}" if actual else texto

    def clean(self):
        cleaned = super().clean()
        # Un campo vacío NO debe borrar el secreto ya guardado.
        for campo in self._CAMPOS_SECRETOS:
            if not cleaned.get(campo):
                cleaned[campo] = getattr(self.instance, campo, '') or ''
        return cleaned
